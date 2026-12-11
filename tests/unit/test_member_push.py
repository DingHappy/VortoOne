"""成员手机推送（ADR-033 第 2、5、7 条）：只推到他自己的手机，按他自己的设置；必须提醒的不受开关和安静时段影响。"""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from src.gateway import mobile_push
from src.gateway.member_devices import MemberDevices
from src.gateway.mobile_devices import MobileDevices
from src.scheduling import member_push
from src.scheduling.patrols import PatrolContext
from src.web import app_member_push, app_members
from src.workflow.members import member_inbox, phone_push_prefs
from tests.unit.test_member_agents import OWNER_P, _join, home  # noqa: F401 - pytest fixture
from tests.unit.test_mobile_push import _key_pair
from tests.unit.test_team_channels import _create


def _item(item_id, *, urgent=False, category="replies", text=None):
    return {"id": item_id, "urgent": urgent, "category": category, "text": text or item_id}


ON = {"replies": True, "mentions": True, "briefs": False}


def test_urgent_items_ignore_switches_and_quiet_hours():
    decided = member_push.plan([_item("a", urgent=True, category="waiting")], [], [],
                               categories={"replies": False, "mentions": False, "briefs": False}, quiet=True)
    assert decided["send"] == ["a"] and decided["held"] == []


def test_switched_off_categories_are_not_pushed():
    decided = member_push.plan([_item("a", category="briefs"), _item("b")], [], [], categories=ON, quiet=False)
    assert decided["send"] == ["b"]


def test_quiet_hours_hold_then_send_one_summary():
    held = member_push.plan([_item("a"), _item("b")], [], [], categories=ON, quiet=True)
    assert held["send"] == [] and held["held"] == ["a", "b"]
    after = member_push.plan([_item("a"), _item("b")], held["seen"], held["held"], categories=ON, quiet=False)
    assert after["send"] == ["安静时段里有 2 条新消息，打开 VortoOne 查看"] and after["held"] == []


def test_many_ordinary_items_collapse_into_one_push():
    decided = member_push.plan([_item(str(n)) for n in range(5)], [], [], categories=ON, quiet=False)
    assert decided["send"] == ["有 5 条新消息，打开 VortoOne 查看"]


def test_several_mentions_in_one_topic_become_one_push():
    """同一话题短时间内多次 @ 同一人只推一条（ADR-038 第 11 节第 3 条）；别的话题照常各一条。"""
    items = [{**_item(f"m{i}", category="mentions", text="有人在频道里 @了你"), "group": "topic:a"} for i in range(3)]
    items.append({**_item("m9", category="mentions", text="有人在频道里 @了你"), "group": "topic:b"})
    decided = member_push.plan(items, [], [], categories=ON, quiet=False)
    assert decided["send"] == ["有人在频道的同一个话题里 @了你 3 次", "有人在频道里 @了你"]


def test_items_already_seen_are_not_pushed_again():
    decided = member_push.plan([_item("a")], ["a"], [], categories=ON, quiet=False)
    assert decided["send"] == []


def test_quiet_window_crosses_midnight():
    quiet = {"start": "23:00", "end": "07:00"}
    assert phone_push_prefs.in_quiet(quiet, datetime(2026, 12, 1, 23, 30).astimezone())
    assert phone_push_prefs.in_quiet(quiet, datetime(2026, 12, 1, 6, 59).astimezone())
    assert not phone_push_prefs.in_quiet(quiet, datetime(2026, 12, 1, 12, 0).astimezone())


@pytest.fixture
def pushes(monkeypatch):
    monkeypatch.setattr(mobile_push, "configured", lambda: True)
    monkeypatch.setenv("VORTOONE_MEMBER_PHONES", "1")
    monkeypatch.setenv("VORTOONE_MOBILE_PUBLIC_ORIGIN", "https://phone.example.com")
    sent = []

    async def send(registration, text):
        sent.append((registration["token"], text))
        return "ok"
    monkeypatch.setattr(mobile_push, "send", send)
    app_member_push.register()
    yield sent
    member_push.set_member_push_candidates(None)


def _phone(store, token):
    device = store.issue("手机")["device"]["id"]
    _, public_key = _key_pair()
    store.register_push(device, mobile_push.normalize_registration(token, public_key, "production"))
    return device


def _task_result(root, member_id, key="t1:0:done", text="🧩 你交给 agent 的「整理周报」已完成。"):
    assert member_inbox.record(root, member_id, key=key, text=text, task="t1", agent="writer")


async def _tick(root, state, now=None):
    await member_push.patrol(PatrolContext(root=root, now=now or datetime(2026, 12, 1, 12, 0).astimezone(),
                                           notify=None, state=state))


