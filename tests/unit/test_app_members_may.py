"""服务端问权限项的入口 app_members.may（ADR-039 决定 2）：所有者恒有，成员按身份组，其余没有。"""

import pytest

from src.agents import identity_groups as rules
from src.agents.identity_groups import ADMINS
from src.agents.principal import MEMBER, NOBODY, OWNER, Principal
from src.web import app_members
from src.workflow.members.registry import MemberRegistry

OWNER_P = Principal(OWNER, "owner")


@pytest.fixture
def root(tmp_path):
    return str(tmp_path)


def _join(root, *, groups=(), name="小王"):
    registry = MemberRegistry(root)
    _, token = registry.invite(OWNER_P, groups=groups)
    return Principal(MEMBER, registry.accept_invitation(token, name))


def test_the_owner_may_do_everything_including_owner_only_items(root):
    for item in sorted(rules.PERMISSIONS | rules.OWNER_ONLY):
        assert app_members.may(root, OWNER_P, item), item


def test_a_member_gets_exactly_what_their_groups_hold(root):
    finance = MemberRegistry(root).create_group(OWNER_P, "财务", items=["space.view_usage"])
    who = _join(root, groups=[finance])
    plain = _join(root, name="小李")
    assert app_members.may(root, who, "space.view_usage")
    assert not app_members.may(root, who, "space.view_audit")
    assert not app_members.may(root, plain, "space.view_usage")
    # 「所有人」的默认权限人人都有
    assert app_members.may(root, plain, "chat.speak")


def test_an_administrator_gets_every_item_but_not_owner_only_ones(root):
    admin = _join(root, groups=[ADMINS])
    for item in sorted(rules.PERMISSIONS):
        assert app_members.may(root, admin, item), item
    for item in sorted(rules.OWNER_ONLY):
        assert not app_members.may(root, admin, item), item


def test_system_turns_and_people_not_on_the_roll_get_nothing(root):
    stranger = Principal(MEMBER, "not-a-member")
    for actor in (NOBODY, stranger):
        assert not app_members.may(root, actor, "chat.speak")


def test_a_removed_member_loses_what_their_group_gave(root):
    registry = MemberRegistry(root)
    finance = registry.create_group(OWNER_P, "财务", items=["space.view_usage"])
    who = _join(root, groups=[finance])
    registry.set_member_groups(OWNER_P, who.id, [])
    assert not app_members.may(root, who, "space.view_usage")


def test_a_misspelled_item_is_a_bug_not_a_refusal(root):
    with pytest.raises(ValueError):
        app_members.may(root, OWNER_P, "space.view_audits")


def test_not_enforced_lists_are_real_items_that_the_screen_offers():
    offered = {key for area in app_members.AREAS for key in area["keys"]}
    for item in app_members.NOT_ENFORCED | app_members.PARTLY_ENFORCED:
        assert item in rules.PERMISSIONS, item
    shown = {app_members._ITEMS[item] for item in app_members.NOT_ENFORCED if item in app_members._ITEMS}
    # roles.set_auto_approval 界面上本来就不提供，其余都在界面上能勾
    assert shown <= offered
    assert not app_members.NOT_ENFORCED & app_members.PARTLY_ENFORCED
