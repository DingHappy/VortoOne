"""Durable person requests through the authenticated team and inbox APIs."""
from datetime import datetime, timedelta, timezone

from src.workflow.members import person_mentions
from src.workflow.members.channel_history import ChannelHistory
from tests.unit.test_inbox_mentions import _named
from tests.unit.test_member_agents import _join, home  # noqa: F401 - pytest fixture
from tests.unit.test_team_channels import _create


def test_pending_decision_survives_channel_read_and_search_window(home, monkeypatch):
    owner, alex = home["owner"], _join(home)
    _named(home, alex, "alex")
    channel = _create(home, "支付")
    assert alex.post(f"{channel}/join").status_code == 204
    now = [datetime.now(timezone.utc)]
    monkeypatch.setattr(ChannelHistory, "_next_stamp", staticmethod(
        lambda conn, channel: now[0].isoformat(timespec="microseconds").replace("+00:00", "Z")
    ))
    monkeypatch.setattr(person_mentions, "clock", lambda: now[0])
    posted = owner.post(f"{channel}/messages", json={
        "body": "@alex 明天能承诺上线吗？", "clientId": "ask-alex",
        "personRequests": [{"personId": alex.member_id, "kind": "decision"}],
    })
    assert posted.status_code == 200, posted.text
    message_id = posted.json()["id"]
    now[0] += timedelta(days=15)
    for i in range(201):
        assert owner.post(f"{channel}/messages", json={"body": f"@nobody {i}"}).status_code == 200
    from src.web.app_bridge import reset_bridges
    reset_bridges()
    assert alex.post(f"{channel}/read", json={}).status_code in (200, 204)
    inbox = f"{home['base']}/notifications"
    assert alex.post(f"{inbox}/read-all", json={}).status_code == 200
    result = alex.get(inbox, params={"filter": "waiting"}).json()
    item, = result["items"]
    assert item["request"]["kind"] == "decision"
    assert item["request"]["state"] == "pending"
    assert item["source"] == {"channelId": channel.rsplit("/", 1)[1], "messageId": message_id}
    assert result["counts"]["waiting"] == 1
    assert alex.get(f"{inbox}/count").json()["waiting"] == 1
    assert home["pool"].jobs == {}


def _post(client, channel, body, *, target=None, kind="help", client_id=None, work=None, **extra):
    payload = {"body": body, "clientId": client_id, **extra}
    if target:
        request = {"personId": target, "kind": kind}
        if work:
            request["workRef"] = work
        payload["personRequests"] = [request]
    return client.post(f"{channel}/messages", json=payload)


def _items(client, home, filters="mentions"):
    response = client.get(f"{home['base']}/notifications", params={"filter": filters})
    assert response.status_code == 200, response.text
    return response.json()["items"]


def _request(home, item):
    return f"{home['base']}/mention-requests/{item['request']['id']}"


def test_stable_identity_retry_rename_and_owner_routing(home):
    from src.workflow.members.profile_preferences import read_preferences, write_preferences

    owner, alex, lee = home["owner"], _join(home), _join(home, "lee@example.com", "Lee")
    _named(home, alex, "alex")
    channel = _create(home, "身份")
    for person in (alex, lee):
        assert person.post(f"{channel}/join").status_code == 204
    body = "@alex @alex 核对"
    first = _post(owner, channel, body, target=alex.member_id, client_id="help")
    assert first.status_code == 200, first.text
    _named(home, alex, "alex-new")
    # A restored directory can reassign a handle even though current profile writes reserve old names.
    prefs = read_preferences(home["root"])
    prefs["handleOwners"]["alex"] = lee.member_id
    prefs["people"][lee.member_id] = {"handle": "alex"}
    write_preferences(home["root"], prefs)
    assert _post(owner, channel, body, target=alex.member_id, client_id="help").json()["id"] == first.json()["id"]
    assert _post(owner, channel, body, target=lee.member_id, client_id="help").status_code == 409
    assert _post(owner, channel, body, client_id="help").status_code == 409
    assert len(_items(alex, home)) == 1
    assert _items(lee, home) == []
    for text in ("mail@alex.cn", "@alexandria", "@alex.Agent", "@alex.Backend"):
        assert _post(owner, channel, text).status_code == 200
    assert _items(lee, home) == []
    owner_id = owner.get("/api/app/me").json()["user"]["id"]
    posted = _post(alex, channel, "@owner. 请决定", target=owner_id, kind="decision")
    assert posted.status_code == 200, posted.text
    item, = _items(owner, home, "waiting")
    assert item["source"]["messageId"] == posted.json()["id"]


