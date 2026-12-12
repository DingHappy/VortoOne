"""统一的按人存储与移出清理层（Framework Review 11.1）行为测试。"""
from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.agents.principal import MEMBER, Principal
from src.gateway.member_devices import MemberDevices, devices_directory
from src.utils.state_dir import state_dir
from src.web import app_members, app_mentions
from src.workflow.members import member_inbox, person_store, personal_space, phone_push_prefs
from tests.unit.test_member_agents import OWNER_P, _join, home  # noqa: F401 - pytest fixture

MEMBER_ID = "m_111111111111"


def test_private_permissions_and_ancestor_symlink_rejection(tmp_path: Path):
    root = str(tmp_path)
    # 写入收件箱与推送偏好时自动设置私密文件权限（POSIX 0600）
    assert member_inbox.record(root, MEMBER_ID, key="k1", text="提醒", task="t1", agent="a1") is True
    inbox_file = person_store.member_inbox_file(root, MEMBER_ID)
    assert inbox_file.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(inbox_file).st_mode) == 0o600

    phone_push_prefs.set_category(root, MEMBER_ID, "briefs", True)
    push_file = state_dir(personal_space.space_root(root, MEMBER_ID)) / "phone_push.json"
    assert push_file.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(push_file).st_mode) == 0o600

    # 祖先目录 members/inbox 被替换成符号链接时，收件箱与 @我读写均 fail-closed 拒绝
    other = tmp_path / "other"
    other.mkdir()
    second_root = tmp_path / "home2"
    (state_dir(second_root) / "members").mkdir(parents=True, exist_ok=True)
    (state_dir(second_root) / "members" / "inbox").symlink_to(other)

    with pytest.raises(member_inbox.InboxDamaged):
        member_inbox.rows(str(second_root), MEMBER_ID)
    with pytest.raises(member_inbox.InboxDamaged):
        member_inbox.record(str(second_root), MEMBER_ID, key="k2", text="提醒", task="t2", agent="a2")
    with pytest.raises(member_inbox.InboxDamaged):
        member_inbox.discard(str(second_root), MEMBER_ID)
    with pytest.raises(app_mentions.MentionsUnavailable):
        app_mentions._read_status(str(second_root), MEMBER_ID)
    with pytest.raises(app_mentions.MentionsUnavailable):
        app_mentions._write_status(str(second_root), MEMBER_ID, {"m1": {"readAt": None, "doneAt": None, "snoozedUntil": None}})


def test_removed_member_without_personal_space_still_has_phones_and_mentions_purged_after_retention(home):
    ana = _join(home)
    root = home["root"]
    # 成员从未打开个人空间（members/spaces/<id> 不存在），但留有手机登记与 @我 状态
    store = MemberDevices(root, ana.member_id)
    window = store.open_window()
    req = store.start("a" * 32, "小王的 iPhone", "vcm_" + "A" * 43, window_id=window)
    store.decide(req["id"], req["code"], True)
    app_mentions.save(
        root,
        Principal(MEMBER, ana.member_id, root),
        [{"id": app_mentions.notice_id("msg-1"), "_message": "msg-1",
          "readAt": "2026-11-30T00:00:00Z", "doneAt": None, "snoozedUntil": None}],
        field="readAt",
    )
    assert not person_store.member_space_dir(root, ana.member_id).exists()
    assert devices_directory(root, ana.member_id).exists()
    assert person_store.person_mentions_file(root, ana.member_id).exists()

    app_members.remove_member(root, OWNER_P, ana.member_id)
    # 7 天保留期内仍存在（但手机已立刻撤销）
    assert devices_directory(root, ana.member_id).exists()
    assert person_store.person_mentions_file(root, ana.member_id).exists()

    # 将移出时间拨到 8 天前，再跑与每小时清理完全一致的 finish_due_deletions
    pending = state_dir(root) / "members" / "spaces" / ".pending-deletion.json"
    data = json.loads(pending.read_text(encoding="utf-8"))
    data[ana.member_id] = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    pending.write_text(json.dumps(data), encoding="utf-8")

    app_members.finish_due_deletions(root)
    assert not devices_directory(root, ana.member_id).exists()
    assert not person_store.person_mentions_file(root, ana.member_id).exists()
    assert not person_store.has_member_artifacts(root, ana.member_id)
    # 二次清理幂等
    assert personal_space.purge_due(root, now=datetime.now(timezone.utc) + timedelta(days=30)) == []


def test_purge_member_artifacts_does_not_follow_symlinks(tmp_path: Path):
    root = str(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "keep.txt"
    secret.write_text("do not delete", encoding="utf-8")

    person_store.devices_root(root).mkdir(parents=True, exist_ok=True)
    person_store.inbox_root(root).mkdir(parents=True, exist_ok=True)
    person_store.member_devices_dir(root, MEMBER_ID).symlink_to(outside)
    person_store.person_mentions_file(root, MEMBER_ID).symlink_to(secret)

    assert person_store.has_member_artifacts(root, MEMBER_ID) is True
    assert person_store.purge_member_artifacts(root, MEMBER_ID) is True
    assert not person_store.has_member_artifacts(root, MEMBER_ID)
    assert secret.exists()
    assert secret.read_text(encoding="utf-8") == "do not delete"
