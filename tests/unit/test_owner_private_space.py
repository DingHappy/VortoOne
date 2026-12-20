"""ADR-039 第 3 步：所有者的个人空间——归类清单与导出（docs/MULTI_ADMIN_TRANSFER_DESIGN.md 第 4 节第 2 项）。

状态目录下每一项都要有归类，新加的状态不归类，这里就红；导出只带所有者私人的，团队、机器和混在一起的都不带；
导出不改家里任何东西，要先停服务，不跟符号链接。
"""
import json
import os
import tarfile
from contextlib import contextmanager

import pytest

from src.utils import state_dir as state_dir_module
from src.utils.state_dir import state_dir
from src.workflow import home_move, owner_private_space as space
from src.workflow.owner_private_space import (
    CREDENTIAL, MACHINE, MIXED, OWNER, ROWS, SPLIT, TEAM, PrivateSpaceError, classify, classify_entry, export_owner_space,
    inventory,
)


@pytest.fixture(autouse=True)
def _no_maintenance_lock(monkeypatch):
    @contextmanager
    def unlocked(root, *, require_stopped=False):
        assert require_stopped is True              # 导出一定要求服务已停
        yield
    monkeypatch.setattr(space, "home_maintenance", unlocked)


def _home(tmp_path):
    state = state_dir(str(tmp_path))
    (state / "web_sessions").mkdir(parents=True)
    (state / "web_sessions" / "sid-1.json").write_text('{"messages": ["私聊"]}')
    (state / "memory").mkdir()
    (state / "memory" / "repo.md").write_text("主助理记住的事")
    (state / "sessions.db").write_bytes(b"sqlite")
    (state / "board.sqlite3").write_bytes(b"team board")
    (state / "audit.log").write_text("审计：团队的和所有者的操作，留存不删")
    (state / "mobile-devices").mkdir()
    (state / "mobile-devices" / "key").write_text("secret")
    (state / "runtime.lock").write_text("")
    return state


def _names(path):
    with tarfile.open(path) as archive:
        return sorted(archive.getnames())


def test_every_kind_of_state_the_home_knows_is_classified():
    known = {entry.rstrip("/") for entry in state_dir_module._STATE_ENTRIES}
    known |= set(home_move._DATA_ROOTS) | set(home_move.LEFT_BEHIND)
    missing = sorted(name for name in known if classify(name) is None)
    assert not missing, f"新的状态项要先在 owner_private_space.CATALOG 里归类：{missing}"


def test_what_the_home_moves_and_leaves_behind_agrees_with_the_classes():
    assert {"desktop-workspaces", "ddns-preview"} <= home_move.LEFT_BEHIND
    for name in home_move.LEFT_BEHIND - {home_move.MARKER, "logs", "desktop-workspaces"}:
        assert classify(name) == MACHINE, name
    # 受邀会话属于原所有者，交接时还需撤销；本机模拟的 DDNS 租约则只跟设备走。
    assert classify("desktop-workspaces") == CREDENTIAL
    assert classify("ddns-preview") == MACHINE
    assert classify("logs") == SPLIT                      # 搬家不带，但里面有推给所有者的通知正文
    assert classify("members") == SPLIT and classify("tasks") == ROWS and classify("staff") == SPLIT


def test_the_inventory_sorts_what_is_on_disk_and_flags_the_unknown(tmp_path):
    state = _home(tmp_path)
    (state / "something-new.json").write_text("{}")
    found = inventory(str(tmp_path))
    assert found[OWNER] == ["memory", "sessions.db", "web_sessions"]
    assert found[TEAM] == ["audit.log", "board.sqlite3"]
    assert found[MIXED] == []
    assert found[MACHINE] == ["mobile-devices", "runtime.lock"]
    assert found["unclassified"] == ["something-new.json"]


