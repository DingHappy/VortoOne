"""成员的手机（ADR-033 第 1、3、4 条）：每人一本登记，只有本人在自己的 Desktop 上批准，所有者能看能撤销。"""
import secrets
import uuid

import pytest

from src.gateway.member_devices import MAX_PHONES, MemberDevices, PairingDenied, devices_directory
from src.gateway.mobile_devices import MobileDevices
from src.web import app_members
from tests.unit.test_member_agents import OWNER_P, _join, home  # noqa: F401 - pytest fixture


@pytest.fixture
def phones_on(monkeypatch):
    monkeypatch.setenv("VORTOONE_MEMBER_PHONES", "1")
    monkeypatch.setenv("VORTOONE_MOBILE_PUBLIC_ORIGIN", "https://phone.example.com")


def _url(home, tail=""):
    return f"{home['base']}/me/phones{tail}"


def _phone_starts(root, member_id, window, name="小王的 iPhone"):
    """手机那一边：自己生成凭据，扫码拿到成员 id 和窗口 id 后开始配对。"""
    token = "vcm_" + secrets.token_urlsafe(32)
    request_id = uuid.uuid4().hex
    view = MemberDevices(root, member_id).start(request_id, name, token, window)
    return request_id, token, view


def _pair(home, client, name="小王的 iPhone"):
    """成员在 Desktop 上添加一台手机并批准，返回手机的凭据。"""
    import json
    opened = client.post(_url(home, "/pairing"), json={"open": True})
    assert opened.status_code == 200, opened.text
    qr = json.loads(opened.json()["pairing"]["open"]["qr"])
    request_id, token, view = _phone_starts(home["root"], qr["member"], qr["window"], name)
    shown = client.get(_url(home)).json()["pairing"]["requests"]
    assert [item["code"] for item in shown] == [view["code"]]          # Desktop 和手机上是同一串核对码
    decided = client.post(_url(home, f"/pairings/{request_id}"), json={"code": view["code"], "approve": True})
    assert decided.status_code == 200, decided.text
    return token


def test_a_members_phone_lands_only_in_their_own_register(home, phones_on):
    ana, lee = _join(home), _join(home, "lee@example.com", "小李")
    token = _pair(home, ana)
    assert MemberDevices(home["root"], ana.member_id).authenticate(token) is not None
    assert MemberDevices(home["root"], lee.member_id).authenticate(token) is None
    assert MobileDevices(home["root"]).authenticate(token) is None          # 不在所有者那一本里
    assert [p["name"] for p in ana.get(_url(home)).json()["devices"]] == ["小王的 iPhone"]
    assert lee.get(_url(home)).json()["devices"] == []
    assert MemberDevices(home["root"], ana.member_id).active()[0]["scopes"] == ["member:inbox"]


def test_only_the_member_themself_can_approve(home, phones_on):
    import json
    ana, lee = _join(home), _join(home, "lee@example.com", "小李")
    qr = json.loads(ana.post(_url(home, "/pairing"), json={"open": True}).json()["pairing"]["open"]["qr"])
    request_id, _token, view = _phone_starts(home["root"], ana.member_id, qr["window"])
    body = {"code": view["code"], "approve": True}
    assert home["owner"].post(_url(home, f"/pairings/{request_id}"), json=body).status_code == 403
    assert lee.post(_url(home, f"/pairings/{request_id}"), json=body).status_code == 404   # 他那一本里没有
    assert ana.post(_url(home, f"/pairings/{request_id}"), json={"code": "AAAA-BBBB", "approve": True}
                    ).status_code == 400                                                  # 核对码不对
    assert MemberDevices(home["root"], ana.member_id).active() == []


def test_the_window_id_from_the_code_must_match(home, phones_on):
    ana = _join(home)
    ana.post(_url(home, "/pairing"), json={"open": True})
    with pytest.raises(PairingDenied):
        _phone_starts(home["root"], ana.member_id, "0" * 32)
    ana.post(_url(home, "/pairing"), json={"open": False})
    store = MemberDevices(home["root"], ana.member_id)
    assert store.window_id() is None