async def test_a_members_news_reaches_only_their_own_phone(home, pushes):
    root = home["root"]
    ana, lee = _join(home), _join(home, "lee@example.com", "小李")
    _phone(MemberDevices(root, ana.member_id), "aa" * 32)
    _phone(MemberDevices(root, lee.member_id), "bb" * 32)
    _phone(MobileDevices(root), "cc" * 32)                        # 所有者的手机
    state = {}
    await _tick(root, state)                                      # 第一轮只记现状
    assert pushes == []
    _task_result(root, ana.member_id)
    await _tick(root, state)
    assert pushes == [("aa" * 32, "🧩 你交给 agent 的「整理周报」已完成。")]
    await _tick(root, state)
    assert len(pushes) == 1                                       # 同一条不推第二遍


async def test_a_failed_task_pushes_even_with_replies_off_and_in_quiet_hours(home, pushes):
    root = home["root"]
    ana = _join(home)
    _phone(MemberDevices(root, ana.member_id), "aa" * 32)
    phone_push_prefs.set_category(root, ana.member_id, "replies", False)
    phone_push_prefs.set_quiet(root, ana.member_id, {"start": "00:00", "end": "23:59"})
    state = {}
    await _tick(root, state)
    _task_result(root, ana.member_id, key="t2:0:done", text="🧩 完成了一件")
    _task_result(root, ana.member_id, key="t3:0:failed", text="🧩 你交给 agent 的一件事失败了。")
    await _tick(root, state)
    assert [text for _token, text in pushes] == ["🧩 你交给 agent 的一件事失败了。"]


async def test_read_items_and_removed_members_get_nothing(home, pushes):
    root = home["root"]
    ana = _join(home)
    _phone(MemberDevices(root, ana.member_id), "aa" * 32)
    state = {}
    await _tick(root, state)
    _task_result(root, ana.member_id)
    member_inbox.change(root, ana.member_id, lambda rows: [row.update(readAt="2026-12-01T00:00:00Z") for row in rows])
    await _tick(root, state)
    assert pushes == []                                           # 在 Desktop 上读过了
    app_members.remove_member(root, OWNER_P, ana.member_id)
    await _tick(root, state)
    assert pushes == [] and ana.member_id not in state["member_push"]


def test_mention_pushes_do_not_carry_the_message_text(home):
    from src.web import app_notice_inbox
    ana = _join(home)
    mention = {"id": "n1", "kind": "mention", "readAt": None, "doneAt": None,
               "latest": {"text": "密码是 hunter2", "title": "general"}}
    dm = {"id": "n2", "kind": "dm", "readAt": None, "doneAt": None, "latest": {"text": "私事", "title": "小李"}}
    texts = [item["text"] for item in app_notice_inbox.push_candidates(home["root"], ana.member_id,
                                                                        mentions=[mention, dm])]
    assert texts == ["有人在频道里 @了你", "小李 给你发了私信"]


def test_members_change_only_their_own_settings(home, pushes):
    ana, lee = _join(home), _join(home, "lee@example.com", "小李")
    path = f"{home['base']}/notification-prefs"
    shown = ana.get(path).json()
    assert shown["categories"] == [{"id": "replies", "on": True}, {"id": "mentions", "on": True},
                                   {"id": "briefs", "on": False}]
    assert shown["quiet"] is None
    assert ana.put(path, json={"category": "mentions", "on": False}).status_code == 200
    assert ana.put(path, json={"quiet": {"start": "22:00", "end": "07:30"}}).json()["quiet"] == {
        "start": "22:00", "end": "07:30"}
    assert lee.get(path).json()["categories"][1] == {"id": "mentions", "on": True}
    assert ana.put(path, json={"category": "waiting", "on": False}).status_code == 400   # 必须提醒的关不掉
    assert ana.put(path, json={"quiet": {"start": "25:00", "end": "07:00"}}).status_code == 400
    assert home["owner"].put(path, json={"category": "mentions", "on": False}).status_code == 422


def _ask(sender, channel, person_id, handle, kind, **fields):
    posted = sender.post(f"{channel}/messages", json={
        "body": f"@{handle} 私密正文", "personRequests": [{"personId": person_id, "kind": kind}], **fields,
    })
    assert posted.status_code == 200, posted.text
    return posted.json()


async def test_quiet_phone_groups_explicit_requests_without_consuming_them(home, pushes):
    root, owner, alex = home["root"], home["owner"], _join(home)
    channel = _create(home, "退款", people=[alex.member_id])
    _phone(MemberDevices(root, alex.member_id), "aa" * 32)
    state = {}
    await _tick(root, state)
    phone_push_prefs.set_quiet(root, alex.member_id, {"start": "00:00", "end": "23:59"})
    anchor = owner.post(f"{channel}/messages", json={"body": "一起评估退款"}).json()["id"]
    for kind in ("help", "decision"):
        _ask(owner, channel, alex.member_id, alex.member_id, kind, threadId=anchor)
    await _tick(root, state)
    assert pushes == []
    phone_push_prefs.set_quiet(root, alex.member_id, None)
    await _tick(root, state)
    assert pushes == [("aa" * 32, "安静时段里有 1 条新消息，打开 VortoOne 查看")]
    rows = alex.get(f"{home['base']}/notifications", params={"filter": "waiting"}).json()["items"]
    assert len(rows) == 2 and all(row["readAt"] is None for row in rows)


