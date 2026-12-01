"""上下文压缩与长期记忆召回观测计数（Framework Review 11.6 / 11.8）。"""
from __future__ import annotations

import json
import pytest

from src.agents.agent_loop import MainAgent
from src.agents.tools.memory import build_memory_tools
from src.gateway import host_health
from src.memory import telemetry
from src.memory.conversation_db import SessionStore
from src.utils.state_dir import state_dir


class _FakeSummaryLLM:
    def __init__(self, responses: list[str]):
        self._responses = list(responses)
        self.calls = 0

    async def chat(self, _messages, **_kwargs):
        self.calls += 1
        content = self._responses.pop(0) if self._responses else ""
        return {"content": content}


def test_empty_snapshot_is_read_only_and_never_creates_state_dir(tmp_path):
    root = str(tmp_path)
    snap = telemetry.snapshot(root)
    assert snap["compaction"]["totalCount"] == 0
    assert snap["compaction"]["avgSavedTokens"] is None
    assert snap["recall"]["autoAttempts"] == 0
    assert snap["recall"]["autoHitRate"] is None
    # 纯读快照与默认自动召回计数都不应主动创建 .vortoone 目录
    assert telemetry.record_recall(root, automatic=True, ok=True, hit_count=0) is False
    assert not state_dir(root).exists()


def test_compaction_and_recall_counters_persist_without_sensitive_text(tmp_path):
    root = str(tmp_path)
    assert telemetry.record_compaction(
        root,
        {
            "trigger": "micro",
            "ok": True,
            "before_tokens": 12000,
            "after_tokens": 7000,
            "folded_messages": 4,
        },
    )
    assert telemetry.record_compaction(
        root,
        {
            "trigger": "auto_summary",
            "ok": True,
            "before_tokens": 18000,
            "after_tokens": 5000,
            "chunks": 2,
            "truncated": True,
            "summary_chars": 2000,
            "notes_extracted": 3,
        },
    )
    assert telemetry.record_compaction(
        root,
        {
            "trigger": "manual_summary",
            "ok": False,
            "before_tokens": 9000,
            "after_tokens": 9000,
        },
    )
    assert telemetry.record_recall(
        root,
        automatic=True,
        ok=True,
        hit_count=2,
        candidate_count=10,
        injected_chars=180,
        coverage_limited=True,
    )
    assert telemetry.record_recall(
        root,
        automatic=True,
        ok=True,
        hit_count=0,
        candidate_count=10,
    )
    assert telemetry.record_recall(root, automatic=True, ok=False)
    assert telemetry.record_recall(
        root,
        automatic=False,
        ok=True,
        hit_count=3,
        injected_chars=240,
    )

    snap = telemetry.snapshot(root)
    comp = snap["compaction"]
    assert comp["microFoldCount"] == 1
    assert comp["microFoldedMessages"] == 4
    assert comp["autoSummaryCount"] == 1
    assert comp["manualSummaryCount"] == 0
    assert comp["failedCount"] == 1
    assert comp["truncatedCount"] == 1
    assert comp["chunksTotal"] == 2
    assert comp["notesExtracted"] == 3
    assert comp["totalCount"] == 2
    assert comp["tokensBeforeTotal"] == 30000
    assert comp["tokensAfterTotal"] == 12000
    assert comp["tokensSavedTotal"] == 18000
    assert comp["avgSavedTokens"] == 9000
    assert comp["lastTrigger"] == "auto_summary"

    rec = snap["recall"]
    assert rec["autoAttempts"] == 3
    assert rec["autoHits"] == 1
    assert rec["autoMisses"] == 1
    assert rec["autoErrors"] == 1
    assert rec["autoItemsTotal"] == 2
    assert rec["autoCharsTotal"] == 180
    assert rec["autoCoverageLimited"] == 1
    assert rec["autoHitRate"] == round(1 / 3, 4)
    assert rec["manualAttempts"] == 1
    assert rec["manualHits"] == 1
    assert rec["manualHitRate"] == 1.0

    # 接入 host_health 只读快照
    health = host_health.snapshot(root)
    assert health["memoryMetrics"]["compaction"]["totalCount"] == 2
    assert health["memoryMetrics"]["recall"]["autoHits"] == 1