def test_the_export_carries_only_the_owners_private_things(tmp_path):
    state = _home(tmp_path)
    before = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    out = tmp_path.parent / f"{tmp_path.name}-owner.tar.gz"
    result = export_owner_space(str(tmp_path), str(out))
    assert _names(out) == [".vortoone/memory/repo.md", ".vortoone/sessions.db",
                           ".vortoone/web_sessions/sid-1.json", "assistant.json", "calendar.json", "cli-sessions.json",
                           "context-proposals.json", "manifest.json", "person-dms.json", "preferences.json",
                           "routines.json"]
    with tarfile.open(out) as archive:
        manifest = json.loads(archive.extractfile("manifest.json").read())
        assert archive.extractfile(".vortoone/web_sessions/sid-1.json").read().decode() == '{"messages": ["私聊"]}'
    assert manifest["included"] == ["memory", "sessions.db", "web_sessions"]
    assert manifest["not_included"]["mixed"] == [] and manifest["not_included"]["unclassified"] == []
    assert manifest["person_dms"] == {"conversations": 0, "messages": 0, "attachments": 0}
    assert result["files"] == 3 and result["path"] == str(out)
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")) == before   # 家里一样不改
    assert os.stat(out).st_mode & 0o077 == 0 or os.name == "nt"
    assert (state / "board.sqlite3").exists()


def test_the_export_does_not_follow_links_out_of_the_home(tmp_path):
    state = _home(tmp_path)
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("家外面的东西")
    (state / "memory" / "linked").symlink_to(outside, target_is_directory=True)
    (state / "web_sessions" / "linked.json").symlink_to(outside / "secret.txt")
    (state / "vector_memory").symlink_to(outside, target_is_directory=True)        # 整项换成了链接
    out = tmp_path.parent / f"{tmp_path.name}-owner.tar.gz"
    result = export_owner_space(str(tmp_path), str(out))
    assert not any("linked" in name or "secret" in name or "vector_memory" in name for name in _names(out))
    assert sorted(result["skipped_links"]) == ["memory/linked", "vector_memory", "web_sessions/linked.json"]


@pytest.mark.parametrize("name, why", [("exists.tar.gz", "已经存在"), ("plain.zip", ".tar.gz"),
                                       ("inside", "状态目录")])
def test_the_export_refuses_a_bad_destination(tmp_path, name, why):
    state = _home(tmp_path)
    target = tmp_path.parent / f"{tmp_path.name}-{name}"
    if name == "exists.tar.gz":
        target.write_bytes(b"old")
    if name == "inside":
        target = state / "owner.tar.gz"
    with pytest.raises(PrivateSpaceError, match=why):
        export_owner_space(str(tmp_path), str(target))
    if name == "exists.tar.gz":
        assert target.read_bytes() == b"old"


def test_the_export_needs_the_service_stopped(tmp_path, monkeypatch):
    from src.utils.home_maintenance import HomeMaintenanceError
    _home(tmp_path)

    @contextmanager
    def running(root, *, require_stopped=False):
        raise HomeMaintenanceError("服务还在跑")
        yield
    monkeypatch.setattr(space, "home_maintenance", running)
    out = tmp_path.parent / f"{tmp_path.name}-owner.tar.gz"
    with pytest.raises(PrivateSpaceError, match="停止"):
        export_owner_space(str(tmp_path), str(out))
    assert not out.exists()


def test_leftovers_of_retired_features_and_the_owners_dismissals_go_with_the_owner(tmp_path):
    state = _home(tmp_path)
    for name in ("followups.json", "review_threads.json", "web_advanced_agents.json", "decisions.json"):
        (state / name).write_text("{}")
    for name in ("teams", "states", "task_scans"):
        (state / name).mkdir()
        (state / name / "old.json").write_text("{}")
    out = tmp_path.parent / f"{tmp_path.name}-owner.tar.gz"
    export_owner_space(str(tmp_path), str(out))
    names = _names(out)
    for name in ("followups.json", "review_threads.json", "web_advanced_agents.json", "decisions.json",
                 "teams/old.json", "states/old.json", "task_scans/old.json"):
        assert f".vortoone/{name}" in names
    assert inventory(str(tmp_path))[MIXED] == []


