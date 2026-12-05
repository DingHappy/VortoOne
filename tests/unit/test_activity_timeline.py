"""动态时间线（ADR-012）：Desktop 的一条线，只读汇总已有台账；坏一个来源不拖垮整条线。

任务单、自动审核、暂停推进随派活台账按 ADR-034 第 3 批删除；Codex 动作与进展随 ADR-035 删除。"""

from datetime import datetime, timezone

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
    return root, goal


def test_one_line_from_every_ledger_newest_first(world):
    root, goal = world
    data = timeline.build(root, now=NOW)
    kinds = [item["kind"] for item in data["items"]]
    assert set(kinds) == {"notice", "change"}
    assert data["unavailable"] == []
    assert [item["at"] for item in data["items"]] == sorted((item["at"] for item in data["items"]), reverse=True)
    by_kind = {item["kind"]: item for item in data["items"]}
    assert by_kind["change"]["actions"][0]["type"] == "undo"
    assert by_kind["notice"]["title"].startswith("🎯 为「修登录」") and by_kind["notice"]["detail"] == "在动态里下发"


def test_a_broken_source_is_marked_not_fatal(world, monkeypatch):
    root, _goal = world
    from src.agents import undo_log

    def boom(_root, **kwargs):
        raise RuntimeError("corrupt")
    monkeypatch.setattr(undo_log, "recent", boom)
    data = timeline.build(root, now=NOW)
    assert data["unavailable"] == ["changes"] and data["items"]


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


def test_retired_codex_files_are_ignored(tmp_path):
    """Codex 监管退役后，旧的 Codex 台账文件留在磁盘上也不再进时间线。"""
    directory = tmp_path / ".vortoone/codex"
    directory.mkdir(parents=True)
    (directory / "actions.json").write_text("broken")
    (directory / "state.json").write_text("[]")
    data = timeline.build(str(tmp_path))
    assert data["unavailable"] == [] and data["items"] == []
