"""成员的手机在手机入口上（ADR-033 第 2、3 条）：扫码配对、只读写他自己的收件箱和登记，一台手机只收一个人的通知。"""
import json
import secrets
import uuid

import pytest
from fastapi.testclient import TestClient

from src.gateway import mobile_push
from src.gateway.member_devices import MemberDevices
from src.gateway.mobile_devices import MobileDevices
from src.web import app_members
from src.workflow.members import member_inbox
from tests.unit.test_member_agents import OWNER_P, _join, home  # noqa: F401 - pytest fixture
from tests.unit.test_mobile_push import _key_pair
from tests.unit.test_team_channels import _create


@pytest.fixture
def phones_on(monkeypatch):
    monkeypatch.setenv("VORTOONE_MEMBER_PHONES", "1")
    monkeypatch.setenv("VORTOONE_MOBILE_PUBLIC_ORIGIN", "https://phone.example.com")


@pytest.fixture
def phone(home):
    return TestClient(home["app"], base_url="https://gateway.test")


def _pair(home, desktop, phone, name="小王的 iPhone"):
    """成员在 Desktop 上打开配对，手机扫码开始，Desktop 核对后批准。返回手机之后要带的头。"""
    qr = json.loads(desktop.post(f"{home['base']}/me/phones/pairing", json={"open": True}).json()["pairing"]["open"]["qr"])
    token, request_id = "vcm_" + secrets.token_urlsafe(32), uuid.uuid4().hex
    started = phone.post("/api/mobile/member/pairing/start", json={
        "member": qr["member"], "window": qr["window"], "request_id": request_id, "name": name, "device_token": token})
    assert started.status_code == 200, started.text
    assert desktop.post(f"{home['base']}/me/phones/pairings/{request_id}",
                        json={"code": started.json()["code"], "approve": True}).status_code == 200
    polled = phone.post("/api/mobile/member/pairing/status",
                        json={"member": qr["member"], "request_id": request_id, "device_token": token})
    assert polled.json()["status"] == "approved"
    return {"Authorization": f"Bearer {token}", "X-VortoOne-Member": qr["member"]}


def test_a_paired_phone_reads_only_its_members_inbox(home, phones_on, phone):
    ana, lee = _join(home), _join(home, "lee@example.com", "小李")
    member_inbox.record(home["root"], ana.member_id, key="t1:0:done", text="🧩 小王的事完成了。", task="t1", agent="w")
    member_inbox.record(home["root"], lee.member_id, key="t2:0:done", text="🧩 小李的事完成了。", task="t2", agent="w")
    headers = _pair(home, ana, phone)
    shown = phone.get("/api/mobile/member/inbox", headers=headers)
    assert shown.status_code == 200
    assert [item["latest"]["text"] for item in shown.json()["items"]] == ["🧩 小王的事完成了。"]
    # 换成小李的 id，凭据在小李那本里无效
    assert phone.get("/api/mobile/member/inbox", headers={**headers, "X-VortoOne-Member": lee.member_id}
                     ).status_code == 401
    item = shown.json()["items"][0]["id"]
    assert phone.post("/api/mobile/member/inbox/read", headers=headers, json={"ids": [item]}).status_code == 200
    assert phone.get("/api/mobile/member/inbox", headers=headers).json()["items"][0]["readAt"] is not None


def test_paired_phone_read_keeps_the_explicit_request_pending(home, phones_on, phone):
    ana = _join(home)
    channel = _create(home, "手机查看", people=[ana.member_id])
    headers = _pair(home, ana, phone)
    posted = home["owner"].post(f"{channel}/messages", json={
        "body": f"@{ana.member_id} 今天能确认吗？",
        "personRequests": [{"personId": ana.member_id, "kind": "decision"}],
    })
    assert posted.status_code == 200, posted.text
    inbox = "/api/mobile/member/inbox"
    item, = phone.get(inbox, headers=headers).json()["items"]
    assert item["source"]["messageId"] == posted.json()["id"] and item["readAt"] is None
    assert phone.post(f"{inbox}/read", headers=headers, json={"ids": [item["id"]]}).status_code == 200
    result = phone.get(inbox, headers=headers).json()
    assert result["items"][0]["readAt"] and result["items"][0]["request"]["state"] == "pending"
    assert result["counts"]["waiting"] == 1
    assert ana.post(f"{channel}/leave").status_code == 204
    assert phone.get(inbox, headers=headers).json()["items"] == []


