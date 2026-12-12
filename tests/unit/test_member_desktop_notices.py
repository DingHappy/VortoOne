"""成员的 Desktop 收到自己收件箱的新条目（ADR-032）：连着的时候推 notification.upserted，只推他自己的。"""
import json
import threading
import time

import pytest

from src.gateway import app_protocol as F
from src.gateway.protocol import ProtocolError
from src.web import app_member_realtime
from src.workflow.members import inbox_events, member_inbox
from tests.unit.test_member_agents import ORIGIN, _join, home  # noqa: F401 - pytest fixture
from tests.unit.test_team_channels import _create


def _record(home, member_id, key, text):
    member_inbox.record(home["root"], member_id, key=key, text=text, task="t1", agent=home["staff"]["id"])


def _until(socket, wanted, *, seconds=5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        frame = socket.receive_json()
        if frame.get("type") == "event" and frame.get("scope") == "user" and frame["event"]["type"] == wanted:
            return frame["event"]
    raise AssertionError(f"没等到 {wanted}")


def test_a_new_item_in_my_own_inbox_reaches_my_desktop(home, monkeypatch):
    monkeypatch.setattr(app_member_realtime, "INBOX_POLL_SECONDS", 0.05)
    ana = _join(home)
    org = home["base"].rsplit("/", 1)[1]
    _record(home, ana.member_id, "old", "🧩 连上之前就有的一条。")        # 连上之前的不弹
    with ana.websocket_connect(f"/api/ws?orgId={org}", headers=ORIGIN) as socket:
        assert socket.receive_json()["type"] == "ready"
        time.sleep(0.2)                                                   # 等第一轮把现状记下
        _record(home, ana.member_id, "new", "🧩 你交给 agent 的「整理纪要」交回了汇报。")
        event = _until(socket, "notification.upserted")
        assert event["notification"]["latest"]["text"] == "🧩 你交给 agent 的「整理纪要」交回了汇报。"
        assert event["alert"] is True and event["notification"]["readAt"] is None
        counts = _until(socket, "notification.counts")
        assert counts["unread"] == 2


def test_frames_are_validated():
    assert F.make_app_frame(F.EVENT, scope="user", event=F.user_event("notification.counts", unread=1, waiting=0))
    for bad in (lambda: F.make_app_frame(F.EVENT, event={}),                                   # 两样都没有
                lambda: F.make_app_frame(F.EVENT, channelId="c", scope="user", event={}),      # 两样都有
                lambda: F.make_app_frame(F.EVENT, scope="org", event={}),                      # 没登记的范围
                lambda: F.user_event("notification.exploded", id="x"),
                lambda: F.user_event("notification.upserted")):
        with pytest.raises(ProtocolError):
            bad()
    json.dumps(F.user_event("notification.upserted", notification={"id": "n"}, alert=True))


def test_inbox_record_and_read_all_push_immediately_without_polling(home, monkeypatch):
    """不缩短轮询间隔（保持 60s 兜底），新条目和已读变更仍通过按人事件通道即时到达。"""
    monkeypatch.setattr(app_member_realtime, "INBOX_POLL_SECONDS", 60.0)
    ana = _join(home)
    org = home["base"].rsplit("/", 1)[1]
    # WebSocket ready precedes the baseline read. A slow first read would silently
    # absorb our new notification as history and leave the socket waiting forever.
    baseline = threading.Event()
    read_page = app_member_realtime._inbox_page

    async def observe_page(root, actor):
        page = await read_page(root, actor)
        if actor.id == ana.member_id and page is not None:
            baseline.set()
        return page

    monkeypatch.setattr(app_member_realtime, "_inbox_page", observe_page)
    with ana.websocket_connect(f"/api/ws?orgId={org}", headers=ORIGIN) as socket:
        assert socket.receive_json()["type"] == "ready"
        assert baseline.wait(timeout=5), "收件箱还未读到初始快照"
        started = time.monotonic()
        _record(home, ana.member_id, "instant-1", "🧩 即时推送测试条目。")
        event = _until(socket, "notification.upserted", seconds=2.0)
        assert time.monotonic() - started < 2.0
        assert event["notification"]["latest"]["text"] == "🧩 即时推送测试条目。"
        counts = _until(socket, "notification.counts", seconds=2.0)
        assert counts["unread"] == 1

        # 另一端把收件箱全部标为已读：立即同步 unread=0
        read_started = time.monotonic()
        assert ana.post(f"{home['base']}/notifications/read-all", json={"filter": "all"}).status_code == 200
        cleared = _until(socket, "notification.counts", seconds=2.0)
        assert time.monotonic() - read_started < 2.0
        assert cleared["unread"] == 0
    assert inbox_events.active_subscriber_count(home["root"], ana.member_id) == 0


def test_inbox_push_is_isolated_per_member_and_cleans_up_subscribers(home, monkeypatch):
    """只唤醒目标成员本人，绝不串推到别的成员；断连后订阅表归零无泄漏。"""
    monkeypatch.setattr(app_member_realtime, "INBOX_POLL_SECONDS", 60.0)
    ana = _join(home, email="ana@example.com", name="Ana")
    bob = _join(home, email="bob@example.com", name="Bob")
    org = home["base"].rsplit("/", 1)[1]
    with (ana.websocket_connect(f"/api/ws?orgId={org}", headers=ORIGIN) as ana_ws,
          bob.websocket_connect(f"/api/ws?orgId={org}", headers=ORIGIN) as bob_ws):
        assert ana_ws.receive_json()["type"] == "ready"
        assert bob_ws.receive_json()["type"] == "ready"
        time.sleep(0.15)
        assert inbox_events.active_subscriber_count(home["root"]) >= 2

        _record(home, bob.member_id, "bob-only", "🧩 只给 Bob 的一条通知。")
        bob_event = _until(bob_ws, "notification.upserted", seconds=2.0)
        assert bob_event["notification"]["latest"]["text"] == "🧩 只给 Bob 的一条通知。"

        # Ana 的连接只收到自己发出的 ping -> pong，没有串进 Bob 的通知
        ana_ws.send_json({"type": "ping"})
        assert ana_ws.receive_json()["type"] == "pong"
    assert inbox_events.active_subscriber_count(home["root"]) == 0


def test_person_dm_and_channel_mention_push_immediately_without_polling(home, monkeypatch):
    """成员间私聊与团队频道 @提及 也走按人实时唤醒，无需等待兜底轮询。"""
    monkeypatch.setattr(app_member_realtime, "INBOX_POLL_SECONDS", 60.0)
    owner = home["owner"]
    ana = _join(home, email="ana-mention@example.com", name="Ana")
    org = home["base"].rsplit("/", 1)[1]

    # 打开所有者 -> Ana 的私聊通道，并创建一个 Ana 加入的公开频道
    dm_resp = owner.post(f"{home['base']}/dms", json={"userId": ana.member_id})
    assert dm_resp.status_code == 200
    dm_channel = dm_resp.json()["channelId"]

    ch_resp = owner.post(f"{home['base']}/channels", json={
        "name": "即时提醒频道",
        "visibility": "public",
        "userIds": [ana.member_id],
    })
    assert ch_resp.status_code == 201
    team_channel = ch_resp.json()["id"]

    with ana.websocket_connect(f"/api/ws?orgId={org}", headers=ORIGIN) as socket:
        assert socket.receive_json()["type"] == "ready"
        time.sleep(0.15)

        # 1. 私聊新消息立即推到收件箱
        assert owner.post(f"{home['base']}/channels/{dm_channel}/messages",
                          json={"body": "私聊即时测试"}).status_code in (200, 201)
        dm_event = _until(socket, "notification.upserted", seconds=2.0)
        assert dm_event["notification"]["source"]["channelId"] == dm_channel

        # 2. 频道 @提及 立即推到收件箱
        assert owner.post(f"{home['base']}/channels/{team_channel}/messages",
                          json={"body": f"麻烦 @{ana.member_id} 看一下这个"}).status_code in (200, 201)
        mention_event = _until(socket, "notification.upserted", seconds=2.0)
        assert mention_event["notification"]["source"]["channelId"] == team_channel
    assert inbox_events.active_subscriber_count(home["root"], ana.member_id) == 0


@pytest.mark.parametrize("recipient_is_owner", [False, True])
def test_active_channel_and_reconnect_keep_explicit_requests_in_sync(home, monkeypatch, recipient_is_owner):
    monkeypatch.setattr(app_member_realtime, "INBOX_POLL_SECONDS", 60.0)
    owner, alex = home["owner"], _join(home)
    sender, recipient = (alex, owner) if recipient_is_owner else (owner, alex)
    person_id = owner.get("/api/app/me").json()["user"]["id"] if recipient_is_owner else alex.member_id
    handle = "owner" if recipient_is_owner else alex.member_id
    channel = _create(home, "原频道", people=[alex.member_id])
    channel_id = channel.rsplit("/", 1)[1]
    org = home["base"].rsplit("/", 1)[1]
    inbox = f"{home['base']}/notifications"

    def ask(kind):
        posted = sender.post(f"{channel}/messages", json={
            "body": f"@{handle} 确认时间", "personRequests": [{"personId": person_id, "kind": kind}],
        })
        assert posted.status_code == 200, posted.text
        return posted.json()["id"]

    with recipient.websocket_connect(f"/api/ws?orgId={org}", headers=ORIGIN) as socket:
        assert socket.receive_json()["type"] == "ready"
        socket.send_json({"type": "subscribe", "channelId": channel_id})
        assert socket.receive_json()["type"] == "subscribed"
        time.sleep(0.15)
        message_id = ask("decision")
        arrival = _until(socket, "notification.upserted")
        assert arrival["notification"]["source"]["messageId"] == message_id
        assert arrival["notification"]["waiting"] is True
        assert arrival["alert"] is True
        assert _until(socket, "notification.counts")["waiting"] == 1
        assert recipient.post(f"{inbox}/read-all", json={"filter": "all"}).status_code == 200
        read = _until(socket, "notification.upserted")
        assert read["alert"] is False and read["notification"]["readAt"]
    assert inbox_events.active_subscriber_count(home["root"], person_id) == 0

    second = ask("help")
    with recipient.websocket_connect(f"/api/ws?orgId={org}", headers=ORIGIN) as socket:
        assert socket.receive_json()["type"] == "ready"
        shown = recipient.get(inbox, params={"filter": "waiting"}).json()
        assert {item["source"]["messageId"] for item in shown["items"]} == {message_id, second}


def test_lost_channel_access_removes_request_from_live_inbox(home, monkeypatch):
    monkeypatch.setattr(app_member_realtime, "INBOX_POLL_SECONDS", 60.0)
    owner, alex = home["owner"], _join(home)
    channel = _create(home, "待撤权限", people=[alex.member_id])
    org = home["base"].rsplit("/", 1)[1]
    with alex.websocket_connect(f"/api/ws?orgId={org}", headers=ORIGIN) as socket:
        assert socket.receive_json()["type"] == "ready"
        time.sleep(0.15)
        posted = owner.post(f"{channel}/messages", json={
            "body": f"@{alex.member_id} 确认时间", "personRequests": [{"personId": alex.member_id, "kind": "help"}],
        })
        assert posted.status_code == 200, posted.text
        item_id = _until(socket, "notification.upserted")["notification"]["id"]
        assert alex.post(f"{channel}/leave").status_code == 204
        assert _until(socket, "notification.removed")["id"] == item_id
        assert _until(socket, "notification.counts")["waiting"] == 0
