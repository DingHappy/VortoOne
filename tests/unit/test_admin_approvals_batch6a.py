"""ADR-039 第 2 步 6a：频道里的拍板与验收按「批准」（roles.approve）放行。

规格书的批准与退回、规格变更请求的转交与不改、测试结论的验收与退回、研讨的拍板：所有者，或持有「批准」的成员。
经手机桥来的成员不认（P4）。批准以后叫开发开工，发起人是批准的人：成员按自己的权限和额度算，不借所有者的。
团队背景的提议（第 1c 批定了背景归所有者）、agent 的提议、共识、Mission 草稿、看板验收和推送交付不在这一批。
"""
import pytest

from src.agents.principal import MEMBER, Principal
from src.web import app_discussions, app_members, app_specs, app_verdicts
from src.workflow.members.registry import Missing, Refused
from tests.unit.test_channel_agents_answer import home, team  # noqa: F401  (夹具)
from tests.unit.test_member_agents import ORIGIN, _join
from tests.unit.test_team_channels import _create


def _give(team, member, role):
    assert team.owner.put(f"{team.base}/members/{member.member_id}/roles", json={"roleIds": [role]},
                          headers=ORIGIN).status_code == 200


@pytest.fixture
def case(team):
    owner = team.owner
    owner.headers.update(ORIGIN)
    approves = owner.post(f"{team.base}/roles", json={"name": "拍板", "permissions": ["approve_actions"]}).json()["id"]
    people = {"owner": owner, "plain": team.member}
    for who, email in (("approver", "approver@example.test"), ("admin", "admin@example.test")):
        people[who] = _join(vars(team), email, who)
        people[who].headers.update(ORIGIN)
        assert owner.post(f"{team.channel}/members", json={"userId": people[who].member_id}).status_code == 204
    team.member.headers.update(ORIGIN)
    _give(team, people["approver"], approves)
    _give(team, people["admin"], "admins")
    return team, people


def _card(team, title="登录页"):
    """一张等批准的规格书卡：挂在频道里一条真消息上（批准、退回都在它的话题里回）。"""
    posted = team.owner.post(f"{team.channel}/messages", json={"body": f"写{title}的规格"}).json()
    store = app_specs._store(team.root)
    card = store.submit(channel=team.channel_id, thread=posted["id"], staff="helper", agent=team.agent,
                        page=f"page-{title}", slug=title, title=title, version=1,
                        acceptance=["能登录"], body="## 验收标准\n1. 能登录")
    store.attach(card["id"], posted["id"])
    return f"{team.channel}/spec-cards/{card['id']}", posted["id"]


def _audited(team, action, person):
    rows = team.owner.get(f"{team.base}/audit").json()["rows"]
    return any(r["action"] == action and r["actor"]["id"] == person.member_id for r in rows)


@pytest.mark.parametrize("who, decides", [("owner", True), ("approver", True), ("admin", True), ("plain", False)])
def test_the_card_offers_a_decision_to_whoever_may_approve(case, who, decides):
    team, people = case
    url, _ = _card(team)
    assert people[who].get(url).json()["canDecide"] is decides


@pytest.mark.parametrize("who", ["approver", "admin"])
def test_who_may_approve_sends_a_spec_back(case, who):
    team, people = case
    url, thread = _card(team)
    answer = people[who].post(f"{url}/reject", json={"reason": "还要能导出 Excel"})
    assert answer.status_code == 200 and answer.json()["state"] == "rejected", answer.text
    assert answer.json()["decidedBy"] == people[who].member_id
    replies = team.owner.get(f"{team.channel}/messages", params={"threadId": thread}).json()["messages"]
    said = next(row for row in replies if row["body"].startswith("退回规格书「登录页」"))
    assert said["author"]["id"] == people[who].member_id
    assert _audited(team, "spec.rejected", people[who])


