"""成员在界面上用自己的私人助理（ADR-032 第 3c 步）：只有他看得到、只有他批得了、记录在他自己的个人空间。"""
import asyncio
import json

import pytest

from src.gateway import agent_session
from src.utils.state_dir import state_dir
from src.web import app_member_assistant as assistant
from src.workflow.members.personal_space import space_root
from tests.unit.test_member_agents import ORIGIN, _join, home  # noqa: F401 - pytest fixture

NOTE = "小王每周三下午固定开组会"


class ScriptedLLM:
    """先要求记一条记忆，看到工具结果后回一句话。"""

    def __init__(self):
        self.calls = 0

    async def chat(self, messages, **kwargs):
        self.calls += 1
        if self.calls == 1:
            return {"content": json.dumps({"tool": "save_memory", "args": {"content": NOTE}})}
        return {"content": "好的，记下了。"}


@pytest.fixture
def scripted(home, monkeypatch):
    monkeypatch.setenv("VORTOONE_NATIVE_TOOLS", "0")
    monkeypatch.setattr("src.web.app_views.model_connected", lambda: True)
    real = agent_session.build_session

    def with_llm(*args, **kwargs):
        return real(*args, llm=ScriptedLLM(), **kwargs)
    monkeypatch.setattr(agent_session, "build_session", with_llm)
    assistant.reset()
    yield home
    assistant.reset()


def _own_channel(home, member):
    return assistant.channel_id(home["root"], member.member_id)


async def _settle(predicate, *, rounds=200):
    for _ in range(rounds):
        if predicate():
            return True
        await asyncio.sleep(0.01)
    return False


def test_each_member_sees_only_their_own_assistant(scripted):
    home = scripted
    ana, lee = _join(home), _join(home, "lee@example.com", "小李")
    base = home["base"]
    ana_agents = {a["id"]: a for a in ana.get(f"{base}/agents").json()["agents"]}
    lee_agents = {a["id"]: a for a in lee.get(f"{base}/agents").json()["agents"]}
    mine, theirs = assistant.agent_id(home["root"], ana.member_id), assistant.agent_id(home["root"], lee.member_id)
    assert mine in ana_agents and theirs not in ana_agents
    assert theirs in lee_agents and mine not in lee_agents
    main = home["main"]["id"]
    assert home["main"]["assistantKind"] == "main" and "assistantKind" not in home["agent"]
    assert home["owner"].get(f"{base}/agents/{main}").json()["assistantKind"] == "main"
    for member, agents, own in ((ana, ana_agents, mine), (lee, lee_agents, theirs)):
        assert main not in agents and member.get(f"{base}/agents/{main}").status_code == 404
        assert agents[own]["assistantKind"] == "personal" and agents[own]["ownerUserId"] == member.member_id
        assert member.get(f"{base}/agents/{own}").json()["assistantKind"] == "personal"
    assert lee.get(f"{base}/agents/{mine}").status_code == 404
    assert {mine, theirs}.isdisjoint(a["id"] for a in home["owner"].get(f"{base}/agents").json()["agents"])
    dm = next(d for d in ana.get(f"{base}/dms").json()["dms"] if d["with"]["id"] == mine)
    assert dm["channelId"] == _own_channel(home, ana)
    assert ana.post(f"{base}/dms", json={"agentId": mine}).json()["channelId"] == dm["channelId"]
    assert lee.post(f"{base}/dms", json={"agentId": mine}).status_code == 404


def test_others_cannot_read_or_post_into_someones_assistant(scripted):
    home = scripted
    ana, lee = _join(home), _join(home, "lee@example.com", "小李")
    url = f"{home['base']}/channels/{_own_channel(home, ana)}/messages"
    for client in (lee, home["owner"]):
        assert client.get(url).status_code == 404
        assert client.post(url, json={"body": "帮我看看"}).status_code == 404


