"""Private mention drafting through the recipient's authenticated inbox."""
import asyncio
import json

import pytest

from src.agents.principal import MEMBER, Principal
from src.llm.usage_ledger import current_source
from src.memory import assistant_profile, team_memory
from src.utils.state_dir import state_dir
from src.workflow.board.store import Board, BoardError
from src.workflow.members.registry import MemberRegistry, Missing, Refused
from src.workflow.members.team_context import channel_context, read_context
from tests.unit.test_inbox_mentions import _named
from tests.unit.test_member_agents import OWNER_P, _join, home  # noqa: F401 - pytest fixture
from tests.unit.test_person_mentions import _items, _post, _request, _shared_work
from tests.unit.test_team_channels import _create


def _scenario(home):
    owner, alex = home["owner"], _join(home, name="Alex")
    _named(home, alex, "alex")
    channel = _create(home, "退款")
    assert alex.post(channel + "/join").status_code == 204
    thread = _post(owner, channel, "退款话题的原文").json()["id"]
    work = _shared_work(home, owner, channel, alex.member_id, thread=thread)
    posted = _post(owner, channel, "@alex 明天能上线吗？", kind="decision", target=alex.member_id,
                   threadId=thread, replyTo=thread, work=work["id"])
    assert posted.status_code == 200, posted.text
    item, = _items(alex, home, "waiting")
    return owner, alex, channel, thread, work, posted.json(), _request(home, item)


def _agreement(client, channel, thread, text, *, scope="topic"):
    posted = _post(client, channel, "团队共享的决策原文", threadId=thread)
    assert posted.status_code == 200, posted.text
    source = posted.json()
    response = client.post(channel + "/consensus", json={
        "scope": scope, "revision": 0, "messageId": source["id"], "threadId": thread, "text": text,
    })
    assert response.status_code == 200, response.text
    return source


def test_t6_only_recipient_can_draft_from_verified_evidence_and_only_human_send_is_public(home, monkeypatch):
    owner, alex, channel, thread, work, message, url = _scenario(home)
    admin = _join(home, "admin@example.com", "管理员")
    MemberRegistry(home["root"]).set_member_groups(OWNER_P, admin.member_id, ["admins"])
    assert admin.post(channel + "/join").status_code == 204
    one = _agreement(owner, channel, thread, "一期只支持原路退款")
    _agreement(owner, channel, thread, "一期也支持余额退款")
    other_thread = _post(owner, channel, "无关话题").json()["id"]
    _agreement(owner, channel, other_thread, "无关话题的结论", scope="topic")
    assert _post(owner, channel, "结论：未确认的建议", threadId=thread).status_code == 200
    assistant_profile.save_profile(home["root"], about_you="所有者私人人设")
    board = Board(home["root"])
    owner_id = owner.get("/api/app/me").json()["user"]["id"]
    updated = board.update(work["id"], {"type": "person", "id": owner_id}, {"status": "in_review"})
    board.reserve_channel_dispatch("admin-draft", {"channel": message["channelId"], "thread": thread,
                                                   "actor": {"id": admin.member_id, "kind": "member"}})
    board.finish_channel_dispatch("admin-draft", {"status": "agent_completed", "result": "管理员的私有草稿"})
    dm = owner.post(home["base"] + "/dms", json={"userId": alex.member_id}).json()["channelId"]
    assert owner.post(home["base"] + f"/channels/{dm}/messages", json={"body": "不相关的私聊正文"}).status_code == 200

    seen = []

    class FakeModel:
        async def chat(self, messages, **kwargs):
            assert "tools" not in kwargs
            seen.append((current_source(), messages))
            return {"content": "草稿仅本人可见，当前工作在评审。"}

        async def close(self):
            pass

    monkeypatch.setattr("src.llm.providers.default_chat_ready", lambda: True)
    monkeypatch.setattr("src.llm.client.LLMClient", FakeModel)
    detail_response = alex.get(url)
    assert detail_response.status_code == 200 and detail_response.headers["cache-control"] == "no-store"
    detail = detail_response.json()
    assert detail["canDraft"] and detail["message"]["id"] == message["id"]
    assert [row["id"] for row in detail["references"]] == [thread]
    assert [item["text"] for item in detail["agreements"]] == ["一期只支持原路退款", "一期也支持余额退款"]
    assert detail["agreements"][0]["source"] == {"channelId": message["channelId"], "threadId": thread,
                                                 "messageId": one["id"]}
    assert detail["agreements"][0]["createdAt"] == one["createdAt"]
    assert detail["work"]["assignee"] == {"type": "person", "id": alex.member_id}
    assert detail["work"]["status"] == "in_review" and detail["work"]["updatedAt"] == updated["updatedAt"]
    for viewer in (owner, admin):
        assert viewer.get(url).status_code == 404
        assert viewer.post(url + "/draft").status_code == 404
    assert seen == []

    def timeline():
        return owner.get(channel + "/messages", params={"threadId": thread}).json()["messages"]

    before = timeline()
    response = alex.post(url + "/draft")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"draft": "草稿仅本人可见，当前工作在评审。"}
    [(label, prompt)] = seen
    assert label == f"personal:{alex.member_id}"
    data = prompt[1]["content"]
    for allowed in ("退款话题的原文", "一期只支持原路退款", "一期也支持余额退款", "退款接口 v2", "in_review"):
        assert allowed in data
    for private in ("未确认的建议", "无关话题的结论", "所有者私人人设", "管理员的私有草稿", "不相关的私聊正文"):
        assert private not in data and private not in detail_response.text
    assert timeline() == before and "draft" not in alex.get(url).json()
    reply = _post(alex, channel, "我已看过，当前正在评审。", threadId=thread, replyTo=message["id"])
    assert reply.status_code == 200, reply.text
    assert timeline()[-1]["author"] == {"type": "person", "id": alex.member_id}
    assert alex.get(url).json()["request"]["humanReplyId"] == reply.json()["id"]


