"""ADR-039 第 6 步（主人 2026-12-14 定，见 docs/MULTI_ADMIN_STEP6.md）。

- 「看到所有 agent」（roles.view_all）：团队页名册、在线状态和概览数和所有者一样，含个人 agent；
  只是名册：能不能对话、详情、agent 列表仍按受众。
- 日历：持有「管理例行工作」的人看到成员建的例行工作，所有者自己的不显示。
- 设置成员放行（roles.set_auto_approval）改为所有者专属，旧登记里有它也照常读得出来。
"""
from datetime import datetime, timedelta, timezone

import pytest

from src.agents import identity_groups as rules
from src.agents.principal import MEMBER, OWNER, Principal
from src.web import app_members
from src.workflow.members.registry import MemberRegistry
from tests.unit.test_admin_routines_batch5a import ADMINS, _give, case  # noqa: F401  (case 是夹具)
from tests.unit.test_member_agents import _join, home  # noqa: F401  (home 是夹具)


@pytest.fixture
def people(home):
    owner, base = home["owner"], home["base"]
    viewers = owner.post(f"{base}/roles", json={"name": "看全部", "permissions": ["view_all_agents"]}).json()["id"]
    found = {"owner": owner}
    for who in ("admin", "viewer", "plain"):
        found[who] = _join(home, f"{who}@example.test", who)
    _give(home, found["admin"], ADMINS)
    _give(home, found["viewer"], viewers)
    return found


@pytest.mark.parametrize("who, sees_all", [("owner", True), ("admin", True), ("viewer", True), ("plain", False)])
def test_the_team_page_lists_every_agent_for_who_may_see_all(home, people, who, sees_all):
    client, main = people[who], home["main"]["id"]
    team = {row["id"]: row for row in client.get(f"{home['base']}/team").json()["agents"]}
    assert home["agent"]["id"] in team
    assert (main in team) is sees_all                                  # 所有者的主助理也在名册上
    statuses = {row["agentId"] for row in client.get(f"{home['base']}/agent-status").json()["agents"]}
    assert (main in statuses) is sees_all
    count = client.get(f"{home['base']}/overview").json()["agents"]
    assert count == len(home["owner"].get(f"{home['base']}/team").json()["agents"]) or not sees_all
    if sees_all and who != "owner":
        assert team[main]["canTalk"] is False and team[main]["seesDetails"] is False


@pytest.mark.parametrize("who", ["admin", "viewer"])
def test_seeing_an_agent_on_the_team_page_does_not_open_it(home, people, who):
    client, main = people[who], home["main"]["id"]
    assert main not in {row["id"] for row in client.get(f"{home['base']}/agents").json()["agents"]}
    assert client.get(f"{home['base']}/agents/{main}").status_code == 404
    assert main not in {row["with"]["id"] for row in client.get(f"{home['base']}/dms").json()["dms"]}


def _upcoming(client, base):
    now = datetime.now(timezone.utc)
    span = {"from": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "to": (now + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")}
    answer = client.get(f"{base}/calendar", params=span)
    assert answer.status_code == 200, answer.text
    return {row["routineId"] for row in answer.json()["routines"]}


@pytest.mark.parametrize("who, sees_team", [("owner", True), ("manager", True), ("admin", True), ("plain", False)])
def test_the_calendar_shows_members_routines_to_who_manages_routines(case, who, sees_team):
    shown = _upcoming(case["people"][who], case["base"])
    assert (case["team"] in shown) is sees_team
    assert (case["owners"] in shown) is (who == "owner")             # 所有者自己的只有所有者看到


def test_setting_member_auto_approval_is_the_owners_alone(home, people):
    assert "roles.set_auto_approval" in rules.OWNER_ONLY and "roles.set_auto_approval" not in rules.PERMISSIONS
    root = home["root"]
    owner = Principal(OWNER, "owner", root)
    admin = Principal(MEMBER, people["admin"].member_id, root)
    assert app_members.may(root, owner, "roles.set_auto_approval") is True
    assert app_members.may(root, admin, "roles.set_auto_approval") is False
    roles = home["owner"].get(f"{home['base']}/roles").json()
    assert "view_all_agents" not in roles.get("notEnforced", [])


def test_an_old_group_that_held_auto_approval_still_loads(home, people):
    import json
    registry = MemberRegistry(home["root"])
    path = registry.directory / "space.json"
    state = json.loads(path.read_text())
    group = next(gid for gid in state["groups"] if gid not in ("everyone", ADMINS))
    state["groups"][group]["items"] = [*state["groups"][group]["items"], "roles.set_auto_approval"]
    path.write_text(json.dumps(state))
    assert registry.member_has(people["viewer"].member_id, "roles.view_all") is True
    assert home["owner"].get(f"{home['base']}/roles").status_code == 200