async def test_a_turn_asks_the_member_and_writes_only_into_their_space(scripted):
    from httpx import ASGITransport, AsyncClient

    home = scripted
    ana, lee = _join(home), _join(home, "lee@example.com", "小李")
    base, channel = home["base"], _own_channel(home, ana)
    transport = ASGITransport(app=home["app"])
    async with AsyncClient(transport=transport, base_url="http://testserver", headers=ORIGIN,
                           cookies=dict(ana.cookies.items())) as client:
        sent = await client.post(f"{base}/channels/{channel}/messages", json={"body": "记住我周三开组会", "clientId": "c1"})
        assert sent.status_code == 200 and sent.json()["author"] == {"type": "person", "id": ana.member_id}
        assert await _settle(lambda: assistant.approvals(home["root"], ana.member_id))
        card, = (await client.get(f"{base}/approvals")).json()["approvals"]
        assert card["channelId"] == channel and NOTE in card["detail"]
        waiting = (await client.get(f"{base}/notifications", params={"filter": "waiting"})).json()
        assert [item["source"]["approvalId"] for item in waiting["items"]] == [card["id"]]
        # 别人和所有者都批不了
        assert lee.post(f"{base}/approvals/{card['id']}/approve", json={}).status_code in (403, 409)
        assert home["owner"].post(f"{base}/approvals/{card['id']}/approve", json={}).status_code == 409
        assert lee.get(f"{base}/approvals").json()["approvals"] == []
        decided = await client.post(f"{base}/approvals/{card['id']}/approve", json={})
        assert decided.status_code == 200 and decided.json()["decidedByUserId"] == ana.member_id
        assert await _settle(lambda: not assistant.runs(home["root"], ana.member_id))
        bodies = [row["body"] for row in (await client.get(f"{base}/channels/{channel}/messages")).json()["messages"]]
    assert bodies[-1] == "好的，记下了。"
    ana_store = state_dir(space_root(home["root"], ana.member_id)).glob("sessions.db*")
    assert any(NOTE.encode() in path.read_bytes() for path in ana_store)
    owner_db = state_dir(home["root"]) / "sessions.db"
    assert not owner_db.exists() or NOTE.encode() not in owner_db.read_bytes()


async def test_owner_full_trust_is_not_lent_and_refusal_saves_nothing(scripted):
    from httpx import ASGITransport, AsyncClient
    from src.gateway.trust_setting import set_trust_level

    home = scripted
    set_trust_level(home["root"], "full")              # 所有者自己的档位
    ana = _join(home)
    base, channel = home["base"], _own_channel(home, ana)
    async with AsyncClient(transport=ASGITransport(app=home["app"]), base_url="http://testserver", headers=ORIGIN,
                           cookies=dict(ana.cookies.items())) as client:
        await client.post(f"{base}/channels/{channel}/messages", json={"body": "记住我周三开组会"})
        assert await _settle(lambda: assistant.approvals(home["root"], ana.member_id))   # 照样问他
        card, = assistant.approvals(home["root"], ana.member_id)
        assert (await client.post(f"{base}/approvals/{card['id']}/refuse", json={})).status_code == 200
        assert await _settle(lambda: not assistant.runs(home["root"], ana.member_id))
    store = state_dir(space_root(home["root"], ana.member_id)).glob("sessions.db*")
    assert not any(NOTE.encode() in path.read_bytes() for path in store)


def test_the_monthly_limit_stops_new_turns(scripted, monkeypatch):
    home = scripted
    ana = _join(home)

    def over(_root, _member):
        raise ValueError("你这个月的用量到上限了")
    monkeypatch.setattr("src.workflow.usage_month.check_member", over)
    answer = ana.post(f"{home['base']}/channels/{_own_channel(home, ana)}/messages", json={"body": "在吗"})
    assert answer.status_code == 409 and "上限" in answer.json()["error"]["message"]


def test_the_member_can_subscribe_to_their_own_assistant_only(scripted):
    home = scripted
    ana, lee = _join(home), _join(home, "lee@example.com", "小李")
    org = home["base"].rsplit("/", 1)[1]
    with ana.websocket_connect(f"/api/ws?orgId={org}", headers=ORIGIN) as socket:
        assert socket.receive_json()["type"] == "ready"
        socket.send_text(json.dumps({"type": "subscribe", "channelId": _own_channel(home, ana)}))
        assert socket.receive_json()["type"] == "subscribed"
        socket.send_text(json.dumps({"type": "subscribe", "channelId": _own_channel(home, lee)}))
        refused = socket.receive_json()
        assert refused["type"] == "error" and refused["code"] == "not_found"
