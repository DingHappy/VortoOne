"""Exercise authenticated HTTP, real roster and policy. Replace only the model request."""
import pytest

from src.llm import desktop_models, endpoints
from src.llm.client import LLMClient
from src.web import app_views as views
from tests.unit.test_channel_agents_answer import _agent_replies, _client, _say, _tasks, team  # noqa: F401
from tests.unit.test_channel_codex_consult import dev  # noqa: F401
from tests.unit.test_delivery_cards import project  # noqa: F401
from tests.unit.test_member_agents import OWNER_P, home  # noqa: F401
from tests.unit.test_team_channels import _override

LOOPBACK = "http://127.0.0.1:1234/v1"
CLOUD = "https://external.invalid/v1"


def private_channel(team, *, agents=()):
    result = team.owner.post(f"{team.base}/channels", json={
        "name": "仅用本机", "visibility": "private", "localOnly": True,
        "userIds": [team.member.member_id], "agentIds": list(agents),
    })
    assert result.status_code == 201, result.text
    assert result.json()["localOnly"]
    team.channel_id = result.json()["id"]
    team.channel = f"{team.base}/channels/{team.channel_id}"
    assert team.member.get(f"{team.channel}/card").json()["localOnly"]


def capture_model(monkeypatch, endpoint, reply):
    calls = []
    monkeypatch.setenv("OPENAI_API_BASE", endpoint)
    monkeypatch.setenv("DEFAULT_MODEL", "fixture")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_CUSTOM_HEADERS", raising=False)
    monkeypatch.setattr(desktop_models, "saved", lambda: (None, []))

    async def receive(self, client, config, messages, model, temperature, max_tokens, stream, tools):
        calls.append((config.base_url, messages, tools))
        return {"content": reply(messages[-1]["content"])}

    monkeypatch.setattr(LLMClient, "_chat_request", receive)
    return calls


def test_local_setting_is_private_owner_only_and_cannot_be_relaxed(team):
    path = f"{team.base}/channels"
    body = {"name": "private", "localOnly": True}
    assert not team.owner.get(f"{team.channel}/card").json()["localOnly"]
    assert team.owner.post(path, json=body).status_code in (400, 422)
    assert team.member.post(path, json={**body, "visibility": "private"}).status_code == 403
    private_channel(team)
    for update in ({"autoContinue": True}, {"visibility": "public"}, {"localOnly": False}):
        assert team.owner.patch(team.channel, json=update).status_code in (403, 422)
    assert team.owner.get(f"{team.channel}/card").json()["localOnly"]


def test_no_main_assistant_via_creation_invite_or_bulk_edit(team):
    main = views.main_agent_id(team.root)
    body = {"name": "private", "visibility": "private", "localOnly": True, "agentIds": [main]}
    assert team.owner.post(f"{team.base}/channels", json=body).status_code == 403
    private_channel(team)
    assert team.owner.post(f"{team.channel}/members", json={"agentId": main}).status_code == 403
    assert team.owner.put(f"{team.base}/agents/{main}/channels",
                          json={"channels": [{"channelId": team.channel_id}]}).status_code == 403


def test_personal_codex_cannot_be_added_or_moved_to_a_local_channel(team, dev):
    original = team.channel_id
    private_channel(team)
    assert team.owner.post(f"{team.channel}/members", json={"agentId": dev}).status_code == 403
    route = f"{team.base}/agents/{dev}/channels"
    assert team.owner.put(route, json={"channels": [{"channelId": team.channel_id}]}).status_code == 403
    assert [row["id"] for row in team.owner.get(route).json()["channels"]] == [original]


