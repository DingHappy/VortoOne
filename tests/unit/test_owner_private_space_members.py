"""ADR-039 第 3 步：拆开 members/（docs/MULTI_ADMIN_TRANSFER_DESIGN.md 第 6 节第 3 步）。

members/ 下每一项各有归类；所有者和成员之间的私信、所有者的收件箱随导出交给旧所有者，
成员之间的私信、成员的收件箱和个人空间、所有者账号（密码哈希）一样不带。
"""
import json
import os
import tarfile
from contextlib import contextmanager

import pytest

from src.utils.state_dir import state_dir
from src.workflow import owner_private_space as space
from src.workflow.owner_private_space import (
    MACHINE, MIXED, MEMBERS, OWNER, ROWS, TEAM, PrivateSpaceError, classify_member_entry, clear_owner_space, export_owner_space, inventory,
)
from src.workflow.members.channel_attachments import ChannelAttachments
from tests.unit.test_app_person_dms import _open, _path, _send
from tests.unit.test_member_agents import _join, home  # noqa: F401  (夹具)


@pytest.fixture(autouse=True)
def _no_maintenance_lock(monkeypatch):
    @contextmanager
    def unlocked(root, *, require_stopped=False):
        assert require_stopped is True
        yield
    monkeypatch.setattr(space, "home_maintenance", unlocked)


def _package(path):
    with tarfile.open(path) as archive:
        return {name: archive.extractfile(name).read() for name in archive.getnames()}


def test_every_entry_under_members_has_a_class_and_unknown_ones_are_flagged(tmp_path):
    members = state_dir(str(tmp_path)) / "members"
    members.mkdir(parents=True)
    for name in ("space.json", "owner.json", "channel-messages.sqlite3", ".lock", "brand-new.json"):
        (members / name).write_text("{}")
    (members / "spaces").mkdir()
    found = inventory(str(tmp_path))
    assert found[TEAM] == ["members/space.json", "members/spaces"]
    assert found[MACHINE] == ["members/.lock", "members/owner.json"]
    assert found[ROWS] == ["members/channel-messages.sqlite3"]
    assert found["unclassified"] == ["members/brand-new.json"]
    assert classify_member_entry("context_proposals.json") == ROWS and classify_member_entry("x.lock") == MACHINE
    assert all(kind in {OWNER, TEAM, MACHINE, MIXED, ROWS} for kind, _ in MEMBERS.values())


def test_a_members_entry_that_is_not_a_directory_is_not_guessed(tmp_path):
    state = state_dir(str(tmp_path))
    state.mkdir(parents=True)
    (state / "members").write_text("not a folder")
    assert inventory(str(tmp_path))["unclassified"] == ["members"]


def test_the_export_carries_the_owners_dms_and_inbox_but_nothing_of_members(home):
    owner, base = home["owner"], home["base"]
    first, second = _join(home, "first@example.test", "First"), _join(home, "second@example.test", "Second")
    owner_id = owner.get("/api/app/me").json()["user"]["id"]
    with_owner = _open(home, first, owner_id)
    _send(home, first, with_owner, "给所有者的私信")
    _send(home, owner, with_owner, "所有者的回复")
    between = _open(home, first, second.member_id)
    _send(home, first, between, "成员之间的私信")
    inbox = state_dir(home["root"]) / "members" / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "owner.mentions.json").write_text('{"owner": true}')
    (inbox / f"{first.member_id}.json").write_text('{"member": true}')

    out = home["root"] + "-owner.tar.gz"
    result = export_owner_space(home["root"], out)
    files = _package(out)
    talks = json.loads(files["person-dms.json"])["conversations"]
    assert [(talk["channel"], talk["with"]) for talk in talks] == [(with_owner, first.member_id)]
    assert [m["body"] for m in talks[0]["messages"]] == ["给所有者的私信", "所有者的回复"]
    assert result["person_dms"] == {"conversations": 1, "messages": 2, "attachments": 0}
    everything = b"".join(files.values()).decode("utf-8", "replace")
    assert "成员之间的私信" not in everything
    assert files[".vortoone/members/inbox/owner.mentions.json"] == b'{"owner": true}'
    assert not any(name.startswith(".vortoone/members/") and "owner.mentions" not in name for name in files)