def test_concurrent_revisions_are_private_and_survive_read_and_bulk_done(home):
    from concurrent.futures import ThreadPoolExecutor

    owner, alex, lee = home["owner"], _join(home), _join(home, "lee@example.com", "Lee")
    _named(home, alex, "alex")
    _named(home, lee, "lee")
    channel = _create(home, "协助")
    for person in (alex, lee):
        assert person.post(f"{channel}/join").status_code == 204
    ref = _post(owner, channel, "共享前提").json()["id"]
    posted = _post(owner, channel, "@alex @lee 看一下", target=alex.member_id, replyTo=ref)
    assert posted.status_code == 200, posted.text
    item, = _items(alex, home, "waiting")
    info, = _items(lee, home)
    assert info["request"]["state"] == "info" and info["id"] == item["id"]
    assert _request(home, item) != _request(home, info)
    url = _request(home, item)
    assert lee.get(url).status_code == owner.get(url).status_code == 404
    assert alex.get(url).json()["references"][0]["id"] == ref
    assert alex.post(f"{home['base']}/notifications/done-all", json={"filter": "mentions"}).status_code == 200
    assert len(_items(alex, home, "waiting")) == 1

    def action(change):
        return alex.post(f"{url}/actions", json={"action": change, "expectedRevision": 1, "clientId": change})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(action, ("accept", "decline")))
    assert sorted(response.status_code for response in results) == [200, 409]
    winning = "accept" if results[0].status_code == 200 else "decline"
    assert action(winning).json() == results[0 if winning == "accept" else 1].json()
    assert lee.post(f"{url}/actions", json={"action": "accept", "expectedRevision": 1,
                                          "clientId": "unknown"}).status_code == 404

    second = _post(owner, channel, "@alex 请决定", target=alex.member_id, kind="decision").json()
    decision = next(row for row in _items(alex, home, "waiting") if row["source"]["messageId"] == second["id"])
    decision_url = _request(home, decision)
    unstated = _post(alex, channel, "没有引用").json()
    assert "humanReplyId" not in alex.get(decision_url).json()["request"]
    reply = _post(alex, channel, "收到，我来核对", replyTo=second["id"]).json()
    assert unstated["id"] != reply["id"]
    updated = alex.get(decision_url).json()["request"]
    assert updated["humanReplyId"] == reply["id"] and updated["state"] == "pending"
    assert alex.post(f"{decision_url}/actions", json={"action": "resolve", "expectedRevision": updated["revision"],
                                                    "clientId": "end"}).json()["state"] == "resolved"


def test_m1_visibility_rechecked_for_detail_list_count_and_status(home):
    from src.web import app_channels

    owner, alex = home["owner"], _join(home)
    _named(home, alex, "alex")
    channel = _create(home, "权限")
    assert alex.post(f"{channel}/join").status_code == 204

    def create():
        assert _post(owner, channel, "@alex 看这里", target=alex.member_id, kind="decision").status_code == 200
        return _items(alex, home, "waiting")[0]

    item = create()
    url = _request(home, item)
    assert alex.post(f"{channel}/leave").status_code == 204
    assert alex.get(url).status_code == 404
    assert _items(alex, home, "waiting") == []
    assert alex.post(f"{channel}/join").status_code == 204
    assert alex.get(url).status_code == 404
    item = create()
    url = _request(home, item)
    assert owner.delete(channel).status_code == 204
    assert alex.get(url).status_code == 404
    assert alex.get(f"{home['base']}/notifications/count").json()["waiting"] == 0
    assert alex.post(f"{home['base']}/notifications/{item['id']}/read", json={"read": True}).status_code == 404

    assert owner.post(f"{channel}/unarchive").status_code == 204
    with app_channels.channels(home["root"]).history.database(write=True) as conn:
        conn.execute("UPDATE messages SET removed=1 WHERE id=?", (item["source"]["messageId"],))
    assert alex.get(url).status_code == 404
    assert _items(alex, home, "waiting") == []
    item = create()
    assert owner.delete(f"{home['base']}/members/{alex.member_id}").status_code == 204
    assert alex.get(_request(home, item)).status_code in (401, 403, 404)
    with app_channels.channels(home["root"]).history.database() as conn:
        assert conn.execute("SELECT count(*) FROM person_mentions WHERE recipient=?", (alex.member_id,)).fetchone()[0] == 0


def test_cutover_keeps_legacy_and_rollout_pauses_only_new_requests(home):
    from src.utils.state_dir import state_dir
    from src.web import app_channels

    owner, alex = home["owner"], _join(home)
    _named(home, alex, "alex")
    channel = _create(home, "恢复")
    assert alex.post(f"{channel}/join").status_code == 204
    channel_id = channel.rsplit("/", 1)[1]
    legacy = app_channels.channels(home["root"]).history.append(
        channel_id, "owner", "@alex 旧提醒", "legacy", None, None, False)
    new = _post(owner, channel, "@alex 需要协助", target=alex.member_id, client_id="new")
    assert new.status_code == 200, new.text
    items = {item["source"]["messageId"]: item for item in _items(alex, home)}
    assert len(items) == 2
    assert "request" not in items[legacy["id"]]
    assert items[new.json()["id"]]["request"]["kind"] == "help"

    (state_dir(home["root"]) / "person-mentions.disabled").touch()
    assert owner.get("/api/app/auth-config").json()["personMentions"] is False
    assert _post(owner, channel, "@alex 需要协助", target=alex.member_id, client_id="new").status_code == 200
    assert _post(owner, channel, "@alex 新明确请求", target=alex.member_id).status_code == 409
    assert _post(owner, channel, "@alex 普通提醒").status_code == 200
    assert len(_items(alex, home, "waiting")) == 1
    assert len(_items(alex, home)) == 3