async def test_no_draft_delegation_mission_media_or_person_request(team, monkeypatch):
    private_channel(team, agents=[team.agent])
    calls = capture_model(monkeypatch, LOOPBACK, lambda _: "不得调用")
    monkeypatch.setattr("src.web.routers.app_api.chat._voice_on", lambda root: True)
    async with _client(team) as owner:
        source = await _say(owner, team, "在这里讨论")
        await _say(owner, team, "起一个话题", threadId=source["id"], openThread=True)
        person = team.member.member_id
        path = f"{team.channel}/messages"
        assert (await owner.post(path, json={"body": "请协助", "personRequests": [
            {"personId": person, "kind": "help"}]})).status_code == 403
        assert (await owner.post(path, json={"body": "", "media": {"type": "gif"}})).status_code == 403
        assert (await owner.post(f"{team.channel}/voice")).status_code == 403
        assert (await owner.post(f"{path}/{source['id']}/task", json={
            "clientId": "new-task", "title": "创建任务", "assignee": {"type": "person", "id": person},
        })).status_code == 403
        assert (await owner.post(f"{team.base}/missions", json={
            "agentId": team.agent, "threadId": source["id"], "goal": "整理资料",
        })).status_code == 403
    assert not calls and not team.seen.prompts and not _tasks(team)


async def test_denied_talk_permission_does_not_block_human_chat_or_enable_local_inference(team, monkeypatch):
    private_channel(team, agents=[team.agent])
    calls = capture_model(monkeypatch, LOOPBACK, lambda _: "不得调用")
    assert _override(team.owner, team.channel, "person", team.member.member_id, deny=["talk_to_agents"]).is_success
    async with _client(team, team.member) as member:
        sent = await _say(member, team, "@helper 帮忙")
    [reply] = _agent_replies(team, team.owner, sent["id"])
    assert "权限" in reply["body"]
    assert not calls and not team.seen.prompts and not _tasks(team)


def test_plain_person_mention_can_be_read_but_not_drafted_by_personal_assistant(team, monkeypatch):
    from tests.unit.test_person_mentions import _items, _request

    private_channel(team)
    monkeypatch.setattr("src.web.app_member_assistant.draft_mention_reply",
                        lambda *_: pytest.fail("本机频道不能调用私人助理"))
    text = f"@{team.member.member_id} 这是人之间的提醒"
    assert team.owner.post(f"{team.channel}/messages", json={"body": text}).status_code == 200
    [notice] = _items(team.member, vars(team))
    url = _request(vars(team), notice)
    detail = team.member.get(url).json()
    assert detail["message"]["body"] == text and not detail["canDraft"]
    assert team.member.post(url + "/draft").status_code == 503


async def test_local_answers_count_toward_initiator_and_channel_limits_without_saving_prompt(team, monkeypatch):
    from datetime import date
    from src.llm.usage_ledger import current_source
    from src.workflow import usage_month
    from src.workflow.members.registry import MemberRegistry

    private_channel(team, agents=[team.agent])
    observed = []
    calls = capture_model(monkeypatch, LOOPBACK, lambda _: observed.append(current_source()) or "完成")
    registry = MemberRegistry(team.root)
    person = team.member.member_id
    async with _client(team, team.member) as member:
        sent = await _say(member, team, "@helper 请核对名单")
        [answer] = _agent_replies(team, team.owner, sent["id"])
        assert answer["body"] == "完成"
        usage_month.set_limits(registry, OWNER_P, {"people": {person: 0}, "onLimit": "block"})
        blocked = await _say(member, team, "@helper 这里应被个人额度拦下")
        assert "这个月" in _agent_replies(team, team.owner, blocked["id"])[0]["body"]
        usage_month.set_limits(registry, OWNER_P, {"people": {}, "channels": {team.channel_id: 0}})
        blocked = await _say(member, team, "@helper 这里应被频道额度拦下")
        assert "本周" in _agent_replies(team, team.owner, blocked["id"])[0]["body"]
    assert len(calls) == len(observed) == 1 and not _tasks(team)
    monkeypatch.setattr("src.llm.usage_ledger.day_usage", lambda _: {observed[0]: {"calls": 1}})
    [entry] = usage_month.entries(team.root, date.today(), date.today())
    assert (entry.agent, entry.person, entry.channel, entry.task) == ("helper", person, team.channel_id, None)


