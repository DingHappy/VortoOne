"""跨入口回合收尾与前后处理（src/gateway/turn_lifecycle.py）单测。"""
from __future__ import annotations

import asyncio

import pytest

from src.gateway import turn_lifecycle
from src.gateway.workspace_scope import GENERAL, PROJECT


def test_append_transcript_entry_assigns_monotonic_sequence_and_trims():
    transcript = []
    first = turn_lifecycle.append_transcript_entry(transcript, "user", "hi", rid="r1", max_items=2)
    second = turn_lifecycle.append_transcript_entry(transcript, "assistant", "hello", rid="r1", source="im", max_items=2)
    third = turn_lifecycle.append_transcript_entry(transcript, "user", "again", rid="r2", max_items=2)

    assert len(transcript) == 2
    assert transcript[0] is second and transcript[1] is third
    assert first["sequence"] < second["sequence"] < third["sequence"]
    assert second["source"] == "im"
    assert "source" not in first


def test_is_turn_tainted_uses_reply_snapshot_and_filters_safe_recalls():
    # 明确 source_tainted=False 且只调用无外部输入工具 → 干净
    clean_transcript = [
        {"role": "user", "rid": "r1", "text": "我喜欢简洁回复"},
        {"role": "assistant", "rid": "r1", "text": "好的", "source_tainted": False},
    ]
    safe_activities = [
        {"rid": "r1", "type": "agent_tool", "name": "recall_memory", "source_untrusted": False, "result": "clean"},
        {"rid": "r1", "type": "agent_tool", "name": "recall_memory", "args": {"_automatic": True}, "result": ""},
    ]
    assert turn_lifecycle.is_turn_tainted(clean_transcript, safe_activities, "r1") is False

    # 外部来源入口（IM/手机）一律标污点
    assert turn_lifecycle.is_turn_tainted(clean_transcript, safe_activities, "r1", force_tainted=True) is True
    ext_transcript = [
        {"role": "user", "rid": "r1", "text": "hi", "source": "telegram"},
        {"role": "assistant", "rid": "r1", "text": "ok", "source_tainted": False},
    ]
    assert turn_lifecycle.is_turn_tainted(ext_transcript, safe_activities, "r1") is True

    # 用过联网工具 → 标污点
    web_activities = [{"rid": "r1", "type": "agent_tool", "name": "web_search", "result": "x"}]
    assert turn_lifecycle.is_turn_tainted(clean_transcript, web_activities, "r1") is True

    # 缺少回复快照（旧记录）→ 保守标污点
    legacy_transcript = [{"role": "assistant", "rid": "r1", "text": "ok"}]
    assert turn_lifecycle.is_turn_tainted(legacy_transcript, [], "r1") is True


@pytest.mark.asyncio
async def test_finalize_turn_digest_persists_and_proposes_memories_once(tmp_path, monkeypatch):
    monkeypatch.setenv("VORTOONE_TURN_DIGEST", "1")
    recorded_calls = []

    class FakeClient:
        async def chat(self, messages, **kwargs):
            return {
                "content": '{"title": "整理周报", "outcome": "完成本周进度汇总", "remember": ["汇报喜欢要点式"]}',
                "model": "test-model",
            }

    persisted = []
    monkeypatch.setattr(
        "src.memory.assistant_profile.propose_memories",
        lambda root, items, **kw: recorded_calls.append((root, items, kw)),
    )

    reply = {"role": "assistant", "rid": "r1", "text": "已汇总本周要点。", "source_tainted": False}
    transcript = [{"role": "user", "rid": "r1", "text": "帮我整理周报，我喜欢要点式"}, reply]

    digest = await turn_lifecycle.finalize_turn_digest(
        root=str(tmp_path),
        client=FakeClient(),
        request_text="帮我整理周报，我喜欢要点式",
        reply_entry=reply,
        persist=lambda: persisted.append(True),
        source="assistant",
        transcript=transcript,
        activities=[],
        rid="r1",
        workspace_scope=GENERAL,
    )
    assert digest == {"title": "整理周报", "outcome": "完成本周进度汇总", "source": "model"}
    assert reply["digest"] == digest
    assert "remember" not in reply["digest"]
    assert persisted == [True]
    assert recorded_calls == [(str(tmp_path), ["汇报喜欢要点式"], {"source": "assistant", "tainted": False})]

    # 已有 digest 不重复生成，也不重复写候选
    again = await turn_lifecycle.finalize_turn_digest(
        root=str(tmp_path),
        client=FakeClient(),
        request_text="x",
        reply_entry=reply,
        persist=lambda: persisted.append(True),
        workspace_scope=GENERAL,
    )
    assert again is None
    assert len(persisted) == 1 and len(recorded_calls) == 1

    # 非通用范围（如 project）不提交个人记忆候选
    recorded_calls.clear()
    assert turn_lifecycle.propose_turn_memories(
        str(tmp_path), ["只在项目范围"], workspace_scope=PROJECT
    ) == 0
    assert recorded_calls == []


@pytest.mark.asyncio
async def test_run_managed_turn_preserves_order_and_finally_on_error_and_cancel():
    events = []

    async def ok_run():
        events.append("run")
        return "done"

    res = await turn_lifecycle.run_managed_turn(
        execute=ok_run,
        on_success=lambda r: events.append(f"ok:{r}"),
        on_finally=lambda: events.append("finally"),
    )
    assert res == "done"
    assert events == ["run", "ok:done", "finally"]

    events.clear()

    async def fail_run():
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        await turn_lifecycle.run_managed_turn(
            execute=fail_run,
            on_error=lambda e: events.append(f"err:{e}"),
            on_finally=lambda: events.append("finally"),
        )
    assert events == ["err:boom", "finally"]

    events.clear()

    async def cancel_run():
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await turn_lifecycle.run_managed_turn(
            execute=cancel_run,
            on_cancel=lambda: events.append("cancel"),
            on_finally=lambda: events.append("finally"),
        )
    assert events == ["cancel", "finally"]
