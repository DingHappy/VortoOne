"""ADR-039 第 5 步 C3（主人 2026-12-14 定）：持有「让 agent 在服务器上看网页」的人发起的事里，agent 也能用服务器上的浏览器。

- 所有者发起的照旧，内网名单照旧生效；
- 成员发起的要持有 ``roles.use_server_browser``，内网名单对他不生效，每一步都重新核对权限；
- 频道、Mission、例行工作照旧不给。浏览器用替身。
"""
import asyncio
from types import SimpleNamespace

import pytest

from src.agents import identity_groups as rules
from src.agents.tools import server_browser
from src.web import app_members
from src.workflow.members.registry import MemberRegistry
from tests.unit.test_member_login import _group, _join, home  # noqa: F401  (home 是夹具)
from tests.unit.test_server_browser import _run, chrome  # noqa: F401  (chrome 是夹具)

ADMINS = "admins"


@pytest.fixture
def people(home):
    holders = _group(home, "看网页", ["server_browser"])
    _join(home, "admin@example.test", "管理员", roleIds=[ADMINS])
    _join(home, "holder@example.test", "能看网页的", roleIds=[holders])
    _join(home, "plain@example.test", "普通成员")
    members = MemberRegistry(home["root"]).snapshot()["members"]
    ids = {member["email"].split("@")[0]: member_id for member_id, member in members.items()}
    return {"holders": holders, **ids}


def _task(**dispatch):
    return SimpleNamespace(id="task-c3", collaboration={"dispatch": {"source": "staff", "member": "s1", **dispatch}})


def _started_by(member_id, **dispatch):
    return _task(initiator={"kind": "member", "id": member_id}, **dispatch)


@pytest.mark.parametrize("who, allowed", [("owner", True), ("admin", True), ("holder", True), ("plain", False)])
def test_the_browser_follows_the_new_permission(home, people, chrome, who, allowed):
    task = _task() if who == "owner" else _started_by(people[who])
    tools, close = server_browser.build_server_browser_tools(home["root"], task)
    assert bool(tools) is allowed and (close is not None) is allowed
    if allowed:
        assert [tool.name for tool in tools] == list(server_browser.SERVER_TOOLS)


def test_channels_missions_routines_and_broken_records_still_get_nothing(home, people, chrome):
    admin = people["admin"]
    for task in (_started_by(admin, channel={"id": "c", "thread": "t", "message": "m"}),
                 _started_by(admin, mission="mission-1"), _started_by(admin, routine={"id": "routine-a"}),
                 _task(initiator={"kind": "member"}), _task(initiator="admin"),
                 _started_by("m_not_a_member"), _task(source="main")):
        assert server_browser.build_server_browser_tools(home["root"], task) == ([], None)


def test_the_intranet_list_is_only_for_work_the_owner_started(home, people, chrome, monkeypatch):
    monkeypatch.setenv(server_browser.INTRANET_ENV, "10.0.0.5")

    async def go(task):
        tools, close = server_browser.build_server_browser_tools(home["root"], task)
        try:
            return await _run({tool.name: tool for tool in tools}["browser_open"], {"url": "https://10.0.0.5/wiki"})
        finally:
            await close()

    owner_answer = asyncio.run(go(_task()))
    assert "内网" not in str(owner_answer) and chrome.drivers[0].url == "https://10.0.0.5/wiki"
    opened = len(chrome.drivers)
    assert "内网" in str(asyncio.run(go(_started_by(people["admin"]))))
    assert len(chrome.drivers) == opened                    # 被拒的没开浏览器


def test_taking_the_permission_away_stops_the_next_step(home, people, chrome):
    async def go():
        tools, close = server_browser.build_server_browser_tools(home["root"], _started_by(people["holder"]))
        by = {tool.name: tool for tool in tools}
        await _run(by["browser_open"], {"url": "https://example.com/docs"})
        assert "正文" in str(await _run(by["browser_snapshot"], {}))
        changed = home["owner"].patch(f"{home['base']}/roles/{people['holders']}", json={"permissions": []})
        assert changed.status_code == 204, changed.text
        answer = str(await _run(by["browser_snapshot"], {}))
        assert server_browser.PERMISSION_LOST in answer and "正文" not in answer
        assert chrome.drivers[0].url == "about:blank"
        assert server_browser.PERMISSION_LOST in str(await _run(by["browser_open"], {"url": "https://example.com/"}))
        await close()
    asyncio.run(go())


def test_the_permission_is_grantable_and_the_admin_group_has_it(home, people):
    assert "roles.use_server_browser" in rules.PERMISSIONS
    assert "roles.use_server_browser" not in rules.EVERYONE_DEFAULT            # 默认谁也没有
    assert any("server_browser" in area["keys"] for area in app_members.AREAS)
    assert "roles.use_server_browser" not in app_members.NOT_ENFORCED
    registry = MemberRegistry(home["root"])
    assert registry.member_has(people["admin"], "roles.use_server_browser")
    assert registry.member_has(people["holder"], "roles.use_server_browser")
    assert not registry.member_has(people["plain"], "roles.use_server_browser")
    assert not registry.member_has("m_not_a_member", "roles.use_server_browser")
    with pytest.raises(ValueError):
        registry.member_has(people["admin"], "roles.no_such_item")