async def test_explicit_remote_agent_cannot_silently_use_local_default_or_vice_versa(team, monkeypatch):
    private_channel(team, agents=[team.agent])
    calls = capture_model(monkeypatch, LOOPBACK, lambda _: "本机回答")
    profiles = [desktop_models.DesktopModel("outside", CLOUD, "cloud", "key"),
                desktop_models.DesktopModel("inside", LOOPBACK, "local", "")]
    monkeypatch.setattr(desktop_models, "saved", lambda: (None, profiles))
    async with _client(team) as owner:
        for index, profile in enumerate(profiles):
            if index:
                monkeypatch.setenv("OPENAI_API_BASE", CLOUD)
            staff = team.service.registry
            staff.register_member({**staff.member("helper"), "model": profile.choice})
            sent = await _say(owner, team, "@helper 问题")
            [reply] = _agent_replies(team, team.owner, sent["id"])
            assert ("本机回答" if index else "没有可用的本机模型") in reply["body"]
            assert len(calls) == index
    assert calls[0][0] == LOOPBACK and not team.seen.prompts and not _tasks(team)


async def test_local_only_current_message_no_tools_no_history_no_retry(team, monkeypatch):
    private_channel(team, agents=[team.agent])
    calls = capture_model(monkeypatch, "http://localhost:1234/v1", lambda _: "处理结果")
    async with _client(team) as owner:
        previous = await _say(owner, team, "不能出现在下一轮的内容")
        request = "@helper 这次只问一个问题"
        posted = await _say(owner, team, request, replyTo=previous["id"], clientId="once")
        await _say(owner, team, request, replyTo=previous["id"], clientId="once")
    assert len(calls) == 1, _agent_replies(team, team.owner, posted["id"])
    [(base, messages, tools)] = calls
    assert base == LOOPBACK and not tools and len(messages) == 2
    assert messages[-1] == {"role": "user", "content": request}
    assert previous["body"] not in str(messages)
    assert not team.seen.prompts and not _tasks(team)


@pytest.mark.parametrize("endpoint", [CLOUD, "http://192.168.0.1:1234/v1", "https://localhost.evil.invalid",
                                      "http://user@localhost:8888/v1", "http://127.0.0.1:8888/v1?forward=1"])
async def test_nonlocal_or_ambiguous_endpoint_denied_before_any_prompt(team, monkeypatch, endpoint):
    private_channel(team, agents=[team.agent])
    calls = capture_model(monkeypatch, endpoint, lambda _: "不得调用")
    async with _client(team) as owner:
        posted = await _say(owner, team, "@helper 汇总内部资料")
    [answer] = _agent_replies(team, team.owner, posted["id"])
    assert "没有可用的本机模型" in answer["body"]
    assert "内部资料" not in answer["body"]
    assert not calls and not team.seen.prompts and not _tasks(team)


async def test_endpoint_rotation_to_cloud_and_recommendation_blocked(team, monkeypatch):
    private_channel(team, agents=[team.agent])
    calls = capture_model(monkeypatch, LOOPBACK, lambda _: "不得调用")
    monkeypatch.setattr(endpoints, "resolve", lambda _: (CLOUD, "fixture"))
    async with _client(team) as owner:
        sent = await _say(owner, team, "@helper 内部信息")
        assert (await owner.post(f"{team.channel}/recommendation", json={"text": "内部信息"})).status_code == 403
        assert (await owner.post(f"{team.channel}/recommendation/confirm",
                                 json={"confirmationToken": "test"})).status_code == 403
    [answer] = _agent_replies(team, team.owner, sent["id"])
    assert "未切换到外部模型" in answer["body"]
    assert not calls and not team.seen.prompts and not _tasks(team)


async def test_local_error_does_not_invoke_fallback_or_echo_provider_error(team, monkeypatch):
    private_channel(team, agents=[team.agent])

    def fail(_):
        raise RuntimeError("私密诊断")

    calls = capture_model(monkeypatch, LOOPBACK, fail)
    async with _client(team) as owner:
        sent = await _say(owner, team, "@helper 你好")
    [answer] = _agent_replies(team, team.owner, sent["id"])
    assert "未切换到外部模型" in answer["body"] and "私密诊断" not in answer["body"]
    assert len(calls) == 1 and calls[0][0] == LOOPBACK and not team.seen.prompts and not _tasks(team)