def test_the_owners_session_events_and_notices_go_with_him_and_machine_logs_stay(tmp_path):
    state = _home(tmp_path)
    (state / "session_events" / "sid-1").mkdir(parents=True)
    (state / "session_events" / "sid-1" / "0.jsonl").write_text('{"text": "主助理的回合"}')
    (state / "notices.jsonl").write_text('{"text": "推给所有者的通知"}')
    logs = state / "logs"
    logs.mkdir()
    for name in ("notices.jsonl", "undelivered.jsonl", "notice_feedback.json", "decision_shadow.jsonl"):
        (logs / name).write_text('{"text": "推给所有者的通知"}')
    (logs / "memory_metrics.json").write_text('{"recalls": 3}')
    (logs / "task_notified.json").write_text('["task-1"]')
    (logs / "server.out").write_text("?")
    out = tmp_path.parent / f"{tmp_path.name}-owner.tar.gz"
    manifest = export_owner_space(str(tmp_path), str(out))
    names = _names(out)
    assert ".vortoone/session_events/sid-1/0.jsonl" in names and ".vortoone/notices.jsonl" in names
    assert sorted(name for name in names if name.startswith(".vortoone/logs/")) == [
        ".vortoone/logs/decision_shadow.jsonl", ".vortoone/logs/notice_feedback.json",
        ".vortoone/logs/notices.jsonl", ".vortoone/logs/undelivered.jsonl"]
    assert manifest["not_included"]["mixed"] == []
    assert manifest["not_included"]["unclassified"] == ["logs/server.out"]
    found = inventory(str(tmp_path))
    assert "logs/memory_metrics.json" in found[MACHINE] and "logs/notices.jsonl" in found[OWNER]


def test_a_linked_logs_folder_is_not_followed(tmp_path):
    state = _home(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "notices.jsonl").write_text("别处的通知")
    (state / "logs").symlink_to(elsewhere)
    out = tmp_path.parent / f"{tmp_path.name}-owner.tar.gz"
    manifest = export_owner_space(str(tmp_path), str(out))
    assert not any(name.startswith(".vortoone/logs/") for name in _names(out))
    assert manifest["skipped_links"] == ["logs/notices.jsonl"]
    assert inventory(str(tmp_path))["unclassified"] == ["logs"]


def test_the_owners_drive_and_the_agent_artifacts_only_he_can_list_go_with_him(tmp_path):
    state = _home(tmp_path)
    for name in ("desktop-artifacts", "desktop-artifact-trash", "artifacts"):
        (state / name / "a1").mkdir(parents=True)
        (state / name / "a1" / "meta.json").write_text("{}")
    out = tmp_path.parent / f"{tmp_path.name}-owner.tar.gz"
    manifest = export_owner_space(str(tmp_path), str(out))
    names = _names(out)
    assert ".vortoone/desktop-artifacts/a1/meta.json" in names
    assert ".vortoone/desktop-artifact-trash/a1/meta.json" in names
    assert ".vortoone/artifacts/a1/meta.json" in names
    assert manifest["not_included"]["mixed"] == []


# 代码会写、但不在状态目录忽略清单里的项（第 3 步第 12 个 PR 补上）。以后再加新项，运行时会归「未归类」
# 并拦下交接；这里钉住已经归过类的，免得被悄悄删回「未归类」。
WRITTEN_ELSEWHERE = {
    "codex-external-associations": OWNER, "codex-external-shared": OWNER, "personal-opencode": OWNER,
    "deepseek-harness-credential": OWNER,
    "person-mentions.disabled": TEAM, "person-mention-drafts.disabled": TEAM, "person-mention-proxy.disabled": TEAM,
    "android-control": MACHINE, "channel-locks": MACHINE, "mobile-v2": MACHINE, "model_credentials.json": MACHINE,
    "resident_projects.json": MACHINE, "usage": MACHINE,
    "browser-profile": CREDENTIAL, "website-connections": CREDENTIAL, "connectors": CREDENTIAL, "im_inbox": OWNER,
}


def test_state_that_code_writes_outside_the_ignore_list_is_classified():
    assert {name: classify(name) for name in WRITTEN_ELSEWHERE} == WRITTEN_ELSEWHERE