def test_another_members_window_does_not_open_mine(home, phones_on):
    import json
    ana, lee = _join(home), _join(home, "lee@example.com", "小李")
    qr = json.loads(lee.post(_url(home, "/pairing"), json={"open": True}).json()["pairing"]["open"]["qr"])
    with pytest.raises(PairingDenied):
        _phone_starts(home["root"], ana.member_id, qr["window"])


def test_at_most_five_phones(home, phones_on):
    ana = _join(home)
    for number in range(MAX_PHONES):
        _pair(home, ana, f"手机 {number}")
    import json
    qr = json.loads(ana.post(_url(home, "/pairing"), json={"open": True}).json()["pairing"]["open"]["qr"])
    request_id, _token, view = _phone_starts(home["root"], ana.member_id, qr["window"], "第六台")
    refused = ana.post(_url(home, f"/pairings/{request_id}"), json={"code": view["code"], "approve": True})
    assert refused.status_code == 400 and "5" in refused.json()["error"]["message"]
    gone = ana.get(_url(home)).json()["devices"][0]["id"]
    assert ana.delete(_url(home, f"/{gone}")).status_code == 200
    assert ana.post(_url(home, f"/pairings/{request_id}"), json={"code": view["code"], "approve": True}
                    ).status_code == 200


def test_pairing_stays_closed_until_member_phones_are_turned_on(home, monkeypatch):
    monkeypatch.setenv("VORTOONE_MOBILE_PUBLIC_ORIGIN", "https://phone.example.com")
    ana = _join(home)
    assert ana.get(_url(home)).json()["pairing"]["available"] is False
    refused = ana.post(_url(home, "/pairing"), json={"open": True})
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "phones_unavailable"


def test_removal_revokes_the_phones_at_once_and_the_sweep_deletes_them(home, phones_on):
    ana = _join(home)
    token = _pair(home, ana)
    app_members.remove_member(home["root"], OWNER_P, ana.member_id)
    assert MemberDevices(home["root"], ana.member_id).authenticate(token) is None   # 不等 7 天
    assert devices_directory(home["root"], ana.member_id).exists()
    from datetime import datetime, timedelta, timezone
    from src.workflow.members import personal_space
    removed = personal_space.purge_due(home["root"], now=datetime.now(timezone.utc) + timedelta(days=8))
    app_members._delete_phones(home["root"], removed or [ana.member_id])
    assert not devices_directory(home["root"], ana.member_id).exists()


def test_the_owner_sees_and_revokes_without_codes(home, phones_on):
    ana = _join(home)
    token = _pair(home, ana)
    listed = home["owner"].get(f"{home['base']}/members/{ana.member_id}/phones")
    assert listed.status_code == 200
    phone = listed.json()["phones"][0]
    assert set(phone) == {"id", "name", "createdAt", "expiresAt", "pushRefreshedAt"}
    assert ana.get(f"{home['base']}/members/{ana.member_id}/phones").status_code == 403
    assert ana.delete(f"{home['base']}/members/{ana.member_id}/phones/{phone['id']}").status_code == 403
    revoked = home["owner"].delete(f"{home['base']}/members/{ana.member_id}/phones/{phone['id']}")
    assert revoked.status_code == 200 and revoked.json()["phones"] == []
    assert MemberDevices(home["root"], ana.member_id).authenticate(token) is None


def test_member_phone_routes_are_for_members_only(home, phones_on):
    owner = home["owner"]
    assert owner.get(_url(home)).status_code == 403
    assert owner.post(_url(home, "/pairing"), json={"open": True}).status_code == 403
    assert owner.get(f"{home['base']}/members/{'0' * 8}/phones").status_code == 404


def test_a_symlinked_register_is_refused(home, phones_on, tmp_path):
    from src.gateway.mobile_devices import MobileStoreError
    ana = _join(home)
    outside = tmp_path / "outside"
    outside.mkdir()
    target = devices_directory(home["root"], ana.member_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(outside)
    with pytest.raises(MobileStoreError):
        MemberDevices(home["root"], ana.member_id).open_window()
    assert ana.get(_url(home)).status_code == 409
