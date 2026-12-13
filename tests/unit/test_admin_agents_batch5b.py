"""ADR-039 第 2 步 5b（agent 管理）：持有「管理所有 agent」的成员改分工表里团队 agent 和频道的卡、设汇报关系。

人的角色卡由所有者写（ADR-038）；所有者的主助理不在成员的名册里，碰不到。主助理的模型、看全家的运行、
停别人的运行、导入个人技能按「所有者看得到全部」（V 类）处理，不开放。
"""
import pytest

from src.web.app_views import owner_id
from tests.unit.test_app_agent_lines import _line, _staff
from tests.unit.test_member_agents import ORIGIN, _join, home  # noqa: F401  (home 是夹具)

CARD = {"role": "dev", "duties": "改代码", "handoff": ["qa"], "decisions": "合并找所有者"}


def _give(home, member, role):
    assert home["owner"].put(f"{home['base']}/members/{member.member_id}/roles", json={"roleIds": [role]},
                             headers=ORIGIN).status_code == 200


@pytest.fixture
def case(home):
    owner, base = home["owner"], home["base"]
    owner.headers.update(ORIGIN)
    manages = owner.post(f"{base}/roles", json={"name": "管 agent", "permissions": ["manage_agents"]}).json()["id"]
    people = {"owner": owner}
    for who, email in (("manager", "manager@example.test"), ("admin", "admin@example.test"),
                       ("plain", "plain@example.test")):
        people[who] = _join(home, email, who)
    _give(home, people["manager"], manages)
    _give(home, people["admin"], "admins")
    return {**home, "people": people, "other": _staff(home, "staff-other")}


def _card(case, who, subject):
    return case["people"][who].put(f"{case['base']}/team-cards/{subject}", json={"card": CARD})


@pytest.mark.parametrize("who, kinds", [("owner", ["person", "agent", "channel"]), ("manager", ["agent", "channel"]),
                                        ("admin", ["agent", "channel"]), ("plain", [])])
def test_the_table_says_whose_cards_each_person_may_change(case, who, kinds):
    view = case["people"][who].get(f"{case['base']}/team-cards").json()
    assert view["editableKinds"] == kinds and view["editable"] is bool(kinds)


@pytest.mark.parametrize("who, allowed", [("manager", True), ("admin", True), ("plain", False)])
def test_who_manages_agents_writes_a_team_agents_card(case, who, allowed):
    subject = f"agent:{case['agent']['id']}"
    answer = _card(case, who, subject.replace(":", "/"))
    assert answer.status_code == (200 if allowed else 403), answer.text
    card = case["owner"].get(f"{case['base']}/team-cards").json()["cards"][subject]
    assert (card["duties"] == "改代码") is allowed
    if allowed:
        assert case["people"][who].delete(f"{case['base']}/team-cards/agent/{case['agent']['id']}").status_code == 200


@pytest.mark.parametrize("who", ["manager", "admin"])
def test_peoples_cards_and_the_main_assistant_stay_the_owners(case, who):
    root = case["root"]
    for subject in (f"person/{owner_id(root)}", f"person/{case['people']['plain'].member_id}",
                    f"person/{case['people'][who].member_id}", f"agent/{case['main']['id']}"):
        answer = _card(case, who, subject)
        assert answer.status_code == 403 and answer.json()["error"]["code"] == "team_card.owner_only", subject
    assert _card(case, "owner", f"person/{case['people']['plain'].member_id}").status_code == 200


def test_a_manager_edits_the_card_of_a_channel_they_are_in_and_it_is_audited(case):
    from tests.unit.test_team_channels import _create
    manager = case["people"]["manager"]
    card = {"lead": f"agent:{case['agent']['id']}"}
    for people, allowed in (([], False), ([manager.member_id], True)):
        channel = _create(case, f"room-{len(people)}", visibility="private", people=people).rsplit("/", 1)[1]
        answer = manager.put(f"{case['base']}/team-cards/channel/{channel}", json={"card": card})
        assert answer.status_code == (200 if allowed else 403), answer.text
    rows = case["owner"].get(f"{case['base']}/audit").json()["rows"]
    assert any(r["action"] == "agent.role_card_updated" and r["actor"]["id"] == manager.member_id for r in rows)


def test_card_writes_still_refuse_other_sites(case):
    answer = case["people"]["manager"].put(f"{case['base']}/team-cards/agent/{case['agent']['id']}",
                                           json={"card": CARD}, headers={"Origin": "https://evil.example"})
    assert answer.status_code == 403


@pytest.mark.parametrize("who, allowed", [("manager", True), ("admin", True), ("plain", False)])
def test_who_manages_agents_sets_reporting_lines_between_team_agents(case, who, allowed):
    url = f"{case['base']}/agent-lines"
    answer = case["people"][who].put(url, json={"changes": [_line(case["agent"]["id"], case["other"])]})
    assert answer.status_code == (200 if allowed else 403), answer.text
    rows = {row["id"]: row.get("reportsToAgentId") for row in case["owner"].get(f"{case['base']}/team").json()["agents"]}
    assert (rows[case["agent"]["id"]] == case["other"]) is allowed


@pytest.mark.parametrize("who", ["manager", "admin"])
def test_reporting_lines_never_touch_the_main_assistant(case, who):
    url, main, agent = f"{case['base']}/agent-lines", case["main"]["id"], case["agent"]["id"]
    for change in (_line(main, agent), _line(agent, main)):
        answer = case["people"][who].put(url, json={"changes": [change]})
        assert answer.status_code == 403 and answer.json()["error"]["code"] == "agent_lines.owner_only"
    assert case["owner"].put(url, json={"changes": [_line(agent, main)]}).status_code == 200


@pytest.mark.parametrize("who", ["manager", "admin"])
def test_the_owners_views_of_every_run_stay_the_owners(case, who):
    """看全家的运行、停别人的运行、主助理的模型、导入个人技能：所有者私聊里的都在里面（V 类）。"""
    client, base = case["people"][who], case["base"]
    for method, path in (("get", "task-manager"), ("post", "runs/x/stop-reason"), ("post", "skills/import"),
                         ("get", f"agents/{case['agent']['id']}/brain")):
        answer = getattr(client, method)(f"{base}/{path}", **({"json": {}} if method == "post" else {}))
        assert answer.status_code == 403, path
    assert client.get(f"{base}/active-runs").json() == {"runs": []}


def test_every_write_here_is_audited():
    from src.web.routers.app_api import agents, chat
    org = "/api/app/organizations/{org_id}"
    audited = {(method, route.path.replace(org, ""), route.admin_action)
               for module in (agents, chat) for route in module.router.routes
               if getattr(route, "admin_item", None) == "roles.manage_all" for method in route.methods}
    assert audited == {("PUT", "/team-cards/{kind}/{subject_id}", "agent.role_card_updated"),
                       ("DELETE", "/team-cards/{kind}/{subject_id}", "agent.role_card_removed"),
                       ("PUT", "/agent-lines", "agent.reports_to_changed")}


def test_none_of_these_reach_the_phone_bridge(case):
    from src.web.mobile_v2_bridge import _allowed_path
    org = "/api/app/organizations/o"
    for path in (f"{org}/team-cards/agent/a", f"{org}/agent-lines"):
        assert not _allowed_path(path), path
