"""交接时清除所有者私人的东西（ADR-039 第 3 步第 6 节第 5 项，第一部分）：整项与按条拆出来的文件。"""
import json
from contextlib import contextmanager

import pytest

from src.utils.state_dir import state_dir
from src.workflow import owner_private_space as space
from src.workflow.owner_private_space import PrivateSpaceError, clear_owner_space

OWNER_ID_FILE = "owner-avatar"


@pytest.fixture(autouse=True)
def _no_maintenance_lock(monkeypatch):
    @contextmanager
    def unlocked(root, *, require_stopped=False):
        assert require_stopped is True
        yield
    monkeypatch.setattr(space, "home_maintenance", unlocked)


def _home(tmp_path):
    state = state_dir(str(tmp_path))
    for name, body in (("web_sessions/sid-1.json", "私聊"), ("memory/repo.md", "记忆"), ("sessions.db", "db"),
                       ("cron.yaml", "jobs: []"), ("connectors/github.token", "令牌"),
                       ("browser-profile/Cookies", "登录态"), ("logs/notices.jsonl", "通知"),
                       ("logs/server.log", "运行日志"), ("staff/personal-codex/a/session.json", "{}"),
                       ("staff/roles.json", "{}"), ("board.sqlite3", "看板"), ("audit.log", "审计"),
                       ("permissions.yaml", "deny: []"), ("mobile-devices/grants.json", "{}")):
        path = state / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    return state


def test_the_owners_entries_and_credentials_go_and_the_team_and_machine_stay(tmp_path):
    state = _home(tmp_path)
    result = clear_owner_space(str(tmp_path))
    for gone in ("web_sessions", "memory", "sessions.db", "cron.yaml", "connectors", "browser-profile",
                 "logs/notices.jsonl", "staff/personal-codex"):
        assert not (state / gone).exists(), gone
    for kept in ("logs/server.log", "staff/roles.json", "board.sqlite3", "audit.log", "permissions.yaml",
                 "mobile-devices/grants.json"):
        assert (state / kept).exists(), kept
    assert "connectors" in result["entries"] and "logs/notices.jsonl" in result["entries"]


def test_the_owners_voice_and_tasks_go_and_the_teams_stay(tmp_path):
    state = _home(tmp_path)
    voice = state / "voice"
    voice.mkdir()
    for clip, scope, channel in (("main1", "main", "main"), ("team1", "team", "ch_" + "a" * 32)):
        (voice / f"{clip}.json").write_text(json.dumps({"id": clip, "scope": scope, "channel": channel}))
        (voice / f"{clip}.audio").write_bytes(b"x")
    tasks = state / "tasks"
    (tasks / "outputs" / "t-owner").mkdir(parents=True)
    (tasks / "t-owner.json").write_text(json.dumps({"id": "t-owner", "collaboration": {}}))
    (tasks / "outputs" / "t-owner" / "1.md").write_text("交付")
    (tasks / "t-team.json").write_text(json.dumps({"id": "t-team", "collaboration": {
        "dispatch": {"channel": {"id": "c1"}}}}))
    clear_owner_space(str(tmp_path))
    assert sorted(p.name for p in voice.iterdir()) == ["team1.audio", "team1.json"]
    assert sorted(p.name for p in tasks.iterdir()) == ["outputs", "t-team.json"]
    assert list((tasks / "outputs").iterdir()) == []


def test_nothing_is_cleared_while_something_is_not_classified(tmp_path):
    state = _home(tmp_path)
    (state / "something-new.json").write_text("{}")
    with pytest.raises(PrivateSpaceError):
        clear_owner_space(str(tmp_path))
    assert (state / "web_sessions" / "sid-1.json").exists()


def test_a_linked_entry_is_removed_as_a_link_and_its_target_is_kept(tmp_path):
    state = _home(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep.txt").write_text("家外面的东西")
    (state / "goals").symlink_to(elsewhere)
    clear_owner_space(str(tmp_path))
    assert not (state / "goals").exists() and (elsewhere / "keep.txt").exists()


def test_nothing_is_cleared_through_a_linked_parent(tmp_path):
    state = _home(tmp_path)
    elsewhere = tmp_path / "elsewhere-logs"
    elsewhere.mkdir()
    (elsewhere / "notices.jsonl").write_text("家外面的通知")
    (elsewhere / "server.log").write_text("x")
    for path in (state / "logs").iterdir():
        path.unlink()
    (state / "logs").rmdir()
    (state / "logs").symlink_to(elsewhere)
    with pytest.raises(PrivateSpaceError):
        clear_owner_space(str(tmp_path))
    assert (elsewhere / "notices.jsonl").exists() and (state / "web_sessions").exists()


def test_clearing_removes_the_owners_rows_from_staff_files_and_the_assistant_settings(tmp_path):
    state = _home(tmp_path)
    member = "m_" + "a" * 12
    (state / "staff" / "routines.json").write_text(json.dumps({"version": 1, "revision": 3, "routines": [
        {"id": "r-owner"}, {"id": "r-member", "initiator": member}]}))
    (state / "staff" / "cli_sessions.json").write_text(json.dumps({
        "agent-1\0owner": {"id": "s1"}, f"agent-1\0member:{member}": {"id": "s2"}}))
    (state / "assistant.json").write_text(json.dumps({"name": "小助", "model": "m", "shareChannelContext": True}))
    result = clear_owner_space(str(tmp_path))
    assert result["rows"]["routines"] == 1 and result["rows"]["cli_sessions"] == 1
    routines = json.loads((state / "staff" / "routines.json").read_text())
    assert routines["routines"] == [{"id": "r-member", "initiator": member}] and routines["revision"] == 3
    assert json.loads((state / "staff" / "cli_sessions.json").read_text()) == {f"agent-1\0member:{member}": {"id": "s2"}}
    assert json.loads((state / "assistant.json").read_text()) == {"shareChannelContext": True}   # 团队开关留下


def test_nothing_is_cleared_while_a_row_cannot_be_placed(tmp_path):
    state = _home(tmp_path)
    (state / "staff" / "routines.json").write_text(json.dumps({"routines": [{"id": "r-bad", "initiator": "?"}]}))
    (state / "assistant.json").write_text(json.dumps({"name": "小助"}))
    with pytest.raises(PrivateSpaceError):
        clear_owner_space(str(tmp_path))
    assert json.loads((state / "assistant.json").read_text()) == {"name": "小助"}
    assert (state / "web_sessions" / "sid-1.json").exists()
