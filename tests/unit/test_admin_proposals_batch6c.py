"""ADR-039 第 2 步 6c：专员提议（新建 agent、岗位、部门、开通单）和团队背景的提议仍只由所有者决定。

这些提议都由所有者发起——所有者的主助理在主要聊天里提，或所有者在 Desktop 的表单里提——卡片和待批都在所有者和
主助理的私聊里；批准一条就给 agent 登记身份和权限。决定 7 说管理员看不到任何人的个人空间，决定 8 说管理员不能
给出超过自己的权限，所以「批准」不覆盖它们：有批准权限的成员、默认管理员都看不到、批不了。
"""
import pytest

from src.web import app_views as views
from src.workflow.staff.approvals import StaffApprovals
from src.workflow.staff.registry import StaffRegistry
from tests.unit.test_agent_proposal_cards import NEW
from tests.unit.test_member_agents import ORIGIN, _join, home  # noqa: F401  (home 是夹具)
from tests.unit.test_team_proposal_cards import BUNDLE


@pytest.fixture
def people(home):
    owner = home["owner"]
    owner.headers.update(ORIGIN)
    role = owner.post(f"{home['base']}/roles", json={"name": "拍板", "permissions": ["approve_actions"]}).json()["id"]
    found = {"owner": owner}
    for who, email, roles in (("approver", "app@example.test", [role]), ("admin", "adm@example.test", ["admins"])):
        found[who] = _join(home, email, who)
        found[who].headers.update(ORIGIN)
        assert owner.put(f"{home['base']}/members/{found[who].member_id}/roles",
                         json={"roleIds": roles}).status_code == 200
    return found


def _pending(home, browser):
    answer = browser.get(f"{home['base']}/approvals")
    assert answer.status_code == 200, answer.text
    rows = answer.json()
    rows = rows.get("approvals", rows) if isinstance(rows, dict) else rows
    return [row for row in rows if row.get("tool") == "staff_propose"]


@pytest.mark.parametrize("who", ["approver", "admin"])
def test_an_agent_proposal_stays_the_owners_to_decide(home, people, who):
    proposal = StaffApprovals(home["root"]).propose("sid-owner", "member", dict(NEW), "主人想多一个读材料的帮手",
                                                    origin="assistant")
    [shown] = _pending(home, people["owner"])
    browser, base = people[who], home["base"]
    assert _pending(home, browser) == []
    assert browser.post(f"{base}/approvals/{shown['id']}/approve", json={}).status_code in {403, 404, 409}
    card = views.agent_proposal_card_id(proposal["id"])
    assert browser.get(f"{base}/agent-proposals/{card}").status_code == 403
    assert browser.post(f"{base}/agent-proposals/{card}/create", json={}).status_code == 403
    assert "staff-reader-two" not in {m["id"] for m in StaffRegistry(home["root"]).members()}
    made = people["owner"].post(f"{base}/approvals/{shown['id']}/approve", json={})
    assert made.status_code == 200 and made.json()["status"] == "approved", made.text


@pytest.mark.parametrize("who", ["approver", "admin"])
def test_a_team_bundle_stays_the_owners_to_decide(home, people, who):
    proposal = StaffApprovals(home["root"]).propose("sid-owner", "bundle", BUNDLE, "主人要每天一份晨报",
                                                    origin="assistant")
    route = f"{home['base']}/team-proposals/{views.team_proposal_card_id(proposal['id'])}"
    assert people[who].post(f"{route}/create", json={}).status_code == 403
    assert people[who].post(f"{route}/deny", json={}).status_code == 403
    assert StaffApprovals(home["root"]).get(proposal["id"])["status"] == "pending"


@pytest.mark.parametrize("who", ["approver", "admin"])
def test_team_context_proposals_stay_the_owners_to_decide(home, people, who):
    from src.workflow.members.context_proposals import ContextProposals
    base = home["base"]
    assert home["owner"].patch(f"{base}/settings", json={"mode": "team", "context": "开发工具",
                                                         "shareChannelContext": True}).status_code == 200
    proposal = ContextProposals(home["root"]).propose(by="", initiator=None, task="msg-1", title="补一条背景",
                                                      why="主人想写清楚", after="开发工具\n先服务小团队", tainted=False)
    assert people[who].post(f"{base}/proposals/{proposal['id']}/accept", json={}).status_code == 403
    assert home["owner"].post(f"{base}/proposals/{proposal['id']}/accept", json={}).status_code == 200


def _inbox_mentions(home, browser, proposal_id):
    answer = browser.get(f"{home['base']}/notifications?filter=waiting")
    assert answer.status_code == 200, answer.text
    return proposal_id in answer.text


@pytest.mark.parametrize("who", ["approver", "admin"])
def test_the_proposal_does_not_wait_in_an_admins_inbox(home, people, who):
    proposal = StaffApprovals(home["root"]).propose("sid-owner", "member", dict(NEW), "主人想多一个读材料的帮手",
                                                    origin="assistant")
    assert _inbox_mentions(home, people["owner"], proposal["id"])
    assert not _inbox_mentions(home, people[who], proposal["id"])