def test_the_assistants_goals_and_patrols_go_with_the_owner_and_relay_duty_stays(tmp_path):
    state = _home(tmp_path)
    for name, file in (("goals", "g1.json"), ("dispatches", "watch.json"), ("duty", "relay-state.json"),
                       ("runs", "run-1.json")):
        (state / name).mkdir()
        (state / name / file).write_text("{}")
    out = tmp_path.parent / f"{tmp_path.name}-owner.tar.gz"
    manifest = export_owner_space(str(tmp_path), str(out))
    names = _names(out)
    assert {".vortoone/goals/g1.json", ".vortoone/dispatches/watch.json", ".vortoone/runs/run-1.json"} <= set(names)
    assert not any(name.startswith(".vortoone/duty/") for name in names)
    assert classify("duty") == MACHINE and manifest["not_included"]["mixed"] == []


# 跑全量单元测试时状态目录里真实出现、原先清单里没有的项（第 3 步第 14 个 PR 补上）。
SEEN_IN_TESTS = {
    "sessions.db-wal": OWNER, "sessions.db-shm": OWNER, "SOUL.md": OWNER, "assistant-avatar.png": OWNER,
    "antigravity": OWNER,
    "home_context.md": TEAM, "team_memory.json": TEAM,
    "app-turn-receipts.sqlite3": MACHINE, "model.env": MACHINE, "model_prices.json": MACHINE,
    "models_dev_prices.json": MACHINE,
    "assistant.json": ROWS, "custom_connectors.json": TEAM, "assistants.yaml": MACHINE,
}


def test_state_seen_in_a_full_test_run_is_classified():
    assert {name: classify(name) for name in SEEN_IN_TESTS} == SEEN_IN_TESTS
    for name in ("delivery-cards.sqlite3", "spec-cards.sqlite3", "discussions.sqlite3", "seat-waits.sqlite3",
                 "agent-relays.sqlite3"):
        assert classify_entry("members", name) == TEAM, name
    assert classify_entry("logs", "notice-inbox.json") == OWNER
    assert classify_entry("logs", "server.log") == MACHINE


def test_the_conversation_database_leaves_with_its_write_ahead_log(tmp_path):
    state = _home(tmp_path)
    (state / "sessions.db-wal").write_bytes(b"pending messages")
    out = tmp_path.parent / f"{tmp_path.name}-owner.tar.gz"
    export_owner_space(str(tmp_path), str(out))
    assert ".vortoone/sessions.db-wal" in _names(out)


def test_the_owners_codex_sessions_leave_and_the_agent_registry_stays(tmp_path):
    state = _home(tmp_path)
    staff = state / "staff"
    (staff / "personal-codex" / "agent-1").mkdir(parents=True)
    (staff / "personal-codex" / "agent-1" / "session.json").write_text('{"thread": "所有者的 Codex"}')
    for name in ("members.json", "roles.json", "routines.json", "brand-new.json", "notes-dept-daily.json"):
        (staff / name).write_text("{}")
    out = tmp_path.parent / f"{tmp_path.name}-owner.tar.gz"
    manifest = export_owner_space(str(tmp_path), str(out))
    names = _names(out)
    assert ".vortoone/staff/personal-codex/agent-1/session.json" in names
    assert not any(name.startswith(".vortoone/staff/") and "personal-codex" not in name for name in names)
    found = inventory(str(tmp_path))
    assert {"staff/members.json", "staff/roles.json", "staff/notes-dept-daily.json"} <= set(found[TEAM])
    assert "staff/proposals.json" not in manifest["not_included"]["mixed"]       # 这里没写这个文件
    assert manifest["not_included"]["unclassified"] == ["staff/brand-new.json"]


def _routine(rid, **extra):
    return {"id": rid, "name": rid, "member": "agent-1", "prompt": "p", **extra}


