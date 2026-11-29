"""Channel automatic continuation is a durable owner opt-in."""

from src.workflow.members.registry import MemberRegistry
from tests.unit.test_member_agents import OWNER_P, _join, home  # noqa: F401
from tests.unit.test_team_channels import _create, _list


def test_auto_continue_defaults_off_and_persists_across_channel_edits(home):
    owner = home["owner"]
    url = _create(home, "team-progress")
    other = _create(home, "other-team")
    channel_id = url.rsplit("/", 1)[1]
    other_id = other.rsplit("/", 1)[1]
    registry = MemberRegistry(home["root"])

    def enabled_since():
        return registry.snapshot()["channels"][channel_id].get("auto_continue_since")

    assert not _list(home, owner)[channel_id]["autoContinue"]
    assert enabled_since() is None

    enabled = owner.patch(url, json={"autoContinue": True})
    assert enabled.status_code == 200 and enabled.json()["autoContinue"] is True
    assert owner.get(f"{url}/card").json()["autoContinue"] is True
    assert _list(home, owner)[other_id]["autoContinue"] is False
    marker = enabled_since()
    assert marker.endswith("Z")
    assert owner.patch(url, json={"topic": "新的频道说明", "autoContinue": True}).status_code == 200
    assert owner.patch(url, json={"name": "项目接力"}).json()["autoContinue"] is True
    assert enabled_since() == marker

    assert owner.patch(url, json={"autoContinue": False}).json()["autoContinue"] is False
    assert enabled_since() is None
    assert owner.patch(url, json={"autoContinue": True}).status_code == 200
    assert enabled_since() > marker


def test_only_owner_can_change_auto_continue_even_with_channel_management_rights(home):
    owner, manager = home["owner"], _join(home)
    registry = MemberRegistry(home["root"])
    group = registry.create_group(OWNER_P, "频道维护", items=["chat.manage_channels"])
    registry.set_member_groups(OWNER_P, manager.member_id, [group])
    url = _create(home, "manager-room", visibility="private", people=[manager.member_id])
    assert manager.patch(url, json={"topic": "成员可以维护说明"}).status_code == 200
    assert manager.patch(url, json={"autoContinue": True, "topic": "不能部分保存"}).status_code == 403
    assert owner.get(f"{url}/card").json()["topic"] == "成员可以维护说明"
    assert owner.get(f"{url}/card").json()["autoContinue"] is False

    assert owner.patch(url, json={"autoContinue": True}).status_code == 200
    assert manager.patch(url, json={"autoContinue": False}).status_code == 403
    assert owner.get(f"{url}/card").json()["autoContinue"] is True


def test_auto_continue_rejects_coercion_and_archived_channels(home):
    owner = home["owner"]
    url = _create(home, "archived-relay")
    for value in ("true", 1, []):
        assert owner.patch(url, json={"autoContinue": value}).status_code == 422
    assert owner.get(f"{url}/card").json()["autoContinue"] is False
    assert owner.patch(url, json={"autoContinue": True}).status_code == 200
    assert owner.delete(url).status_code == 204
    assert owner.patch(url, json={"autoContinue": False}).status_code == 404
