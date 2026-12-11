"""The main assistant's channel turns are fresh, public text-only replies."""

import asyncio
from functools import partial

import httpx
import pytest

from src.agents.principal import MEMBER, OWNER, Principal
from src.llm.providers import ProviderSpec
from src.utils.state_dir import state_dir
from src.web import app_channel_agents, app_channels, app_main_channel_agent, app_views
from src.workflow.members.channels import MAIN_CHANNEL_AGENT
from tests.unit.test_channel_agents_answer import _until
from tests.unit.test_member_agents import _join, home  # noqa: F401 - fixture
from tests.unit.test_team_channels import _create


def _client(home, browser):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=home["app"]), base_url="http://testserver",
                             headers=dict(browser.headers), cookies=dict(browser.cookies))


async def _send(client, channel, body, **extra):
    response = await client.post(f"{channel}/messages", json={"body": body, **extra})
    assert response.status_code == 200, response.text
    return response.json()


def _replies(browser, channel, thread):
    rows = browser.get(f"{channel}/messages", params={"threadId": thread}).json()["messages"]
    return [row for row in rows if row["author"]["type"] == "agent"]


async def test_owner_wakes_only_enrolled_main_in_original_thread_without_using_private_chat(home, monkeypatch):
    from src.llm.client import LLMClient
    from src.memory import team_memory

    team_memory.share(home["root"], "product", "优先支持小团队", "owner")

    owner, member = home["owner"], _join(home)
    channel = _create(home, "main-qa", people=[member.member_id])
    other = _create(home, "unrelated")
    main = home["main"]["id"]
    paths = state_dir(home["root"])
    private = paths / "SOUL.md"
    private.write_text("owner-only-identity-fixture", encoding="utf-8")
    original = {path: path.read_bytes() for path in (private, paths / "main_chat.json")}

    def forbid_private_chat(*_args, **_kwargs):
        raise AssertionError("A main channel turn tried to use the private main chat")

    monkeypatch.setattr(app_views, "main_chat_key", forbid_private_chat)
    monkeypatch.setattr("src.web.routers.app_api.main_chat_bridge", forbid_private_chat)
    monkeypatch.setattr("src.gateway.main_conversation.main_model", lambda root: "selected-model-fixture")
    checked = []

    def target(selected):
        checked.append(selected)
        return ProviderSpec("fixture", "https://chosen.example.test/v1", "synthetic-channel-key"), "served-model"

    monkeypatch.setattr("src.llm.providers.chat_target", target)
    arrived, finish = asyncio.Event(), asyncio.Event()
    observed = []

    async def chat(client, messages, **options):
        observed.append((client.config.base_url, client.config.model, messages, options))
        arrived.set()
        await finish.wait()
        return {"content": "只在这个话题里回复"}

    monkeypatch.setattr(LLMClient, "chat", chat)
    async with _client(home, owner) as owner_api, _client(home, member) as member_api:
        await _send(owner_api, channel, "@VortoOne 没有加入")
        assert owner.post(f"{channel}/members", json={"agentId": main}).status_code == 204
        await _send(owner_api, channel, "只有公开文字，不会唤起")
        await _send(member_api, channel, "@assistant 成员没有调用权限")
        await _send(owner_api, other, "other-channel-fixture")
        sibling = await _send(owner_api, channel, "另一个话题")
        await _send(owner_api, channel, "sibling-thread-fixture", threadId=sibling["id"])
        thread = await _send(owner_api, channel, "目标话题的起点")
        await _send(owner_api, channel, "目标话题里的资料", threadId=thread["id"])
        assert not observed and not app_main_channel_agent._PENDING

        send = partial(_send, owner_api, channel, "@VoRtOoNe 请总结本话题", threadId=thread["id"], clientId="ask-main")
        request = await send()
        await asyncio.wait_for(arrived.wait(), timeout=5)
        assert (await send())["id"] == request["id"]    # Replayed during inference.
        await _send(owner_api, channel, "later-thread-fixture", threadId=thread["id"])
        finish.set()
        await _until(lambda: _replies(owner, channel, thread["id"]))
        assert (await send())["id"] == request["id"]    # Replayed after the reply was committed.
        await _until(lambda: not app_main_channel_agent._PENDING)

    [reply] = _replies(member, channel, thread["id"])
    assert reply["author"] == {"type": "agent", "id": main} and reply["body"] == "只在这个话题里回复"
    assert len(observed) == len(checked) == 1 and checked == ["selected-model-fixture"]
    base, model, messages, options = observed[0]
    assert (base, model) == ("https://chosen.example.test/v1", "served-model")
    assert options == {"max_tokens": 1024}
    assert [row["role"] for row in messages] == ["system", "user"]
    prompt = messages[1]["content"]
    assert prompt.count("优先支持小团队") == 1
    assert "目标话题的起点" in prompt and "目标话题里的资料" in prompt and prompt.endswith("@VoRtOoNe 请总结本话题")
    assert all(phrase not in prompt for phrase in ("sibling-thread-fixture", "other-channel-fixture", "later-thread-fixture",
                                                   "owner-only-identity-fixture", "成员没有调用权限"))
    assert all(path.read_bytes() == value for path, value in original.items())
    assert not home["pool"].jobs
    assert member.post(f"{home['base']}/dms", json={"agentId": main}).status_code == 404


