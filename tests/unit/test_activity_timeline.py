"""动态时间线（ADR-012）：Desktop 的一条线，只读汇总已有台账；坏一个来源不拖垮整条线。

任务单、自动审核、暂停推进随派活台账按 ADR-034 第 3 批删除。"""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from src.scheduling import timeline
from src.workflow.workbench.personal_goals import PersonalGoals

NOW = datetime(2026, 11, 3, 2, 0, tzinfo=timezone.utc)


@pytest.fixture
def world(tmp_path, monkeypatch):
    root = str(tmp_path)
    from src.scheduling.notices import record_notice
    record_notice(root, "🎯 为「修登录」拟了任务单\n在动态里下发", source="assistant")
    import src.agents.tools.personal_goals  # noqa: F401
    from src.agents import undo_log
    goal = PersonalGoals(root).create({"request_id": "req-00000001", "objective": "修登录",
                                       "acceptance_criteria": ["登录 200"], "next_action": "查日志"}, origin="owner")
    undo_log.record(root, action="personal_goal.create", summary="新建目标「修登录」",
                    payload={"goal_id": goal["id"], "revision": goal["revision"]}, source="assistant")
    from src.scheduling import codex_watch
    monkeypatch.setattr(codex_watch, "load_actions", lambda r, **kwargs: [
        {"id": "cdx-0000000001", "kind": "message", "status": "proposed", "text": "先补测试",
         "thread_name": "vortocode", "created_at": "2026-11-03T08:30:00+08:00"}])
    return root, goal


def test_one_line_from_every_ledger_newest_first(world):
    root, goal = world
    data = timeline.build(root, now=NOW)
    kinds = [item["kind"] for item in data["items"]]
    assert set(kinds) == {"notice", "change", "codex"}
    assert data["unavailable"] == []
    assert [item["at"] for item in data["items"]] == sorted((item["at"] for item in data["items"]), reverse=True)
    by_kind = {item["kind"]: item for item in data["items"]}
    assert by_kind["change"]["actions"][0]["type"] == "undo"
    assert by_kind["codex"]["actions"][0]["type"] == "decide_codex"
    assert by_kind["notice"]["title"].startswith("🎯 为「修登录」") and by_kind["notice"]["detail"] == "在动态里下发"


def test_a_broken_source_is_marked_not_fatal(world, monkeypatch):
    root, _goal = world
    from src.scheduling import codex_watch

    def boom(_root, **kwargs):
        raise RuntimeError("corrupt")
    monkeypatch.setattr(codex_watch, "load_actions", boom)
    data = timeline.build(root, now=NOW)
    assert data["unavailable"] == ["codex"] and data["items"]


def test_stable_notice_ids_and_malformed_rows_do_not_hide_valid_entries(tmp_path):
    from src.scheduling.notices import record_notice
    root = str(tmp_path)
    record_notice(root, "旧通知", source="assistant")
    before = timeline.build(root)["items"][0]
    record_notice(root, "新通知", source="assistant")
    path = tmp_path / ".vortoone/logs/notices.jsonl"
    with path.open("a") as handle:
        handle.write('null\n{"ts":1e100,"text":"bad timestamp"}\n')
    after = timeline.build(root)
    assert before in after["items"]
    assert after["unavailable"] == []
    assert len(after["items"]) == 2
    assert len(timeline.build(root, limit=1)["items"]) == 1


def test_new_routes_keep_the_admin_boundary(world, monkeypatch):
    """手机读动态的接口已按 ADR-034 删除，只剩 Desktop 用的管理口。"""
    root, _ = world
    monkeypatch.chdir(root)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "admin-test-token")
    monkeypatch.setenv("VORTOONE_WORKSPACE_SCOPE", "general")
    from src.web.server import app
    client = TestClient(app)
    assert client.get("/api/assistant/timeline").status_code == 401


def test_codex_progress_ages_out_and_a_finished_turn_is_not_task_acceptance(tmp_path, monkeypatch):
    from src.scheduling import codex_watch
    thread = {"id": "thread-one", "name": "实现时间线", "status": "idle", "turn": {"status": "completed"}}
    monkeypatch.setattr(codex_watch, "progress_snapshot", lambda root, **kwargs: {"received_at": NOW.isoformat(), "threads": [thread]})
    item = timeline.build(str(tmp_path), now=NOW)["items"][0]
    assert item["status"] == "本轮结束，任务待验收"
    stale = timeline.build(str(tmp_path), now=NOW + timedelta(hours=1))["items"][0]
    assert "待核对" in stale["status"]
    thread["status"] = "active"
    thread["turn"]["status"] = "inProgress"
    thread["flags"] = ["waitingOnApproval"]
    assert timeline.build(str(tmp_path), now=NOW)["items"][0]["status"] == "等你批准"


def test_corrupted_codex_files_are_marked_unavailable(tmp_path):
    directory = tmp_path / ".vortoone/codex"
    directory.mkdir(parents=True)
    (directory / "actions.json").write_text("broken")
    (directory / "state.json").write_text("[]")
    data = timeline.build(str(tmp_path))
    assert data["unavailable"] == ["codex", "codex_progress"]
    assert data["items"] == []
