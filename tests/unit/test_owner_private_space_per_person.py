"""ADR-039 第 3 步：拆开每人一份的日程、头像和界面偏好（docs/MULTI_ADMIN_TRANSFER_DESIGN.md 第 6 节第 3 步）。

所有者的那一份随导出交给旧所有者；成员的留在家里；说不清是谁的不带也不猜。
"""
import json
import sqlite3
import tarfile
from contextlib import closing, contextmanager

import pytest

from src.utils.state_dir import state_dir
from src.workflow import owner_private_space as space
from src.workflow.owner_private_space import (
    ROWS, PrivateSpaceError, classify, clear_owner_space, export_owner_space, owner_calendar, owner_preferences,
)
from tests.unit.test_app_profile_avatar import _upload
from tests.unit.test_member_login import _join, home  # noqa: F401  (夹具)
from tests.unit.test_private_calendar_api import _create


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


def _everyone_sets_up(home):
    owner, base = home["owner"], home["base"]
    member = _join(home)
    for client, who in ((owner, "所有者"), (member, "成员")):
        _create(client, base + "/calendar", title=f"{who}的日程")
        assert client.put(base + "/me/avatar", json=_upload()).status_code == 200
        assert client.patch(base + "/me", json={"timezone": "Asia/Shanghai"}).status_code == 200
    assert owner.patch(base + "/me", json={"handle": "boss"}).status_code == 200
    assert member.patch(base + "/me", json={"handle": "ana"}).status_code == 200
    owner_id = owner.get("/api/app/me").json()["user"]["id"]
    member_id = member.get("/api/app/me").json()["user"]["id"]
    return owner_id, member_id


def test_the_owners_calendar_avatar_and_preferences_leave_and_the_members_stay(home):
    owner_id, member_id = _everyone_sets_up(home)
    root = home["root"]
    result = export_owner_space(root, root + "-owner.tar.gz")
    files = _package(root + "-owner.tar.gz")

    calendar = json.loads(files["calendar.json"])
    assert [event["content"]["title"] for event in calendar["events"]] == ["所有者的日程"]
    assert f".vortoone/profile-avatars/{owner_id}.image" in files
    assert not any(member_id in name for name in files)
    preferences = json.loads(files["preferences.json"])
    assert preferences["person"]["handle"] == "boss" and preferences["handles"] == ["boss"]
    everything = b"".join(files.values()).decode("utf-8", "replace")
    assert "成员的日程" not in everything and '"ana"' not in everything
    assert result["calendar"] == {"events": 1, "exceptions": 0} and result["avatar"] and result["preferences"]
    for key in ("calendar_unsure", "avatars_unsure", "preferences_unsure"):
        assert result["not_included"][key] == []
    assert {classify(name) for name in ("calendar.sqlite3", "profile-avatars", "app_prefs.json")} == {ROWS}


def test_rows_nobody_can_place_are_held_back(home):
    owner_id, _ = _everyone_sets_up(home)
    state = state_dir(home["root"])
    with closing(sqlite3.connect(state / "calendar.sqlite3")) as conn, conn:
        conn.execute("INSERT INTO events VALUES ('member:nobody', 'e1', '2027', '2027', '{}')")
    (state / "profile-avatars" / "notes.txt").write_text("?")
    result = export_owner_space(home["root"], home["root"] + "-owner.tar.gz")
    assert result["not_included"]["calendar_unsure"] == ["calendar.sqlite3#member:nobody/e1"]
    assert result["not_included"]["avatars_unsure"] == ["profile-avatars/notes.txt"]

    (state / "app_prefs.json").write_text("{broken")
    assert owner_preferences(state, owner_id) == {"person": None, "handles": [], "unsure": ["app_prefs.json"]}
    (state / "calendar.sqlite3").write_bytes(b"not a database")
    assert owner_calendar(state)["unsure"] == ["calendar.sqlite3"]


def test_a_linked_avatar_folder_stops_the_export(home, tmp_path):
    _everyone_sets_up(home)
    folder = state_dir(home["root"]) / "profile-avatars"
    folder.rename(tmp_path / "elsewhere")
    folder.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(PrivateSpaceError, match="链接"):
        export_owner_space(home["root"], home["root"] + "-owner.tar.gz")


def test_clearing_removes_the_owners_calendar_avatar_and_preferences_and_keeps_the_members(home):
    owner_id, member_id = _everyone_sets_up(home)
    root = home["root"]
    state = state_dir(root)
    result = clear_owner_space(root)
    assert result["rows"]["calendar_events"] == 1 and result["rows"]["preferences"] == 2
    assert owner_calendar(state)["events"] == [] and owner_calendar(state)["stays"] == 1
    assert not (state / "profile-avatars" / f"{owner_id}.image").exists()
    assert (state / "profile-avatars" / f"{member_id}.image").exists()
    prefs = json.loads((state / "app_prefs.json").read_text())
    assert owner_id not in prefs["people"] and member_id in prefs["people"]
    assert prefs["handleOwners"] == {"ana": member_id}
    assert owner_preferences(state, owner_id) == {"person": None, "handles": [], "unsure": []}