def test_requests_without_a_valid_member_phone_are_refused(home, phones_on, phone):
    ana = _join(home)
    assert phone.get("/api/mobile/member/inbox").status_code == 401
    assert phone.get("/api/mobile/member/inbox", headers={"Authorization": f"Bearer {home['owner'].headers['Authorization'][7:]}",
                                                          "X-VortoOne-Member": ana.member_id}).status_code == 401
    owner_token = MobileDevices(home["root"]).issue("所有者的手机")["token"]
    assert phone.get("/api/mobile/member/inbox", headers={"Authorization": f"Bearer {owner_token}",
                                                          "X-VortoOne-Member": ana.member_id}).status_code == 401


def test_pairing_needs_the_open_window_from_the_code(home, phones_on, phone):
    ana = _join(home)
    ana.post(f"{home['base']}/me/phones/pairing", json={"open": True})
    refused = phone.post("/api/mobile/member/pairing/start", json={
        "member": ana.member_id, "window": "0" * 32, "request_id": uuid.uuid4().hex, "name": "x",
        "device_token": "vcm_" + secrets.token_urlsafe(32)})
    assert refused.status_code == 401


def test_removed_members_phone_stops_working_at_once(home, phones_on, phone):
    ana = _join(home)
    headers = _pair(home, ana, phone)
    app_members.remove_member(home["root"], OWNER_P, ana.member_id)
    assert phone.get("/api/mobile/member/inbox", headers=headers).status_code == 401


def test_logout_revokes_this_phone(home, phones_on, phone):
    ana = _join(home)
    headers = _pair(home, ana, phone)
    listed = phone.get("/api/mobile/member/devices", headers=headers).json()["devices"]
    assert [(d["name"], d["this"]) for d in listed] == [("小王的 iPhone", True)]
    assert phone.post("/api/mobile/member/logout", headers=headers).status_code == 200
    assert phone.get("/api/mobile/member/inbox", headers=headers).status_code == 401
    assert ana.get(f"{home['base']}/me/phones").json()["devices"] == []


def _push_body(token):
    _, key = _key_pair()
    return {"apns_token": token, "push_key": key, "environment": "production"}


def test_one_phone_gets_only_one_persons_notifications(home, phones_on, phone):
    root = home["root"]
    ana, lee = _join(home), _join(home, "lee@example.com", "小李")
    owner_device = MobileDevices(root).issue("所有者的手机")["device"]["id"]
    _, key = _key_pair()
    MobileDevices(root).register_push(owner_device, mobile_push.normalize_registration("aa" * 32, key, "production"))
    ana_headers = _pair(home, ana, phone)
    lee_headers = _pair(home, lee, phone, "小李的 iPhone")
    assert phone.post("/api/mobile/member/push", headers=ana_headers, json=_push_body("aa" * 32)).status_code == 200
    assert MobileDevices(root).push_targets() == []                      # 从所有者名下摘掉了
    assert [r["token"] for _, r in MemberDevices(root, ana.member_id).push_targets()] == ["aa" * 32]
    assert phone.post("/api/mobile/member/push", headers=lee_headers, json=_push_body("aa" * 32)).status_code == 200
    assert MemberDevices(root, ana.member_id).push_targets() == []       # 同一台手机换成小李
    assert [r["token"] for _, r in MemberDevices(root, lee.member_id).push_targets()] == ["aa" * 32]


def test_bad_push_registration_is_refused(home, phones_on, phone):
    ana = _join(home)
    headers = _pair(home, ana, phone)
    body = {**_push_body("aa" * 32), "environment": "staging"}
    assert phone.post("/api/mobile/member/push", headers=headers, json=body).status_code == 400
    assert MemberDevices(home["root"], ana.member_id).push_targets() == []


def test_registering_as_the_owner_takes_the_token_off_every_member(home, phones_on, phone):
    from src.gateway.member_devices import claim_push_token
    root = home["root"]
    ana = _join(home)
    headers = _pair(home, ana, phone)
    assert phone.post("/api/mobile/member/push", headers=headers, json=_push_body("bb" * 32)).status_code == 200
    claim_push_token(root, "bb" * 32, keep_member=None)                  # 所有者的手机登记同一个令牌时调用
    assert MemberDevices(root, ana.member_id).push_targets() == []
