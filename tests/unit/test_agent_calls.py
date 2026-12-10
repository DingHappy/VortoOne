"""agent 在话题里 @ agent（ADR-038 第 4 步）：按角色卡放行、6 轮刹车、权限按最初发起人封顶。"""
import asyncio
import json


from src.agents.principal import OWNER, Principal
from src.web import app_views
from src.workflow.staff.agent_lifecycle import create_harness_specialist
from tests.unit.test_channel_agents_answer import (  # noqa: F401 - pytest fixtures
    _agent_replies,
    _client,
    _say,
    _until,
    home,
    team,
)
from tests.unit.test_specs import _call, _specialist


def _card(team, agent_id, role):
    """按内置角色的默认分工写卡（开发交给测试，测试交给所有者）。"""
    from src.workflow.members.team_cards import default_card
    assert team.owner.put(f"{team.base}/team-cards/agent/{agent_id}", json={"card": default_card(role)}).status_code == 200


def _agent(team, handle, role):
    _specialist(team, handle, role, team.channel)
    _card(team, app_views.member_agent_id(team.root, handle), role)


def _thread(team, root_id):
    return team.owner.get(f"{team.channel}/messages", params={"threadId": root_id}).json()["messages"]


def _stranger(team, handle):
    owner = Principal(OWNER, app_views.owner_id(team.root))
    create_harness_specialist(team.root, owner, harness_id="claude-code", name=handle, handle=handle,
                              instructions="x")
    agent_id = app_views.member_agent_id(team.root, handle)
    assert team.owner.post(f"{team.channel}/members", json={"agentId": agent_id}).status_code == 204


async def test_an_agent_reply_calls_the_agents_its_role_card_allows(team, monkeypatch):
    """开发（原生）回答里 @ 测试和一个没写卡的 agent：测试被叫起来，另一个不叫；发起人一路是所有者。"""
    team.owner.headers.update({"Origin": "http://testserver"})
    _card(team, team.agent, "dev")
    _agent(team, "checker", "qa")
    _stranger(team, "stranger")
    called = []

    async def harness(harness_id, prompt, **kwargs):
        called.append(prompt)
        return {"ok": True, "text": "检查完了", "harnessId": harness_id}
    monkeypatch.setattr("src.agents.harness_registry.run_harness_turn", harness)
    team.seen.reply = "做完了 @checker 请检查，@stranger 也看看"
    async with _client(team) as owner:
        posted = await _say(owner, team, "@helper 做一下")
        await _until(lambda: any(row["body"] == "检查完了" for row in _thread(team, posted["id"])))
        await asyncio.sleep(0.3)
    assert len(called) == 1 and "做完了" in called[0]
    from src.workflow.tasks.tasks import TaskLedger
    [task] = [task for task in TaskLedger(team.root).list()
              if ((task.collaboration or {}).get("dispatch") or {}).get("member") == "checker"]
    dispatch = task.collaboration["dispatch"]
    assert dispatch.get("initiator") is None and dispatch["channel_mention_agent"] == team.agent   # 所有者发起、经 helper
    assert not any("stranger" == (row.get("author") or {}).get("id") for row in _thread(team, posted["id"]))


async def test_a_member_started_chain_stays_member_capped(team, monkeypatch):
    """成员叫的原生 agent 在回答里 @ 所有者个人订阅的 agent：按成员身份核对，叫不动。"""
    team.owner.headers.update({"Origin": "http://testserver"})
    _card(team, team.agent, "dev")
    _agent(team, "checker", "qa")
    called = []

    async def harness(harness_id, prompt, **kwargs):
        called.append(prompt)
        return {"ok": True, "text": "x", "harnessId": harness_id}
    monkeypatch.setattr("src.agents.harness_registry.run_harness_turn", harness)
    team.seen.reply = "@checker 请检查"
    async with _client(team, team.member) as member:
        posted = await _say(member, team, "@helper 做一下")
        await _until(lambda: any("所有者本人的订阅" in row["body"] for row in _thread(team, posted["id"])))
    assert called == []


def _owner_pushes(monkeypatch):
    pushed = []

    def make_notifier(root, *, source="", mobile_category=None, **kwargs):
        async def notify(text, **_):
            pushed.append((source, text, mobile_category))
            return True
        return notify
    monkeypatch.setattr("src.scheduling.notices.make_notifier", make_notifier)
    return pushed


async def test_an_agent_asking_the_owner_to_decide_pushes_to_the_owners_phone(team, monkeypatch):
    """请拍板 @ 所有者：推一条，不带原文、按话题标来源（投递器据此在同一话题里去重、守安静时段）；普通发言不推。"""
    team.owner.headers.update({"Origin": "http://testserver"})
    _agent(team, "builder", "dev")
    pushed = _owner_pushes(monkeypatch)

    async def harness(harness_id, prompt, *, team_mcp=None, **kwargs):
        server = json.load(open(team_mcp[0], encoding="utf-8"))["mcpServers"]["vortoone_team"]
        assert (await _call(server, "post", {"text": "进度：做了一半"}))["isError"] is False
        assert (await _call(server, "ask_decision", {"question": "用方案 A 还是 B？"}))["isError"] is False
        return {"ok": True, "text": "等拍板", "harnessId": harness_id}
    monkeypatch.setattr("src.agents.harness_registry.run_harness_turn", harness)
    async with _client(team) as owner:
        posted = await _say(owner, team, "@builder 开始")
        await _until(lambda: pushed or None)
    [(source, text, category)] = pushed
    assert source == f"channel-mention:{team.channel_id}:{posted['id']}" and category == "replies"
    assert "方案" not in text


async def test_six_agent_rounds_without_a_person_pause_the_topic_until_someone_speaks(team, monkeypatch):
    team.owner.headers.update({"Origin": "http://testserver"})
    pushed = _owner_pushes(monkeypatch)
    _agent(team, "builder", "dev")
    _agent(team, "checker", "qa")
    calls, turn = [], {"next": "builder"}

    async def harness(harness_id, prompt, *, team_mcp=None, **kwargs):
        server = json.load(open(team_mcp[0], encoding="utf-8"))["mcpServers"]["vortoone_team"]
        calls.append(prompt)
        other = "checker" if turn["next"] == "builder" else "builder"
        turn["next"] = other
        posted = await _call(server, "post", {"text": f"@{other} 第 {len(calls)} 手，请接着"})
        assert posted["isError"] is False, posted
        return {"ok": True, "text": f"回合{len(calls)}", "harnessId": harness_id}
    monkeypatch.setattr("src.agents.harness_registry.run_harness_turn", harness)

    def paused(root_id):
        return [row for row in _thread(team, root_id) if row["body"].startswith("【暂停】")]

    async with _client(team) as owner:
        posted = await _say(owner, team, "@builder 开始")
        await _until(lambda: paused(posted["id"]), timeout=30)
        await asyncio.sleep(0.5)
        assert len(calls) == 7                              # 人叫的 1 次 + agent 之间 6 轮
        [note] = paused(posted["id"])
        assert "@owner" in note["body"]
        assert pushed                                       # 请人看一眼也推到所有者手机
        # 有人说话：计数归零，接着做
        turn["next"] = "builder"
        await _say(owner, team, "@builder 继续", threadId=posted["id"])
        await _until(lambda: len(calls) >= 9, timeout=30)
