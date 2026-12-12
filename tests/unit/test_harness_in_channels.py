"""外部 harness 进频道（ADR-038 第 2 步第一部分）。

- 本机外部引擎是所有者的个人订阅（主人 2026-12-09 定）：频道里大家看得到它的回答，但只有所有者能叫它；
  成员要用，须所有者明确标成共享。
- 用 Harness Hub 绑定的 Claude Code 专员也能进频道、被所有者 @，回答时读到频道分工说明。
"""
import pytest

from src.agents.principal import OWNER, Principal
from src.web import app_views
from src.workflow.members.registry import MemberRegistry
from src.workflow.staff.roles import local_subscription
from tests.unit.test_channel_agents_answer import (  # noqa: F401 - pytest fixtures
    _agent_replies,
    _client,
    _say,
    _until,
    home,
    team,
)


def test_local_subscription_follows_how_the_agent_runs_not_the_engine_name():
    assert local_subscription({"engine": "claude-code", "role": "anything"})
    assert local_subscription({"engine": "codex", "role": "personal-codex-x"})
    assert local_subscription({"engine": "gemini-cli", "role": "harness-specialist-gemini-cli-1a2b"})
    assert local_subscription({"engine": "opencode", "role": "harness-specialist-opencode-1a2b"})
    # 同叫 opencode 的固定项目开发 agent 走中转站的团队 API，不算个人订阅
    assert not local_subscription({"engine": "opencode", "role": "developer"})
    assert not local_subscription({"engine": "vortocode", "role": "reviewer"})


@pytest.mark.parametrize("shared", [False, True])
def test_members_use_a_harness_specialist_only_after_the_owner_shares_it(tmp_path, shared):
    from src.workflow.staff.initiators import plan_allows
    root = str(tmp_path)
    if shared:
        MemberRegistry(root).share_plan(Principal(OWNER, app_views.owner_id(root)), "gem", True)
    member = {"id": "gem", "engine": "gemini-cli", "role": "harness-specialist-gemini-cli-1a2b"}
    assert plan_allows(root, member) is shared


def _bind_claude(team):
    from src.workflow.staff.agent_lifecycle import create_harness_specialist
    owner = Principal(OWNER, app_views.owner_id(team.root))
    handle = create_harness_specialist(team.root, owner, harness_id="claude-code", name="克劳德",
                                       handle="claude", instructions="帮团队看代码")
    agent_id = app_views.member_agent_id(team.root, handle)
    listed = team.owner.get(f"{team.base}/agents").json()
    row = next(item for item in (listed.get("agents") if isinstance(listed, dict) else listed) if item["id"] == agent_id)
    assert row["joinsTeamChannels"] is True and row["localSubscription"] is True   # 界面的频道成员选择器读它
    added = team.owner.post(f"{team.channel}/members", json={"agentId": agent_id})
    assert added.status_code == 204, added.text                     # 以前回 409：Claude Code 进不了频道
    return agent_id


async def test_the_owner_calls_a_claude_code_specialist_in_a_channel(team, monkeypatch):
    from src.memory import team_memory
    team_memory.share(team.root, "product", "优先支持小团队", "owner")
    agent_id = _bind_claude(team)
    sent = []

    async def fake_turn(harness_id, prompt, **kwargs):
        sent.append((harness_id, prompt))
        return {"ok": True, "text": "我看过了，没问题", "harnessId": harness_id}
    monkeypatch.setattr("src.agents.harness_registry.run_harness_turn", fake_turn)
    async with _client(team) as owner:
        posted = await _say(owner, team, "@claude 帮我看看这段")
        await _until(lambda: _agent_replies(team, team.owner, posted["id"]))
    [reply] = _agent_replies(team, team.owner, posted["id"])
    assert reply["body"] == "我看过了，没问题" and reply["author"] == {"type": "agent", "id": agent_id}
    [(harness, prompt)] = sent
    assert harness == "claude-code"
    assert prompt.count("优先支持小团队") == 1
    assert "<vortocode_team_roles>" in prompt and "<vortocode_untrusted_memory>" in prompt
    # 频道里的人都看得到它的回答
    assert [row["body"] for row in _agent_replies(team, team.member, posted["id"])] == ["我看过了，没问题"]


async def test_members_cannot_call_the_owners_personal_subscription(team, monkeypatch):
    _bind_claude(team)
    called = []

    async def fake_turn(harness_id, prompt, **kwargs):
        called.append(harness_id)
        return {"ok": True, "text": "不该被叫到"}
    monkeypatch.setattr("src.agents.harness_registry.run_harness_turn", fake_turn)
    async with _client(team, team.member) as member:
        posted = await _say(member, team, "@claude 帮我看看")
        await _until(lambda: _agent_replies(team, team.member, posted["id"]))
    [reply] = _agent_replies(team, team.member, posted["id"])
    assert "所有者本人的订阅" in reply["body"] and called == []
