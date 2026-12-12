"""Work-card progress replies use a distinct server identity and an explicit authorization."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest

from src.utils.state_dir import state_dir
from src.web import app_channels
from src.workflow.board.store import Board
from src.workflow.members import person_mention_proxy
from tests.unit.test_inbox_mentions import _named
from tests.unit.test_member_agents import _join, home  # noqa: F401 - pytest fixture
from tests.unit.test_person_mentions import _items, _post, _request, _shared_work
from tests.unit.test_team_channels import _create


def _scenario(home, *, recipient_is_owner=False):
    owner, alex = home["owner"], _join(home, name="Alex")
    _named(home, alex, "alex")
    sender, recipient = (alex, owner) if recipient_is_owner else (owner, alex)
    person_id = recipient.get("/api/app/me").json()["user"]["id"]
    channel = _create(home, "退款接口", people=[alex.member_id])
    thread = _post(owner, channel, "退款进度").json()["id"]
    work = _shared_work(home, owner, channel, person_id, thread=thread)
    work = Board(home["root"]).update(work["id"], work["createdBy"], {"status": "in_review"})
    return sender, recipient, person_id, channel, thread, work


def _endpoint(channel, work, action):
    return f"{channel}/work/{work['id']}/progress-{action}"


def _policy(client, channel, work, *, enabled=True, revision=0, days=7):
    return client.put(_endpoint(channel, work, "policy"), json={
        "enabled": enabled, "expectedRevision": revision, "days": days,
    })


def _query(sender, channel, work, person_id, key, **unexpected):
    return sender.post(_endpoint(channel, work, "query"), json={
        "personId": person_id, "clientId": key, **unexpected,
    })


def _timeline(client, channel, thread):
    response = client.get(f"{channel}/messages", params={"threadId": thread})
    assert response.status_code == 200, response.text
    return response.json()["messages"]


def _proxy_replies(client, channel, thread):
    return [message for message in _timeline(client, channel, thread)
            if (message.get("meta") or {}).get("personalProxy")]


@pytest.mark.parametrize("recipient_is_owner", [False, True])
def test_t7_opted_in_personal_proxy_replies_once_with_visible_source(home, monkeypatch, recipient_is_owner):
    sender, recipient, person_id, channel, thread, work = _scenario(home, recipient_is_owner=recipient_is_owner)
    monkeypatch.setattr("src.llm.client.LLMClient", lambda *args, **kwargs: pytest.fail("Progress reply called a model"))
    policy_path = _endpoint(channel, work, "policy")
    assert sender.get(policy_path).status_code in (403, 404)
    assert _policy(sender, channel, work).status_code in (403, 404)
    assert recipient.get(policy_path).json()["enabled"] is False
    policy = _policy(recipient, channel, work)
    assert policy.status_code == 200, policy.text
    assert policy.json()["enabled"] is True and policy.json()["expiresAt"]
    assert _policy(recipient, channel, work).status_code == 409

    queried = _query(sender, channel, work, person_id, "progress")
    assert queried.status_code == 200, queried.text
    message, reply = queried.json()["message"], queried.json()["reply"]
    assert message["threadId"] == reply["threadId"] == thread
    assert reply["meta"]["replyTo"] == message["id"]
    assert reply["author"] == {"type": "agent", "id": f"personal-proxy:{person_id}"}
    proxy = reply["meta"]["personalProxy"]
    assert proxy["onBehalfOfUserId"] == person_id and proxy["workRef"] == work["id"]
    assert proxy["recordedAt"] == work["updatedAt"]
    assert proxy["source"]["channelId"] == work["channelId"]
    assert proxy["source"]["messageId"] == work["source"]["messageId"]
    assert f"#{work['number']}" in reply["body"] and "评审中" in reply["body"]
    assert _query(sender, channel, work, person_id, "progress").json() == queried.json()
    assert [post["id"] for post in _proxy_replies(sender, channel, thread)] == [reply["id"]]

    item, = _items(recipient, home)
    request = item["request"]
    assert item["readAt"] is None and item["waiting"] is False
    assert request["state"] == "answered" and request["kind"] == "progress"
    assert request["proxyReplyId"] == reply["id"] and "humanReplyId" not in request
    assert _items(recipient, home, "waiting") == []
    reopened = recipient.post(f"{_request(home, item)}/actions", json={
        "action": "reopen", "expectedRevision": request["revision"], "clientId": "reopen",
    })
    assert reopened.status_code == 200 and reopened.json()["state"] == "pending"
    correction = _post(recipient, channel, "我来补充当前状态。", threadId=thread, replyTo=message["id"])
    assert correction.status_code == 200, correction.text
    assert recipient.get(_request(home, item)).json()["request"]["humanReplyId"] == correction.json()["id"]
    assert _query(sender, channel, work, person_id, "progress").json()["reply"]["id"] == reply["id"]
    assert len(_proxy_replies(sender, channel, thread)) == 1
    assert home["pool"].jobs == {}


def test_t8_only_the_work_card_can_request_exactly_one_person(home):
    sender, recipient, person_id, channel, thread, work = _scenario(home)
    initial = _query(sender, channel, work, person_id, "default-off")
    assert initial.status_code == 200, initial.text
    assert "reply" not in initial.json()
    assert _policy(recipient, channel, work).status_code == 200

    for text in ("@alex 请你本人回答", "@alex 明天能交付吗？"):
        posted = _post(sender, channel, text, threadId=thread)
        assert posted.status_code == 200, posted.text
    human = _post(sender, channel, "@alex 请你本人确认", kind="decision", target=person_id, threadId=thread)
    assert human.status_code == 200, human.text
    fake_progress = _post(sender, channel, "@alex 伪造请求", kind="progress", target=person_id,
                          threadId=thread, work=work["id"])
    assert fake_progress.status_code in (400, 422)
    fake_author = _post(sender, channel, "伪造代答", threadId=thread,
                        author={"type": "agent", "id": f"personal-proxy:{person_id}"})
    assert fake_author.status_code in (400, 422)
    assert _query(sender, channel, work, person_id, "freeform", body="明天能交付吗？").status_code == 422
    assert _query(sender, channel, work, [person_id, "another"], "multiple").status_code == 422
    assert _query(sender, channel, work, "another", "wrong-person").status_code in (400, 404)
    another_work = _shared_work(home, sender, channel, person_id, thread=thread)
    assert _query(sender, channel, another_work, person_id, "default-off").status_code == 409

    other = _create(home, "另一频道", people=[person_id])
    assert _query(sender, other, work, person_id, "wrong-channel").status_code in (400, 404)
    Board(home["root"]).set_audience(work["id"], {"mode": "people", "userIds": [person_id]})
    restricted = _query(sender, channel, work, person_id, "restricted")
    assert restricted.status_code in (400, 404) or "reply" not in restricted.json()
    assert _proxy_replies(sender, channel, thread) == []
    assert home["pool"].jobs == {}


def test_t8_stale_work_and_expired_or_disabled_policy_fall_back_to_person(home, monkeypatch):
    sender, recipient, person_id, channel, thread, work = _scenario(home)
    initial_time = datetime.now(timezone.utc)
    now = [initial_time]
    monkeypatch.setattr(person_mention_proxy, "clock", lambda: now[0])
    first = _policy(recipient, channel, work, days=30)
    assert first.status_code == 200, first.text
    now[0] += timedelta(days=8)
    stale = _query(sender, channel, work, person_id, "old-work")
    assert stale.status_code == 200 and "reply" not in stale.json()
    monkeypatch.setattr("src.workflow.board.store._now", lambda: now[0].isoformat())
    now[0] += timedelta(days=23)
    Board(home["root"]).update(work["id"], work["createdBy"], {"status": "in_progress"})
    expired = _query(sender, channel, work, person_id, "expired")
    assert expired.status_code == 200 and "reply" not in expired.json()
    renewed = _policy(recipient, channel, work, revision=first.json()["revision"])
    assert renewed.status_code == 200
    pause_flag = state_dir(home["root"]) / "person-mention-proxy.disabled"
    pause_flag.touch()
    disabled = _query(sender, channel, work, person_id, "paused")
    assert disabled.status_code == 200 and "reply" not in disabled.json()
    paused = recipient.get(_endpoint(channel, work, "policy")).json()
    assert paused["enabled"] is False and paused["granted"] is True
    assert paused["revision"] == renewed.json()["revision"] and paused["expiresAt"] == renewed.json()["expiresAt"]
    revoked = _policy(recipient, channel, work, enabled=False, revision=paused["revision"])
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["enabled"] is False and revoked.json()["granted"] is False
    pause_flag.unlink()
    assert recipient.get(_endpoint(channel, work, "policy")).json() == revoked.json()
    assert "reply" not in _query(sender, channel, work, person_id, "after-revoke").json()
    assert _proxy_replies(sender, channel, thread) == []


def test_t9_concurrent_retries_share_one_public_request_and_reply(home, monkeypatch):
    sender, recipient, person_id, channel, thread, work = _scenario(home)
    assert _policy(recipient, channel, work).status_code == 200
    reached_publish = Barrier(2, timeout=5)
    publish = person_mention_proxy.ProgressProxy.publish

    def synchronized(proxy, actor, channel_id, request_id):
        reached_publish.wait()
        return publish(proxy, actor, channel_id, request_id)

    monkeypatch.setattr(person_mention_proxy.ProgressProxy, "publish", synchronized)
    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(_query, sender, channel, work, person_id, "concurrent") for _ in range(2)]
        first, second = [request.result(timeout=10) for request in requests]
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    request_id = first.json()["message"]["id"]
    reply_id = first.json()["reply"]["id"]
    timeline = _timeline(sender, channel, thread)
    assert [message["id"] for message in timeline if (message.get("meta") or {}).get("progressQuery")] == [request_id]
    assert [message["id"] for message in timeline if (message.get("meta") or {}).get("personalProxy")] == [reply_id]


@pytest.mark.parametrize("change", [
    "revoke", "withdraw", "work", "source", "human-reply", "resolve", "snooze", "leave", "expired-attempt",
])
def test_t9_checks_authority_again_after_commit(home, monkeypatch, change):
    sender, recipient, person_id, channel, thread, work = _scenario(home)
    authorized = _policy(recipient, channel, work)
    assert authorized.status_code == 200, authorized.text
    publish = person_mention_proxy.ProgressProxy.publish
    reached = []

    def race(proxy, actor, channel_id, request_id):
        if not reached:
            item, = _items(recipient, home, "waiting")
            request = item["request"]
            assert request["id"] == request_id and request["kind"] == "progress"
            source = request["source"]["messageId"]
            reached.append(source)
            if change == "revoke":
                response = _policy(recipient, channel, work, enabled=False, revision=authorized.json()["revision"])
                assert response.status_code == 200, response.text
            elif change == "withdraw":
                service = app_channels.channels(home["root"])
                with service.registry._locked_state(), service.history.database(write=True) as conn:
                    conn.execute("UPDATE messages SET removed=1 WHERE id=?", (source,))
            elif change == "work":
                Board(home["root"]).update(work["id"], work["createdBy"], {"status": "in_progress"})
            elif change == "source":
                service = app_channels.channels(home["root"])
                with service.registry._locked_state(), service.history.database(write=True) as conn:
                    conn.execute("UPDATE messages SET body=? WHERE id=?", ("来源已经变更", work["source"]["messageId"]))
            elif change == "human-reply":
                assert _post(recipient, channel, "我本人回应。", threadId=thread, replyTo=source).status_code == 200
            elif change == "resolve":
                assert recipient.post(f"{_request(home, item)}/actions", json={
                    "action": "resolve", "expectedRevision": request["revision"], "clientId": "handled",
                }).status_code == 200
            elif change == "snooze":
                future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
                assert recipient.post(f"{home['base']}/notifications/{item['id']}/snooze", json={
                    "until": future,
                }).status_code == 200
            elif change == "leave":
                assert recipient.post(f"{channel}/leave").status_code == 204
            else:
                expired_at = datetime.now(timezone.utc) + timedelta(minutes=6)
                monkeypatch.setattr(person_mention_proxy, "clock", lambda: expired_at)
        return publish(proxy, actor, channel_id, request_id)

    monkeypatch.setattr(person_mention_proxy.ProgressProxy, "publish", race)
    result = _query(sender, channel, work, person_id, "race")
    assert reached
    assert result.status_code == 200 and "reply" not in result.json(), result.text
    retried = _query(sender, channel, work, person_id, "race")
    assert retried.status_code in (200, 404, 409) and "reply" not in retried.json()
    assert _proxy_replies(sender, channel, thread) == []
    assert home["pool"].jobs == {}