async def test_revoked_access_discards_quiet_push(home, pushes):
    root, owner, alex = home["root"], home["owner"], _join(home)
    channel = _create(home, "退款", people=[alex.member_id])
    _phone(MemberDevices(root, alex.member_id), "aa" * 32)
    state = {}
    await _tick(root, state)
    phone_push_prefs.set_quiet(root, alex.member_id, {"start": "00:00", "end": "23:59"})
    _ask(owner, channel, alex.member_id, alex.member_id, "decision")
    await _tick(root, state)
    assert pushes == [] and len(state["member_push"][alex.member_id]["held"]) == 1
    assert alex.post(f"{channel}/leave").status_code == 204
    phone_push_prefs.set_quiet(root, alex.member_id, None)
    await _tick(root, state)
    assert pushes == [] and state["member_push"][alex.member_id]["held"] == []
    assert alex.get(f"{home['base']}/notifications/count").json()["waiting"] == 0


async def test_owner_push_is_independent_and_phones_dont_backfill(home, pushes, monkeypatch):
    from src.scheduling import notices

    root, owner, alex = home["root"], home["owner"], _join(home)
    monkeypatch.setattr(notices, "in_quiet_hours", lambda now: False)
    owner_id = owner.get("/api/app/me").json()["user"]["id"]
    channel = _create(home, "给所有者", people=[alex.member_id])
    state = {}
    _ask(alex, channel, owner_id, "owner", "decision")
    await _tick(root, state)
    _phone(MobileDevices(root), "cc" * 32)
    _phone(MemberDevices(root, alex.member_id), "aa" * 32)
    await _tick(root, state)
    assert pushes == []
    _ask(alex, channel, owner_id, "owner", "help")
    await _tick(root, state)
    assert pushes == [("cc" * 32, "有一件事需要你处理，打开 VortoOne 查看")]
    rows = owner.get(f"{home['base']}/notifications", params={"filter": "waiting"}).json()["items"]
    assert len(rows) == 2 and all(row["readAt"] is None for row in rows)


async def test_failed_push_and_snooze_leave_request_available(home, pushes, monkeypatch):
    root, owner, alex = home["root"], home["owner"], _join(home)
    channel = _create(home, "稍后决定", people=[alex.member_id])
    _phone(MemberDevices(root, alex.member_id), "aa" * 32)
    inbox = f"{home['base']}/notifications"
    now = datetime.now().astimezone()
    state = {}

    async def fails(registration, text):
        pushes.append((registration["token"], text))
        return "failed"

    monkeypatch.setattr(mobile_push, "send", fails)
    await _tick(root, state, now)
    _ask(owner, channel, alex.member_id, alex.member_id, "decision")
    await _tick(root, state, now)
    row, = alex.get(inbox, params={"filter": "waiting"}).json()["items"]
    assert len(pushes) == 1 and row["readAt"] is None
    assert alex.post(f"{inbox}/{row['id']}/read", json={"read": True}).status_code == 200
    assert alex.post(f"{inbox}/{row['id']}/snooze", json={"until": (now + timedelta(hours=1)).isoformat()}).status_code == 200
    await _tick(root, state, now + timedelta(minutes=30))
    assert len(pushes) == 1
    await _tick(root, state, now + timedelta(hours=2))
    assert len(pushes) == 2
    await _tick(root, state, now + timedelta(hours=3))
    assert len(pushes) == 2


async def test_platform_phone_targets_work_without_local_apns(home, pushes, monkeypatch):
    from src.gateway import platform_client
    from src.workflow.members.accounts import MemberAccounts

    root, owner, alex = home["root"], home["owner"], _join(home)
    channel = _create(home, "平台通知", people=[alex.member_id])
    issuer = "https://account.example.com"
    MemberAccounts(root).bind_external_identity(alex.member_id, issuer, "alex-platform")
    _, public_key = _key_pair()
    delivered = []

    async def targets(home_id, *, subject):
        assert home_id
        return [{"deviceId": 10, "publicKey": public_key}] if subject == "alex-platform" else []

    async def deliver(home_id, *, subject, route_hint, envelopes):
        assert home_id and route_hint
        delivered.append((subject, envelopes))
        return {"delivered": 1}

    client = SimpleNamespace(base_url=issuer, fetch_push_targets=targets, deliver_encrypted_push=deliver)
    monkeypatch.setattr(platform_client, "platform_client_from_root", lambda root: client)
    monkeypatch.setattr(mobile_push, "configured", lambda: False)
    state = {}
    await _tick(root, state)
    assert delivered == []
    _ask(owner, channel, alex.member_id, alex.member_id, "help")
    await _tick(root, state)
    assert pushes == []
    (subject, [envelope]), = delivered
    assert subject == "alex-platform" and envelope["deviceId"] == 10
    assert envelope["ciphertext"] and "私密正文" not in str(envelope)