def test_the_owners_routines_and_claude_code_sessions_leave_row_by_row(tmp_path):
    state = _home(tmp_path)
    staff = state / "staff"
    staff.mkdir()
    member = "m_" + "a" * 12
    (staff / "routines.json").write_text(json.dumps({"version": 1, "routines": [
        _routine("r-owner"), _routine("r-member", initiator=member), _routine("r-bad", initiator="nobody")]}))
    (staff / "cli_sessions.json").write_text(json.dumps({
        "agent-1\0owner": {"id": "owner-session"}, f"agent-1\0member:{member}": {"id": "member-session"},
        "agent-1\0someone": {"id": "?"}, "no-separator": {}}))
    out = tmp_path.parent / f"{tmp_path.name}-owner.tar.gz"
    manifest = export_owner_space(str(tmp_path), str(out))
    with tarfile.open(out) as archive:
        routines = json.loads(archive.extractfile("routines.json").read())["routines"]
        sessions = json.loads(archive.extractfile("cli-sessions.json").read())["sessions"]
    assert [item["id"] for item in routines] == ["r-owner"]
    assert sessions == {"agent-1\0owner": {"id": "owner-session"}}
    assert manifest["routines"] == 1 and manifest["cli_sessions"] == 1
    assert manifest["not_included"]["routines_unsure"] == ["staff/routines.json#r-bad"]
    assert manifest["not_included"]["cli_sessions_unsure"] == ["staff/cli_sessions.json#agent-1",
                                                               "staff/cli_sessions.json#no-separator"]
    assert ".vortoone/staff/routines.json" not in _names(out)
    assert classify_entry("staff", "routines.json") == ROWS and classify_entry("staff", "proposals.json") == TEAM


def test_unreadable_or_linked_staff_rows_are_not_guessed(tmp_path):
    state = _home(tmp_path)
    (state / "staff").mkdir()
    (state / "staff" / "routines.json").write_text("{broken")
    (state / "staff" / "cli_sessions.json").write_text("[]")
    assert space.owner_routines(state)["unsure"] == ["staff/routines.json"]
    assert space.owner_cli_sessions(state)["unsure"] == ["staff/cli_sessions.json"]
    (state / "staff" / "routines.json").unlink()
    (state / "staff" / "routines.json").symlink_to(tmp_path / "elsewhere.json")
    with pytest.raises(PrivateSpaceError):
        space.owner_routines(state)


# 手写的配置（第 3 步第 17 个 PR）：管 agent 怎么干活的留给团队，只为所有者跑的和已退役的交还给他。
HAND_WRITTEN = {
    "permissions.yaml": TEAM, "hooks.yaml": TEAM, "review-policy.yaml": TEAM, "verify.yaml": TEAM,
    "agents": TEAM, "skills": TEAM, "AGENTS.md": TEAM,
    "cron.yaml": OWNER, "HEARTBEAT.md": OWNER, "BACKLOG.md": OWNER, "commands": OWNER, "pipelines": OWNER,
    "settings.json": OWNER,
    "assistants.yaml": MACHINE,
}


def test_hand_written_config_is_classified():
    assert {name: classify(name) for name in HAND_WRITTEN} == HAND_WRITTEN


def test_the_owners_schedules_leave_and_the_permission_rules_stay(tmp_path):
    state = _home(tmp_path)
    (state / "cron.yaml").write_text("jobs: []\n")
    (state / "HEARTBEAT.md").write_text("- 看看邮件\n")
    (state / "permissions.yaml").write_text("deny:\n  - web_fetch\n")
    (state / "agents").mkdir()
    (state / "agents" / "reviewer.md").write_text("角色")
    out = tmp_path.parent / f"{tmp_path.name}-owner.tar.gz"
    manifest = export_owner_space(str(tmp_path), str(out))
    names = _names(out)
    assert {".vortoone/cron.yaml", ".vortoone/HEARTBEAT.md"} <= set(names)
    assert ".vortoone/permissions.yaml" not in names and ".vortoone/agents/reviewer.md" not in names
    assert {"permissions.yaml", "agents"} <= set(inventory(str(tmp_path))[TEAM])
    assert "cron.yaml" in manifest["included"]


def _clip(voice, clip_id, scope, channel, audio=True):
    (voice / f"{clip_id}.json").write_text(json.dumps({"id": clip_id, "scope": scope, "channel": channel}))
    if audio:
        (voice / f"{clip_id}.audio").write_bytes(f"audio {clip_id}".encode())