def _shared_work(home, poster, channel, assignee, *, thread=None):
    from src.workflow.board.store import Board

    author_id = poster.get("/api/app/me").json()["user"]["id"]
    channel_id = channel.rsplit("/", 1)[1]
    original = _post(poster, channel, "共享工作记录", threadId=thread)
    assert original.status_code == 200, original.text
    issue, _ = Board(home["root"]).create_from_message(
        {"type": "person", "id": author_id},
        {"title": "退款接口 v2", "assignee": {"type": "person", "id": assignee}},
        {"type": "message", "channelId": channel_id, "messageId": original.json()["id"]},
        client_id=original.json()["id"], fingerprint="board-test",
    )
    return issue


def test_explicit_work_is_exact_visible_and_rolled_back_with_invalid_request(home):
    owner, alex = home["owner"], _join(home)
    _named(home, alex, "alex")
    channel = _create(home, "共享工作")
    other = _create(home, "另一频道")
    assert alex.post(f"{channel}/join").status_code == 204
    thread = _post(owner, channel, "退款话题").json()["id"]
    shared = _shared_work(home, owner, channel, alex.member_id, thread=thread)
    unrelated = _shared_work(home, owner, other, alex.member_id)
    rejected = _post(owner, channel, "@alex 请审核", target=alex.member_id, work=unrelated["id"], client_id="same",
                     threadId=thread)
    assert rejected.status_code == 400
    assert _items(alex, home, "waiting") == []
    request = _post(owner, channel, "@alex 请审核", target=alex.member_id, work=shared["id"], client_id="same",
                    threadId=thread)
    assert request.status_code == 200, request.text
    item, = _items(alex, home, "waiting")
    detail = alex.get(_request(home, item)).json()
    assert detail["work"]["id"] == shared["id"]
    assert detail["work"]["source"]["threadId"] == thread
    assert _post(owner, channel, "@alex 请审核", target=alex.member_id, client_id="same", threadId=thread).status_code == 409


def test_mixed_exact_specialist_and_person_mentions_keep_distinct_routes(home):
    from src.web import app_channels, app_channel_agents

    owner, alex = home["owner"], _join(home)
    _named(home, alex, "alex")
    channel = _create(home, "分流")
    assert alex.post(f"{channel}/join").status_code == 204
    channel_id = channel.rsplit("/", 1)[1]
    staff = home["agent"]["handle"]
    from tests.unit.test_member_agents import OWNER_P
    service = app_channels.channels(home["root"])
    service.set_agent(OWNER_P, channel_id, staff, True)
    body = f"@alex @{staff} 核对"
    assert app_channel_agents.mentioned(home["root"], service, OWNER_P, channel_id, body) == [staff]
    assert app_channel_agents.mentioned(home["root"], service, OWNER_P, channel_id, f"@{staff}.Backend") == []
    assert _post(owner, channel, body, target=alex.member_id, client_id="mixed").status_code == 200
    assert len(_items(alex, home, "waiting")) == 1
    assert len(home["pool"].jobs) == 1
    assert _post(owner, channel, body, target=alex.member_id, client_id="mixed").status_code == 200
    assert len(home["pool"].jobs) == 1
    reply = service.post_as_agent(channel_id, staff, home["agent"]["id"], "@alex 请看结果", thread=None, client="agent")
    info = next(row for row in _items(alex, home) if row["source"]["messageId"] == reply["id"])
    assert info["actors"] == [{"type": "agent", "id": home["agent"]["id"]}]
    assert info["request"]["state"] == "info"


def test_legacy_human_handle_collision_does_not_call_specialist(home):
    from src.web import app_channels
    from src.workflow.members.profile_preferences import read_preferences, write_preferences
    from tests.unit.test_member_agents import OWNER_P

    owner, alex = home["owner"], _join(home)
    staff = home["agent"]["handle"]
    prefs = read_preferences(home["root"])
    prefs["handleOwners"] = {staff: alex.member_id}
    prefs["people"][alex.member_id] = {"handle": staff}
    write_preferences(home["root"], prefs)
    channel = _create(home, "重名")
    assert alex.post(f"{channel}/join").status_code == 204
    service = app_channels.channels(home["root"])
    service.set_agent(OWNER_P, channel.rsplit("/", 1)[1], staff, True)
    posted = _post(owner, channel, f"@{staff} 请本人看", target=alex.member_id, kind="decision")
    assert posted.status_code == 200, posted.text
    assert len(_items(alex, home, "waiting")) == 1 and home["pool"].jobs == {}