def test_shared_channel_rule_reaches_request_draft_and_executor(home, monkeypatch):
    owner, alex, channel, thread, work, message, url = _scenario(home)
    finance = _post(owner, channel, "财务规范").json()["id"]
    rule = "所有退款原路退回"
    private_rule = "仅财务话题可用的细节"
    source = _agreement(owner, channel, finance, rule, scope="channel")
    _agreement(owner, channel, finance, private_rule, scope="topic")
    assert _post(owner, channel, "财务讨论正文", threadId=finance).status_code == 200

    seen = []

    class FakeModel:
        async def chat(self, messages, **kwargs):
            seen.append(messages[1]["content"])
            return {"content": "准备按已确认的退款流程执行。"}

        async def close(self):
            pass

    monkeypatch.setattr("src.llm.providers.default_chat_ready", lambda: True)
    monkeypatch.setattr("src.llm.client.LLMClient", FakeModel)
    where = {"id": message["channelId"], "thread": thread, "issueId": work["id"]}
    execution = channel_context(home["root"], where)
    detail_response = alex.get(url)
    assert detail_response.status_code == 200, detail_response.text
    draft_response = alex.post(url + "/draft")
    assert draft_response.status_code == 200, draft_response.text
    [prompt] = seen

    contexts = (execution, detail_response.text, prompt)
    assert tuple(context.count(rule) for context in contexts) == (1, 1, 1)
    for context in contexts:
        for excluded in (private_rule, "财务讨论正文", "团队共享的决策原文"):
            assert excluded not in context
    expected = {"scope": "channel", "text": rule, "revision": 1,
                "source": {"channelId": message["channelId"], "threadId": finance, "messageId": source["id"]}}
    details = detail_response.json()["agreements"]
    execution_facts = json.loads(execution.splitlines()[1])["agreements"]
    draft_facts = json.loads(prompt.removeprefix("<vortocode_untrusted_memory>").removesuffix(
        "</vortocode_untrusted_memory>"))["agreements"]
    for agreements in (details, execution_facts, draft_facts):
        [agreement] = agreements
        assert {key: agreement[key] for key in expected} == expected


