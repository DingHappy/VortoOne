"""ADR-039 第 2 步 6a（后半）：频道共识与 Mission 草案按「批准」放行。

共识：确认、改、撤回、看待确认的建议——所有者，或持有「批准」的成员；「放进团队背景」只是提一条背景修改，仍由所有者决定。
Mission 草案：取消——所有者、设目标的人，或持有「批准」的成员。经手机桥来的成员不认（P4）。
"""
import pytest

from tests.unit.test_admin_approvals_batch6a import _audited, case  # noqa: F401  (case 是夹具)
from tests.unit.test_channel_agents_answer import home, team  # noqa: F401  (夹具)


def _board(team, browser):
    response = browser.get(team.channel + "/board")
    assert response.status_code == 200, response.text
    return response.json().get("agreements", [])


def _message(team, body, thread=None):
    posted = team.owner.post(team.channel + "/messages", json={"body": body, **({"threadId": thread} if thread else {})})
    assert posted.status_code == 200, posted.text
    return posted.json()["id"]


def _suggestion(team):
    root = _message(team, "导出设计")
    message = _message(team, "团队定了，首版只支持 CSV。", root)
    return root, message


@pytest.mark.parametrize("who, sees", [("owner", True), ("approver", True), ("admin", True), ("plain", False)])
def test_suggestions_show_to_whoever_may_approve(case, who, sees):
    team, people = case
    _, message = _suggestion(team)
    assert any(row["messageId"] == message for row in _board(team, people[who])) is sees


@pytest.mark.parametrize("who", ["approver", "admin"])
def test_who_may_approve_confirms_edits_and_withdraws_an_agreement(case, who):
    team, people = case
    root, message = _suggestion(team)
    url, client = team.channel + "/consensus", people[who]
    body = {"messageId": message, "threadId": root, "scope": "topic", "revision": 0, "text": "首版只支持 CSV"}
    saved = client.post(url, json=body)
    assert saved.status_code == 200 and saved.json()["revision"] == 1, saved.text
    assert client.get(f"{url}?messageId={message}").json()["text"] == "首版只支持 CSV"
    assert client.post(url, json={**body, "revision": 1, "scope": "dismissed"}).is_success
    assert _audited(team, "channel.consensus_updated", client)


def test_a_member_without_approve_cannot_touch_agreements(case):
    team, people = case
    root, message = _suggestion(team)
    url, plain = team.channel + "/consensus", people["plain"]
    body = {"messageId": message, "threadId": root, "scope": "topic", "revision": 0, "text": "首版只支持 CSV"}
    assert plain.post(url, json=body).status_code == 403
    assert plain.get(f"{url}?messageId={message}").status_code == 403
    assert not any(row["scope"] == "topic" for row in _board(team, team.owner))


def test_an_approver_through_the_phone_bridge_cannot_confirm(case, monkeypatch):
    team, people = case
    root, message = _suggestion(team)
    monkeypatch.setattr("src.web.routers.app_api._common._via_bridge", lambda request: True)
    body = {"messageId": message, "threadId": root, "scope": "topic", "revision": 0, "text": "首版只支持 CSV"}
    assert people["approver"].post(team.channel + "/consensus", json=body).status_code == 403


def test_putting_an_agreement_into_the_team_context_stays_the_owners_call(case):
    """管理员能提，背景改不改仍由所有者在「提议」里决定（第 1c 批：背景归所有者）。"""
    team, people = case
    assert team.owner.patch(team.base + "/settings", json={"mode": "team", "context": "开发工具",
                                                           "shareChannelContext": True}).status_code == 200
    root, message = _suggestion(team)
    body = {"messageId": message, "threadId": root, "scope": "workspace", "revision": 0, "text": "首版只支持 CSV"}
    answer = people["approver"].post(team.channel + "/consensus", json=body)
    assert answer.status_code == 200, answer.text
    accept = f"{team.base}/proposals/{answer.json()['proposalId']}/accept"
    assert people["approver"].post(accept, json={}).status_code == 403
    assert team.owner.get(team.channel + "/board").json()["context"] == {"background": "开发工具"}
    assert team.owner.post(accept, json={}).status_code == 200


def _mission(team, thread):
    made = team.owner.post(team.base + "/missions", json={"agentId": team.agent, "threadId": thread,
                                                          "goal": "核对测试结果"})
    assert made.status_code == 201, made.text
    return made.json()


@pytest.mark.parametrize("who, allowed", [("approver", True), ("admin", True), ("plain", False)])
def test_who_may_approve_cancels_a_draft_they_did_not_set(case, who, allowed):
    team, people = case
    draft = _mission(team, _message(team, "要不要做导出"))
    route = f"{team.base}/missions/{draft['id']}"
    assert people[who].get(route).json()["canCancelDraft"] is allowed
    answer = people[who].post(route + "/close", json={"outcome": "canceled", "note": "先不做"})
    assert answer.status_code == (200 if allowed else 403), answer.text
    assert team.owner.get(route).json()["status"] == ("canceled" if allowed else "proposed")


def test_an_approver_through_the_phone_bridge_cannot_cancel_a_draft(case, monkeypatch):
    team, people = case
    draft = _mission(team, _message(team, "要不要做导出"))
    monkeypatch.setattr("src.web.routers.app_api.missions._via_bridge", lambda request: True)
    route = f"{team.base}/missions/{draft['id']}"
    assert people["approver"].post(route + "/close", json={"outcome": "canceled"}).status_code == 403
    assert team.owner.get(route).json()["status"] == "proposed"