@pytest.mark.asyncio
async def test_main_agent_compaction_emits_truncation_and_failure_metrics(tmp_path):
    root = str(tmp_path)
    recorded: list[dict] = []

    def on_metrics(event: dict) -> None:
        recorded.append(event)
        telemetry.record_compaction(root, event)

    # 1) 超长纪要触发 truncated=True 与 notes_extracted
    long_summary = ("关键决定与进展：" + "甲" * 2600) + "\n\n【值得长期记住】\n- 主人偏好每周五汇总进度\n"
    llm = _FakeSummaryLLM([long_summary, ""])
    agent = MainAgent(
        tools=[],
        llm=llm,
        max_context_tokens=1000,
        on_compaction_notes=lambda _notes, _tainted: None,
        on_compaction_metrics=on_metrics,
    )
    agent.history = [
        {"role": "user", "content": "第一轮目标说明 " + "a" * 300},
        {"role": "assistant", "content": "收到，开始推进 " + "b" * 300},
        {"role": "user", "content": "第二轮补充要求 " + "c" * 300},
        {"role": "assistant", "content": "已完成第一步 " + "d" * 300},
        {"role": "user", "content": "继续下一步"},
    ]

    res = await agent.compact_now()
    assert res["ok"] is True
    assert len(recorded) == 1
    first = recorded[0]
    assert first["trigger"] == "manual_summary"
    assert first["ok"] is True
    assert first["truncated"] is True
    assert first["chunks"] >= 1
    assert first["notes_extracted"] == 1
    assert first["before_tokens"] > first["after_tokens"]

    # 2) 下一次摘要返回空串：记录 failedCount += 1 且不改写历史
    agent.history.extend([
        {"role": "assistant", "content": "第二段进展 " + "e" * 300},
        {"role": "user", "content": "再来一轮"},
        {"role": "assistant", "content": "收到"},
    ])
    res_fail = await agent.compact_now()
    assert res_fail["ok"] is False
    snap = telemetry.snapshot(root)
    assert snap["compaction"]["manualSummaryCount"] == 1
    assert snap["compaction"]["truncatedCount"] == 1
    assert snap["compaction"]["failedCount"] == 1
    assert snap["compaction"]["notesExtracted"] == 1


@pytest.mark.asyncio
async def test_recall_memory_tool_records_auto_and_manual_hits_and_misses(tmp_path):
    root = str(tmp_path)
    db_path = state_dir(root) / "sessions.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db = SessionStore(str(db_path))
    db.add_memory(
        "__longterm__",
        "fact",
        "主人习惯用深色主题和周五下午发周报",
        importance=5,
        metadata={"source": "owner", "confirmed": True},
    )

    tools = {t.name: t for t in build_memory_tools(root)}
    recall = tools["recall_memory"]

    # 自动召回命中
    hit_text = await recall.handler({"query": "深色主题 周报", "_automatic": True})
    assert "深色主题" in str(hit_text)

    # 自动召回未命中
    miss_text = await recall.handler({"query": "量子计算编译原理", "_automatic": True})
    assert str(miss_text) == ""

    # 手动召回命中
    manual_text = await recall.handler({"query": "周报"})
    assert "周报" in str(manual_text)

    snap = telemetry.snapshot(root)
    rec = snap["recall"]
    assert rec["autoAttempts"] == 2
    assert rec["autoHits"] == 1
    assert rec["autoMisses"] == 1
    assert rec["autoItemsTotal"] == 1
    assert rec["autoHitRate"] == 0.5
    assert rec["manualAttempts"] == 1
    assert rec["manualHits"] == 1

    # 持久化文件里绝不落入原始查询或记忆正文
    raw_file = (state_dir(root) / "logs" / "memory_metrics.json").read_text(encoding="utf-8")
    assert "深色主题" not in raw_file
    assert "量子计算" not in raw_file
    parsed = json.loads(raw_file)
    assert parsed["recall"]["autoHits"] == 1