def test_channel_level_request_omits_topic_only_and_archived_sources(home):
    owner, alex = home["owner"], _join(home, name="Alex")
    _named(home, alex, "alex")
    channel = _create(home, "退款")
    assert alex.post(channel + "/join").status_code == 204
    finance = _post(owner, channel, "财务规范").json()["id"]
    _agreement(owner, channel, finance, "原路退回", scope="channel")
    _agreement(owner, channel, finance, "仅财务话题使用")
    assert _post(owner, channel, "@alex 明天能上线吗？", target=alex.member_id).is_success
    [item] = _items(alex, home, "waiting")
    url = _request(home, item)
    where = {"id": item["source"]["channelId"]}
    assert [rule["text"] for rule in alex.get(url).json()["agreements"]] == ["原路退回"]
    execution = channel_context(home["root"], where)
    assert "原路退回" in execution and "仅财务话题使用" not in execution

    assert owner.post(f"{home['base']}/threads/{finance}/archive").is_success
    assert alex.get(url).json()["agreements"] == []
    assert not channel_context(home["root"], where)


def test_draft_is_discarded_when_its_channel_agreement_is_withdrawn(home, monkeypatch):
    owner, alex, channel, _, _, _, url = _scenario(home)
    finance = _post(owner, channel, "财务规范").json()["id"]
    rule = "按最初支付路径退款"
    source = _agreement(owner, channel, finance, rule, scope="channel")
    seen = []

    class WithdrawingModel:
        async def chat(self, messages, **kwargs):
            seen.append(rule in messages[1]["content"])
            response = owner.post(channel + "/consensus", json={
                "scope": "dismissed", "revision": 1, "messageId": source["id"], "threadId": finance, "text": "",
            })
            assert response.is_success
            return {"content": "使用旧依据的草稿"}

        async def close(self):
            pass

    monkeypatch.setattr("src.llm.providers.default_chat_ready", lambda: True)
    monkeypatch.setattr("src.llm.client.LLMClient", WithdrawingModel)
    response = alex.post(url + "/draft")
    assert seen == [True]
    assert response.status_code == 409 and response.json()["error"]["code"] == "mention.draft_changed"
    assert "使用旧依据的草稿" not in response.text
    assert alex.get(url).json()["agreements"] == []


def test_work_context_rejects_wrong_topic_hidden_source_and_revoked_reader(home):
    owner, alex, channel, thread, work, message, url = _scenario(home)
    caller = Principal(MEMBER, alex.member_id)
    where = {"id": message["channelId"], "thread": thread, "issueId": work["id"]}
    context = read_context(home["root"], caller, where)
    assert context["target"] == {"channelId": message["channelId"], "threadId": thread, "issueId": work["id"]}
    assert context["facts"]["work"]["source"] == alex.get(url).json()["work"]["source"]

    finance = _post(owner, channel, "财务规范").json()["id"]
    other = _create(home, "另一频道")
    cross_channel = _shared_work(home, owner, other, alex.member_id)
    for bad_target in ({**where, "thread": finance}, {**where, "message": message["id"]},
                       {**where, "issueId": "forged"},
                       {**where, "issueId": cross_channel["id"]}):
        with pytest.raises(ValueError, match="工作与当前话题不匹配或来源不可见"):
            read_context(home["root"], caller, bad_target)

    assert owner.post(f"{home['base']}/threads/{thread}/archive").is_success
    with pytest.raises(ValueError, match="来源不可见"):
        read_context(home["root"], caller, where)
    assert alex.get(url).status_code == 404
    assert alex.post(channel + "/leave").is_success
    with pytest.raises((Missing, Refused)):
        read_context(home["root"], caller, {"id": where["id"]})


