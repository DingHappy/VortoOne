"""统一只读在办事项投影（Framework Review 5.2）离线契约测试。"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from src.gateway.work_projection import collect_work_projection, render_work_status
from src.scheduling import codex_observer as observer
from src.scheduling import codex_watch, work_status
from src.workflow.tasks import assistant_dispatch
from src.workflow.workbench.personal_goals import PersonalGoals

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)
HOME = os.path.expanduser("~")


def _seed_codex(root: str) -> None:
    meta = {
        "id": "th-proj-1",
        "name": "补齐在办投影测试",
        "cwd": f"{HOME}/repo",
        "updatedAt": 5,
        "status": {"type": "active", "activeFlags": []},
    }
    turn = {
        "id": "t1",
        "status": "inProgress",
        "startedAt": 1,
        "durationMs": 1000,
        "items": [{"type": "userMessage", "content": [{"type": "text", "text": "推进重构"}]}],
    }
    thread = observer.summarize_thread(meta, turn, observed_at=NOW.timestamp())
    codex_watch.record_report(root, {"threads": [thread]}, now=NOW)


def test_projection_empty_workspace_is_structured_and_clean(tmp_path):
    proj = collect_work_projection(str(tmp_path), now=NOW)
    data = proj.to_dict()
    assert data["generatedAt"] == "2026-11-30T09:00:00Z"
    assert data["counts"] == {
        "waiting": 0,
        "teams": 0,
        "dispatches": 0,
        "goals": 0,
        "codex": 0,
        "live": 0,
        "scheduleTrouble": 0,
        "unavailable": 0,
    }
    assert data["unavailable"] == []
    assert data["codex"] == {"stale": False, "items": []}


def test_projection_collects_structured_items_and_matches_work_status_render(tmp_path, monkeypatch):
    root = str(tmp_path)
    monkeypatch.setattr(assistant_dispatch, "list_dispatches", lambda _r: [
        {
            "id": "dsp-101",
            "title": "修登录超时",
            "project": "VortoOne",
            "status": "running",
            "updated_at": "2026-11-30T08:40:00+00:00",
        },
        {"id": "dsp-102", "title": "已完成项", "project": "VortoOne", "status": "done"},
        {"id": "dsp-103", "title": "待确认下发", "project": "VortoOne", "status": "proposed"},
    ])
    goal = PersonalGoals(root).create(
        {
            "request_id": "req-proj-1",
            "objective": "发布周报",
            "acceptance_criteria": ["已发给团队"],
            "next_action": "汇总指标",
        },
        origin="owner",
    )
    _seed_codex(root)
    moment = NOW + timedelta(minutes=1)

    proj = collect_work_projection(root, now=moment)
    data = proj.to_dict()

    assert data["counts"]["waiting"] >= 1
    assert any(item["id"] == "dsp-103" for item in data["waiting"])
    assert [item["id"] for item in data["dispatches"]] == ["dsp-101"]
    assert [item["id"] for item in data["goals"]] == [goal["id"]]
    assert [item["id"] for item in data["codex"]["items"]] == ["th-proj-1"]
    assert data["codex"]["stale"] is False
    assert data["counts"]["live"] == 3

    # work_status 文本输出与统一投影渲染完全一致
    assert render_work_status(proj) == work_status.work_status(root, now=moment)


def test_projection_isolates_broken_source_and_marks_stale_codex(tmp_path, monkeypatch):
    root = str(tmp_path)
    _seed_codex(root)

    def broken(_root: str):
        raise OSError("corrupt dispatch ledger")

    monkeypatch.setattr(assistant_dispatch, "list_dispatches", broken)
    stale_moment = NOW + codex_watch.STALE_AFTER + timedelta(minutes=2)

    proj = collect_work_projection(root, now=stale_moment)
    data = proj.to_dict()
    assert data["unavailable"] == ["任务单"]
    assert data["counts"]["unavailable"] == 1
    assert data["codex"]["stale"] is True
    assert len(data["codex"]["items"]) == 1
    rendered = render_work_status(proj)
    assert "暂时读不到：任务单" in rendered
    assert "超过 30 分钟没更新" in rendered