def test_main_chat_voice_leaves_and_team_channel_voice_stays(tmp_path):
    state = _home(tmp_path)
    voice = state / "voice"
    voice.mkdir()
    _clip(voice, "main1", "main", "main-chat")
    _clip(voice, "main2", "main", "main-chat", audio=False)        # 过期的：音频删了，记录还在
    _clip(voice, "team1", "team", "ch_" + "a" * 32)
    _clip(voice, "odd1", "team", "pd_whatever")
    (voice / "orphan.audio").write_bytes(b"x")
    (voice / "main_index.json").write_text("{}")
    out = tmp_path.parent / f"{tmp_path.name}-owner.tar.gz"
    manifest = export_owner_space(str(tmp_path), str(out))
    names = [name for name in _names(out) if name.startswith(".vortoone/voice/")]
    assert names == [".vortoone/voice/main1.audio", ".vortoone/voice/main1.json", ".vortoone/voice/main2.json",
                     ".vortoone/voice/main_index.json"]
    assert manifest["not_included"]["voice_unsure"] == ["voice/odd1.json", "voice/orphan.audio"]
    assert classify("voice") == ROWS


def test_a_voice_folder_swapped_for_a_link_is_refused(tmp_path):
    state = _home(tmp_path)
    (tmp_path / "elsewhere").mkdir()
    (state / "voice").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(PrivateSpaceError):
        export_owner_space(str(tmp_path), str(tmp_path.parent / f"{tmp_path.name}-owner.tar.gz"))


def test_the_main_assistants_settings_leave_and_the_team_switch_stays(tmp_path):
    state = _home(tmp_path)
    (state / "assistant.json").write_text(json.dumps({
        "name": "小助", "model": "m-1", "harness": "codex", "appearance": {"color": "blue"},
        "shareChannelContext": True, "somethingNew": 1}))
    out = tmp_path.parent / f"{tmp_path.name}-owner.tar.gz"
    manifest = export_owner_space(str(tmp_path), str(out))
    with tarfile.open(out) as archive:
        settings = json.loads(archive.extractfile("assistant.json").read())["settings"]
    assert settings == {"name": "小助", "model": "m-1", "harness": "codex", "appearance": {"color": "blue"}}
    assert manifest["not_included"]["assistant_unsure"] == ["assistant.json#somethingNew"]
    assert ".vortoone/assistant.json" not in _names(out)


def test_an_unreadable_or_linked_assistant_file_is_not_guessed(tmp_path):
    state = _home(tmp_path)
    (state / "assistant.json").write_text("[1]")
    assert space.owner_assistant(state)["unsure"] == ["assistant.json"]
    (state / "assistant.json").unlink()
    (state / "assistant.json").symlink_to(tmp_path / "elsewhere.json")
    with pytest.raises(PrivateSpaceError):
        space.owner_assistant(state)



# 原先拆不开的项，按规则定下来（第 3 步第 20 个 PR）。
SETTLED_BY_RULE = {
    "artifacts": OWNER, "artifact-trash": OWNER, "runs": OWNER, "im_inbox": OWNER, "projects": OWNER,
    "audit.log": TEAM, "audit-archive": TEAM, "custom_connectors.json": TEAM,
    "browser-profile": CREDENTIAL, "website-connections": CREDENTIAL, "connectors": CREDENTIAL,
}


def test_what_could_not_be_split_is_settled_by_rule_and_nothing_is_left_mixed():
    assert {name: classify(name) for name in SETTLED_BY_RULE} == SETTLED_BY_RULE
    assert classify_entry("staff", "proposals.json") == TEAM
    assert [name for name, (kind, _) in space.CATALOG.items() if kind == MIXED] == []
    assert [name for table in space.SPLITS.values() for name, (kind, _) in table.items() if kind == MIXED] == []


def test_login_state_and_tokens_are_neither_exported_nor_handed_on(tmp_path):
    state = _home(tmp_path)
    for name in ("browser-profile", "connectors"):
        (state / name).mkdir()
        (state / name / "secret").write_text("某个人的登录态")
    out = tmp_path.parent / f"{tmp_path.name}-owner.tar.gz"
    manifest = export_owner_space(str(tmp_path), str(out))
    assert not any(name.startswith((".vortoone/browser-profile/", ".vortoone/connectors/")) for name in _names(out))
    assert inventory(str(tmp_path))[CREDENTIAL] == ["browser-profile", "connectors"]
    assert manifest["not_included"]["credentials_revoked_at_handover"] == ["browser-profile", "connectors"]
    assert manifest["not_included"]["mixed"] == []