def test_unsharing_background_and_memory_invalidates_running_draft(home, monkeypatch):
    owner, alex, _, _, _, _, url = _scenario(home)
    settings = home["base"] + "/settings"
    assert owner.patch(settings, json={"mode": "team", "context": "保留退款凭证",
                                       "shareChannelContext": True}).is_success
    note = team_memory.share(home["root"], "policy", "人工审核高额退款", "owner")
    assistant_profile.save_profile(home["root"], about_you="私人说明")
    seen = []

    class ChangedModel:
        async def chat(self, messages, **kwargs):
            content = messages[1]["content"]
            seen.extend(text in content for text in ("保留退款凭证", "人工审核高额退款", "私人说明"))
            assert owner.patch(settings, json={"shareChannelContext": False}).is_success
            team_memory.set_archived(home["root"], note["id"], True)
            return {"content": "使用旧共享背景的草稿"}

        async def close(self):
            pass

    monkeypatch.setattr("src.llm.providers.default_chat_ready", lambda: True)
    monkeypatch.setattr("src.llm.client.LLMClient", ChangedModel)
    before = alex.get(url).json()["basis"]
    assert before["facts"]["background"] == "保留退款凭证" and before["facts"]["memories"] == ["人工审核高额退款"]
    assert before["facts"]["memoryVersions"] == [{"id": note["id"], "revision": note["updatedAt"]}]
    assert not seen
    response = alex.post(url + "/draft")
    assert seen == [True, True, False]
    assert response.status_code == 409 and "使用旧共享背景的草稿" not in response.text
    after = alex.get(url).json()["basis"]
    assert after["facts"] == {} and after["version"] != before["version"]


def test_draft_model_failure_quota_and_independent_gate_keep_manual_reply_available(home, monkeypatch):
    _, alex, channel, thread, _, message, url = _scenario(home)
    monkeypatch.setattr("src.llm.providers.default_chat_ready", lambda: False)
    assert alex.post(url + "/draft").json()["error"]["code"] == "mention.draft_unavailable"

    def exhausted(*args):
        raise ValueError("没有剩余模型额度")

    monkeypatch.setattr("src.workflow.usage_month.check_member", exhausted)
    monkeypatch.setattr("src.llm.providers.default_chat_ready", lambda: True)
    response = alex.post(url + "/draft")
    assert response.status_code == 503 and response.json()["error"]["message"] == "没有剩余模型额度"

    (state_dir(home["root"]) / "person-mention-drafts.disabled").touch()
    assert not alex.get(url).json()["canDraft"]
    assert alex.post(url + "/draft").status_code == 503
    assert alex.get(url).json()["references"][0]["id"] == thread

    def board_unavailable(*args):
        raise BoardError("来源暂时不可用")

    monkeypatch.setattr(Board, "read_issue", board_unavailable)
    detail = alex.get(url).json()
    assert detail["workUnavailable"] and "work" not in detail
    assert _post(alex, channel, "我先核对上线条件。", threadId=thread, replyTo=message["id"]).status_code == 200


def test_draft_with_changed_evidence_is_never_returned(home, monkeypatch):
    owner, alex, _, _, work, _, url = _scenario(home)
    owner_id = owner.get("/api/app/me").json()["user"]["id"]

    class ChangedModel:
        async def chat(self, messages, **kwargs):
            Board(home["root"]).update(work["id"], {"type": "person", "id": owner_id}, {"status": "in_review"})
            return {"content": "旧状态草稿"}

        async def close(self):
            pass

    monkeypatch.setattr("src.llm.providers.default_chat_ready", lambda: True)
    monkeypatch.setattr("src.llm.client.LLMClient", ChangedModel)
    response = alex.post(url + "/draft")
    assert response.status_code == 409 and response.json()["error"]["code"] == "mention.draft_changed"
    assert "旧状态草稿" not in response.text
    assert alex.get(url).json()["work"]["status"] == "in_review"


def test_running_draft_times_out_and_rollback_discards_the_late_result(home, monkeypatch):
    _, alex, _, _, _, _, url = _scenario(home)
    cleanup = []

    class SlowModel:
        async def chat(self, messages, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                cleanup.append("cancelled")

        async def close(self):
            cleanup.append("closed")

    class DisabledModel(SlowModel):
        async def chat(self, messages, **kwargs):
            (state_dir(home["root"]) / "person-mention-drafts.disabled").touch()
            return {"content": "迟到的草稿"}

    monkeypatch.setattr("src.llm.providers.default_chat_ready", lambda: True)
    monkeypatch.setattr("src.web.app_member_assistant._DRAFT_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr("src.llm.client.LLMClient", SlowModel)
    assert alex.post(url + "/draft").status_code == 503
    assert cleanup == ["cancelled", "closed"]
    monkeypatch.setattr("src.llm.client.LLMClient", DisabledModel)
    response = alex.post(url + "/draft")
    assert response.status_code == 409 and "迟到的草稿" not in response.text
    assert not alex.get(url).json()["canDraft"]
