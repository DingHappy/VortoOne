"""Private mention drafting through the recipient's authenticated inbox."""
import asyncio

from src.llm.usage_ledger import current_source
from src.memory import assistant_profile
from src.utils.state_dir import state_dir
from src.workflow.board.store import Board, BoardError
from src.workflow.members.registry import MemberRegistry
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
    _agreement(owner, channel, other_thread, "无关话题的结论", scope="channel")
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
