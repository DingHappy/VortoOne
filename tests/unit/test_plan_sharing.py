"""所有者把本机个人订阅的 agent 标成共享（ADR-038 第 10 条）：成员这才能按自己的办事级别叫它。

开关只给所有者（经手机桥不给），打开前要确认订阅条款；个人 Codex 和写代码的 agent 没有开关。开关都记团队审计。
"""
import pytest

from src.web.routers.app_api import agents as agents_routes
from tests.unit.test_channel_agents_answer import (  # noqa: F401 - pytest fixtures
    _agent_replies,
    _client,
    _say,
    _until,
    home,
    team,
)
from tests.unit.test_harness_in_channels import _bind_claude


def _row(browser, team, agent_id):
    listed = browser.get(f"{team.base}/agents").json()
    rows = listed.get("agents") if isinstance(listed, dict) else listed
    return next((row for row in rows if row["id"] == agent_id), None)


def _share(browser, team, agent_id, body):
    return browser.put(f"{team.base}/agents/{agent_id}/plan-sharing", json=body)


def _audited(team, action):
    return [row for row in team.owner.get(f"{team.base}/audit").json()["rows"] if row["action"] == action]


def test_only_the_owner_sees_the_switch_and_it_starts_off(team):
    agent_id = _bind_claude(team)
    mine = _row(team.owner, team, agent_id)
    assert mine["planShared"] is False and mine["canManagePlanSharing"] is True
    helper = _row(team.owner, team, team.agent)
    assert "planShared" not in helper and "canManagePlanSharing" not in helper     # 不用个人订阅的没有开关


def test_the_owner_shares_after_acknowledging_the_terms_and_can_take_it_back(team):
    agent_id = _bind_claude(team)
    refused = _share(team.owner, team, agent_id, {"shared": True})
    assert refused.status_code == 400 and refused.json()["error"]["code"] == "plan_sharing.unacknowledged"
    assert _row(team.owner, team, agent_id)["planShared"] is False
    shared = _share(team.owner, team, agent_id, {"shared": True, "acknowledged": True})
    assert shared.status_code == 200, shared.text
    assert shared.json()["planShared"] is True and _row(team.owner, team, agent_id)["planShared"] is True
    assert shared.headers["cache-control"] == "no-store"
    [row] = _audited(team, "agent.plan_shared")
    assert row["actor"]["id"] == team.owner.get("/api/app/me").json()["user"]["id"]
    assert _share(team.owner, team, agent_id, {"shared": False}).json()["planShared"] is False
    assert len(_audited(team, "agent.plan_unshared")) == 1


@pytest.mark.parametrize("body", [{}, {"shared": "yes"}, {"shared": True, "acknowledged": True, "extra": 1}])
def test_a_malformed_change_is_refused(team, body):
    agent_id = _bind_claude(team)
    assert _share(team.owner, team, agent_id, body).status_code == 400
    assert _row(team.owner, team, agent_id)["planShared"] is False


def test_a_member_cannot_share_the_owners_subscription(team):
    agent_id = _bind_claude(team)
    answer = _share(team.member, team, agent_id, {"shared": True, "acknowledged": True})
    assert answer.status_code == 403
    assert _row(team.owner, team, agent_id)["planShared"] is False and not _audited(team, "agent.plan_shared")


def test_the_owner_cannot_share_through_the_phone_bridge(team, monkeypatch):
    agent_id = _bind_claude(team)
    monkeypatch.setattr(agents_routes, "_via_bridge", lambda request: True)
    assert _share(team.owner, team, agent_id, {"shared": True, "acknowledged": True}).status_code == 403
    assert _row(team.owner, team, agent_id)["planShared"] is False


def test_an_agent_without_a_personal_subscription_has_nothing_to_share(team):
    answer = _share(team.owner, team, team.agent, {"shared": True, "acknowledged": True})
    assert answer.status_code == 409 and answer.json()["error"]["code"] == "plan_sharing.not_applicable"


async def test_a_member_can_call_the_agent_once_it_is_shared(team, monkeypatch):
    agent_id = _bind_claude(team)
    called = []

    async def fake_turn(harness_id, prompt, **kwargs):
        called.append(harness_id)
        return {"ok": True, "text": "成员叫到了", "harnessId": harness_id}
    monkeypatch.setattr("src.agents.harness_registry.run_harness_turn", fake_turn)
    assert _share(team.owner, team, agent_id, {"shared": True, "acknowledged": True}).status_code == 200
    async with _client(team, team.member) as member:
        posted = await _say(member, team, "@claude 帮我看看")
        await _until(lambda: _agent_replies(team, team.member, posted["id"]))
    [reply] = _agent_replies(team, team.member, posted["id"])
    assert reply["body"] == "成员叫到了" and called == ["claude-code"]