async def test_removed_main_does_not_post_an_in_flight_reply(home, monkeypatch):
    owner, main = home["owner"], home["main"]["id"]
    channel = _create(home, "remove-main")
    assert owner.post(f"{channel}/members", json={"agentId": main}).status_code == 204
    arrived, finish = asyncio.Event(), asyncio.Event()

    async def reply(_root, _text):
        arrived.set()
        await finish.wait()
        return "不可公开的过期回复"

    monkeypatch.setattr(app_main_channel_agent, "_reply", reply)
    async with _client(home, owner) as api:
        sent = await _send(api, channel, "@assistant 请回复")
        await asyncio.wait_for(arrived.wait(), timeout=5)
        assert owner.delete(f"{channel}/members/agents/{main}").status_code == 204
        finish.set()
        await _until(lambda: not app_main_channel_agent._PENDING)
    assert _replies(owner, channel, sent["id"]) == []


async def test_main_channel_discards_a_reply_after_its_shared_sources_change(home, monkeypatch):
    from src.memory import team_memory

    fact = team_memory.share(home["root"], "context", "暂时共享的事实", "owner")
    owner, main = home["owner"], home["main"]["id"]
    channel = _create(home, "stale-main")
    assert owner.post(f"{channel}/members", json={"agentId": main}).status_code == 204
    arrived, finish = asyncio.Event(), asyncio.Event()

    async def reply(_root, text):
        assert "暂时共享的事实" in text
        arrived.set()
        await finish.wait()
        return "含过期共享事实的回复"

    monkeypatch.setattr(app_main_channel_agent, "_reply", reply)
    async with _client(home, owner) as api:
        sent = await _send(api, channel, "@assistant 请回复")
        try:
            await asyncio.wait_for(arrived.wait(), timeout=5)
            team_memory.set_archived(home["root"], fact["id"], True)
        finally:
            finish.set()
        await _until(lambda: not app_main_channel_agent._PENDING)
    assert _replies(owner, channel, sent["id"]) == []


def test_main_alias_respects_existing_specialist_handles(home):
    from types import SimpleNamespace

    root = home["root"]
    owner = Principal(OWNER, app_views.owner_id(root))
    service = SimpleNamespace(agents_here=lambda *_: {MAIN_CHANNEL_AGENT, "assistant", "specialist"})
    assert app_channel_agents.mentioned(root, service, owner, "channel", "@assistant @VortoOne") == [
        "assistant", MAIN_CHANNEL_AGENT,
    ]
    assert app_channel_agents.mentioned(root, service, Principal(MEMBER, "member"), "channel",
                                        "@assistant @VortoOne") == ["assistant"]
    service.agents_here = lambda *_: {MAIN_CHANNEL_AGENT, "vortoone"}
    assert app_channel_agents.mentioned(root, service, owner, "channel", "@VortoOne @vortoone") == ["vortoone"]


def test_main_prompt_stops_at_the_exact_trigger_even_when_later_replies_already_exist(home):
    root = home["root"]
    owner = Principal(OWNER, app_views.owner_id(root))
    channel = _create(home, "prompt-cutoff").rsplit("/", 1)[1]
    service = app_channels.channels(root)
    thread = service.post(owner, channel, "这条是话题起点")["id"]
    service.post(owner, channel, "触发之前的资料", thread=thread)
    trigger = service.post(owner, channel, "@assistant 求总结", thread=thread)
    service.post(owner, channel, "就算调度晚开始也不能读取这条", thread=thread)

    prompt = app_main_channel_agent._input(service, owner, channel, trigger)
    assert "触发之前的资料" in prompt and prompt.endswith("@assistant 求总结")
    assert prompt.count("@assistant 求总结") == 1 and "调度晚开始" not in prompt


async def test_missing_main_model_choice_does_not_fall_back_to_another_provider(home, monkeypatch):
    from src.llm import client
    from src.llm.endpoints import EndpointUnavailable

    def no_client(*_args, **_kwargs):
        raise AssertionError("A removed explicit model must never fall back to another provider")

    monkeypatch.setattr(client, "LLMClient", no_client)
    monkeypatch.setattr("src.gateway.main_conversation.main_model", lambda _root: "removed-model")
    monkeypatch.setattr("src.llm.providers.chat_target", lambda _choice: None)
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-synthetic-default-key")
    with pytest.raises(EndpointUnavailable):
        await app_main_channel_agent._reply(home["root"], "这段频道文字不能发给另一家")