def test_an_approver_hands_a_spec_to_another_channel_in_their_own_name(case):
    team, people = case
    approver = people["approver"]
    dev = _create(vars(team), "dev", people=[approver.member_id])
    url, _ = _card(team)
    answer = approver.post(f"{url}/approve", json={"targetChannelId": dev.rsplit("/", 1)[1]})
    assert answer.status_code == 200 and answer.json()["state"] == "approved", answer.text
    handoff = next(row for row in team.owner.get(f"{dev}/messages").json()["messages"]
                   if row["id"] == answer.json()["handoffMessageId"])
    assert handoff["author"]["id"] == approver.member_id
    assert "approver（有批准权限）已批准" in handoff["body"] and "所有者已批准" not in handoff["body"]
    assert _audited(team, "spec.approved", approver)


def test_a_member_without_approve_is_refused_and_nothing_changes(case):
    team, people = case
    url, _ = _card(team)
    for path, body in (("approve", {}), ("reject", {"reason": "不行"})):
        assert people["plain"].post(f"{url}/{path}", json=body).status_code == 403
    assert team.owner.get(url).json()["state"] == "pending"


def test_an_approver_through_the_phone_bridge_is_refused(case, monkeypatch):
    team, people = case
    url, _ = _card(team)
    monkeypatch.setattr("src.web.routers.app_api._common._via_bridge", lambda request: True)
    assert people["approver"].get(url).json()["canDecide"] is False
    assert people["approver"].post(f"{url}/reject", json={"reason": "手机上退回"}).status_code == 403
    assert team.owner.get(url).json()["canDecide"] is True                       # 所有者照旧
    assert team.owner.get(url).json()["state"] == "pending"


def _member(team, people, who):
    return Principal(MEMBER, people[who].member_id, team.root)


def test_verdicts_and_spec_changes_check_approve_before_reading_anything(case):
    """验收、退回测试结论与处理规格变更：没有「批准」的先拒；有的往下走，到「没有这份记录」。"""
    team, people = case
    service = None
    for module, call in ((app_verdicts, lambda actor: app_verdicts._pending(team.root, service, actor, team.channel_id,
                                                                           "vdt_" + "0" * 32)),
                         (app_specs, lambda actor: app_specs._pending_change(team.root, service, actor,
                                                                             team.channel_id, "scr_" + "0" * 32))):
        with pytest.raises(Refused):
            call(_member(team, people, "plain"))
        for who in ("approver", "admin"):
            with pytest.raises(Missing):
                call(_member(team, people, who))


def test_discussions_are_decided_by_their_starter_or_whoever_may_approve(case):
    team, people = case
    row = {"initiator_kind": "member", "initiator": people["plain"].member_id}
    assert app_discussions._may_decide(team.root, _member(team, people, "plain"), row)        # 发起人
    assert app_discussions._may_decide(team.root, _member(team, people, "approver"), row)
    assert not app_discussions._may_decide(team.root, _member(team, people, "plain"),
                                           {"initiator_kind": "owner", "initiator": "someone"})
    blocked = app_members.without_member_admin(
        True, lambda: app_discussions._may_decide(team.root, _member(team, people, "approver"), row))
    assert blocked is False


def test_every_approval_write_is_audited():
    from src.web.routers.app_api import approvals
    org = "/api/app/organizations/{org_id}/channels/{channel_id}"
    audited = {(route.path.replace(org, ""), route.admin_action) for route in approvals.router.routes
               if getattr(route, "admin_item", None) == "roles.approve"}
    assert audited == {("/spec-cards/{card_id}/approve", "spec.approved"),
                       ("/spec-cards/{card_id}/reject", "spec.rejected"),
                       ("/spec-changes/{change_id}/forward", "spec.change_forwarded"),
                       ("/spec-changes/{change_id}/decline", "spec.change_declined"),
                       ("/verdicts/{verdict_id}/accept", "delivery.accepted"),
                       ("/verdicts/{verdict_id}/send-back", "delivery.rejected"),
                       ("/consensus", "channel.consensus_updated"),
                       ("/delivery-cards/{card_id}/publish", "delivery.pushed")}