def test_a_linked_message_store_stops_the_export(home, tmp_path):
    first = _join(home, "first@example.test", "First")
    owner_id = home["owner"].get("/api/app/me").json()["user"]["id"]
    _send(home, first, _open(home, first, owner_id), "私信")
    store = state_dir(home["root"]) / "members" / "channel-messages.sqlite3"
    moved = tmp_path / "elsewhere.sqlite3"
    store.rename(moved)
    store.symlink_to(moved)
    out = home["root"] + "-owner.tar.gz"
    with pytest.raises(PrivateSpaceError, match="链接"):
        export_owner_space(home["root"], out)
    assert not os.path.exists(out)


def _attach(root, channel, text):
    return ChannelAttachments(root).save(channel_id=channel, uploader_id="owner", filename="a.txt", title=text,
                                         mime_type="text/plain", data=text.encode())["id"]


def test_attachments_go_with_the_conversation_they_were_sent_in(home):
    owner, root = home["owner"], home["root"]
    first, second = _join(home, "first@example.test", "First"), _join(home, "second@example.test", "Second")
    with_owner = _open(home, first, owner.get("/api/app/me").json()["user"]["id"])
    between = _open(home, first, second.member_id)
    mine = _attach(root, with_owner, "私信里给所有者的附件")
    _attach(root, between, "成员之间私信的附件")
    _attach(root, "ch_" + "a" * 32, "团队频道的附件")
    stranger = _attach(root, "agent-dm-1", "认不出的对话里的附件")
    folder = state_dir(root) / "members" / "channel_attachments"
    (folder / ("chatt_" + "f" * 32 + ".bin")).write_bytes(b"orphan")

    result = export_owner_space(root, root + "-owner.tar.gz")
    files = _package(root + "-owner.tar.gz")
    assert files[f".vortoone/members/channel_attachments/{mine}.bin"] == "私信里给所有者的附件".encode()
    listed = json.loads(files["person-dms.json"])["attachments"]
    assert [(item["id"], item["channel_id"]) for item in listed] == [(mine, with_owner)]
    everything = b"".join(files.values()).decode("utf-8", "replace")
    for other in ("成员之间私信的附件", "团队频道的附件", "认不出的对话里的附件", "orphan"):
        assert other not in everything
    assert result["person_dms"]["attachments"] == 1
    assert result["not_included"]["attachments_unsure"] == [
        "members/channel_attachments/" + name for name in sorted([f"{stranger}.bin", "chatt_" + "f" * 32 + ".bin"])]


def test_an_unreadable_attachment_index_holds_every_attachment_back(home):
    owner, root = home["owner"], home["root"]
    first = _join(home, "first@example.test", "First")
    mine = _attach(root, _open(home, first, owner.get("/api/app/me").json()["user"]["id"]), "附件")
    (state_dir(root) / "members" / "channel_attachments" / "index.json").write_text("{broken")
    result = export_owner_space(root, root + "-owner.tar.gz")
    assert result["not_included"]["attachments_unsure"] == [
        "members/channel_attachments/index.json", f"members/channel_attachments/{mine}.bin"]
    assert result["person_dms"]["attachments"] == 0


def test_a_linked_attachment_folder_stops_the_export(home, tmp_path):
    folder = state_dir(home["root"]) / "members" / "channel_attachments"
    (tmp_path / "elsewhere").mkdir()
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(PrivateSpaceError, match="链接"):
        export_owner_space(home["root"], home["root"] + "-owner.tar.gz")


def test_clearing_removes_the_owners_dms_and_their_attachments_and_keeps_the_members(home):
    owner, root = home["owner"], home["root"]
    first, second = _join(home, "first@example.test", "First"), _join(home, "second@example.test", "Second")
    with_owner = _open(home, first, owner.get("/api/app/me").json()["user"]["id"])
    _send(home, first, with_owner, "给所有者的私信")
    between = _open(home, first, second.member_id)
    _send(home, first, between, "成员之间的私信")
    mine = _attach(root, with_owner, "私信里给所有者的附件")
    theirs = _attach(root, between, "成员之间私信的附件")

    result = clear_owner_space(root)
    assert result["rows"]["person_dms"] == 1 and result["rows"]["attachments"] == 1
    assert space.owner_person_dms(state_dir(root)) == []
    folder = state_dir(root) / "members" / "channel_attachments"
    assert not (folder / f"{mine}.bin").exists() and (folder / f"{theirs}.bin").exists()
    index = json.loads((folder / "index.json").read_text())["items"]
    assert mine not in index and theirs in index
    shown = first.get(_path(home, between, "messages"))
    assert shown.status_code == 200 and "成员之间的私信" in shown.text
