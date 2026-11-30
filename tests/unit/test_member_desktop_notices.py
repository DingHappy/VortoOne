"""成员的 Desktop 收到自己收件箱的新条目（ADR-032）：连着的时候推 notification.upserted，只推他自己的。"""
import json
import time

import pytest

from src.gateway import app_protocol as F
from src.gateway.protocol import ProtocolError
from src.web import app_member_realtime
from src.workflow.members import member_inbox
from tests.unit.test_member_agents import ORIGIN, _join, home  # noqa: F401 - pytest fixture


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
