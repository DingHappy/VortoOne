"""成员的私人助理找团队 agent 办事、联网（ADR-032 第 3d 步）：与他在 agent 私聊里派活同一套判定。"""
import asyncio
import json

import pytest

from src.gateway import agent_session
from src.web import app_member_assistant as assistant
from src.workflow.members.registry import MemberRegistry
from src.workflow.tasks.tasks import TaskLedger
from tests.unit.test_member_agents import ORIGIN, OWNER_P, _join, home  # noqa: F401 - pytest fixture


def _scripted(calls):
    class LLM:
        def __init__(self):
            self.turn = 0

        async def chat(self, messages, **kwargs):
            self.turn += 1
            step = calls[self.turn - 1] if self.turn <= len(calls) else None
            if step is None:
                return {"content": "好的。"}
            return {"content": json.dumps({"tool": step[0], "args": step[1]})}
    return LLM


@pytest.fixture
def scripted(home, monkeypatch):
    monkeypatch.setenv("VORTOONE_NATIVE_TOOLS", "0")
    monkeypatch.setattr("src.web.app_views.model_connected", lambda: True)
    plan = {"calls": []}
    real = agent_session.build_session

    def with_llm(*args, **kwargs):
        return real(*args, llm=_scripted(plan["calls"])(), **kwargs)
    monkeypatch.setattr(agent_session, "build_session", with_llm)
    assistant.reset()
    home["plan"] = plan
    yield home
    assistant.reset()


def _tools(home, member_id):
    return set(assistant._session(home["root"], member_id)["agent"].tools)


def test_web_follows_the_act_level_and_team_tools_are_there(scripted):
    home = scripted
    ana = _join(home)
    names = _tools(home, ana.member_id)
    assert {"web_search", "web_fetch", "team_agents", "assign_to_agent", "my_agent_tasks"} <= names
    assistant.reset()
    everyone = f"{home['base']}/roles/everyone"
    assert home["owner"].patch(everyone, json={"actLevel": "none"}).status_code == 204
    assert not {"web_search", "web_fetch"} & _tools(home, ana.member_id)


async def _settle(predicate, rounds=300):
    for _ in range(rounds):
        if predicate():
            return True
        await asyncio.sleep(0.01)
    return False


async def test_assigning_asks_first_then_files_a_task_as_the_member(scripted):
    from httpx import ASGITransport, AsyncClient

    home = scripted
    ana = _join(home)
    staff = home["staff"]["id"]
    home["plan"]["calls"] = [("assign_to_agent", {"agent": staff, "task": "整理一下这周的会议纪要"})]
    base, channel = home["base"], assistant.channel_id(home["root"], ana.member_id)
    async with AsyncClient(transport=ASGITransport(app=home["app"]), base_url="http://testserver", headers=ORIGIN,
                           cookies=dict(ana.cookies.items())) as client:
        await client.post(f"{base}/channels/{channel}/messages", json={"body": "帮我把会议纪要交给专员"})
        assert await _settle(lambda: assistant.approvals(home["root"], ana.member_id))
        assert not home["pool"].jobs                                  # 批准前什么都没交出去
        card, = assistant.approvals(home["root"], ana.member_id)
        assert (await client.post(f"{base}/approvals/{card['id']}/approve", json={})).status_code == 200
        assert await _settle(lambda: not assistant.runs(home["root"], ana.member_id))
    mine = [task for task in TaskLedger(home["root"]).list(limit=20)
            if (task.collaboration.get("dispatch") or {}).get("initiator") == {"kind": "member", "id": ana.member_id}]
    assert len(mine) == 1 and mine[0].prompt == "整理一下这周的会议纪要"


async def test_an_agent_the_member_cannot_use_is_refused(scripted):
    home = scripted
    ana = _join(home)
    MemberRegistry(home["root"]).set_act_level_on(OWNER_P, home["staff"]["id"], ana.member_id, "none")
    agent = assistant._session(home["root"], ana.member_id)["agent"]
    listed = json.loads(await agent.tools["team_agents"].handler({}))
    assert listed == []
    answer = await agent.tools["assign_to_agent"].handler({"agent": home["staff"]["id"], "task": "帮我看看"})
    assert "没有你能用的 agent" in answer and not home["pool"].jobs


async def test_members_see_only_their_own_task_status(scripted):
    home = scripted
    ana, lee = _join(home), _join(home, "lee@example.com", "小李")
    from src.web import app_members
    from src.agents.principal import MEMBER, Principal
    from src.web.app_bridge import main_chat_bridge
    await main_chat_bridge(home["root"])
    mine = app_members.member_send_task(home["root"], Principal(MEMBER, lee.member_id, home["root"]),
                                        home["staff"]["id"], "小李的事")
    ana_view = json.loads(await assistant._session(home["root"], ana.member_id)["agent"].tools["my_agent_tasks"].handler({}))
    lee_view = json.loads(await assistant._session(home["root"], lee.member_id)["agent"].tools["my_agent_tasks"].handler({}))
    assert ana_view == [] and [row["task"] for row in lee_view] == [mine["id"]]
