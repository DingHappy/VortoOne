"""所有者转让第 4 项：交出座位——清账号、收电脑权限、撤所有者的手机、换令牌、开认领链接、写审计（ADR-039 第 3 步）。"""
import json

import pytest

from src.gateway.mobile_devices import MobileDevices
from src.gateway.mobile_v2_sessions import MobileV2Sessions
from src.utils.state_dir import state_dir
from src.workflow import owner_seat
from src.workflow.home_identity import ensure_home_identity
from src.workflow.members import accounts as accounts_module
from src.workflow.members.owner_account import OwnerAccount, WrongClaim

PASSWORD = "correct horse battery"
MEMBER_ID = "m_0123456789ab"


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(accounts_module, "_SCRYPT", {"n": 2 ** 4, "r": 8, "p": 1})
    monkeypatch.setattr(accounts_module, "_DECOY", accounts_module._sealed("decoy-password"))
    accounts_module._FAILURES.clear()
    accounts_module._RECENT.update(since=0.0, count=0)
    account = OwnerAccount(str(tmp_path))
    token, _ = account.claim_link()
    account.claim(token, "丁", "ding@example.com", PASSWORD)
    yield str(tmp_path)
    accounts_module._FAILURES.clear()


def _phones(root):
    MobileDevices(root).issue("旧版 iPhone")
    sessions = MobileV2Sessions(root)
    sessions.issue(role="owner", device_name="所有者的 iPhone")
    sessions.issue(role="member", device_name="成员的 iPhone", member_id=MEMBER_ID)


def _audit(root):
    path = state_dir(root) / "audit.log"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def test_the_seat_is_handed_over_and_everything_tied_to_the_old_owner_is_revoked(root):
    _phones(root)
    before = ensure_home_identity(root)
    result = owner_seat.reset_owner_seat(root)

    stored = (state_dir(root) / "members" / "owner.json").read_text(encoding="utf-8")
    assert "ding@example.com" not in stored and "丁" not in stored                       # 前任的名字和邮箱不留
    account = OwnerAccount(root)
    assert account.profile() is None and not account.is_owner_email("ding@example.com")   # 前任的邮箱放开了
    assert account.waiting() and not account.sign_in("ding@example.com", PASSWORD)
    account.claim(result["claim"]["token"], "新所有者", "new@example.com", PASSWORD)
    assert account.profile()["email"] == "new@example.com"

    after = ensure_home_identity(root)
    assert after["home_instance_id"] == before["home_instance_id"]                        # 还是同一个家
    assert after["trust_epoch"] != before["trust_epoch"]                                  # 电脑证明作废

    assert all(device["revoked_at"] is not None for device in MobileDevices(root).list()["devices"])
    sessions = MobileV2Sessions(root)
    assert sessions.list_devices(role="owner") == []
    assert len(sessions.list_devices(role="member", member_id=MEMBER_ID)) == 1           # 成员的手机不动
    assert result["phones_revoked"] == 2

    assert len(result["token"]) >= 40
    entries = _audit(root)
    assert [entry["operation"] for entry in entries[-2:]] == ["所有者转让：开始交出座位", "所有者转让：座位已交出"]
    assert result["audit_recorded"] is True
    written = (state_dir(root) / "audit.log").read_text(encoding="utf-8")
    assert result["claim"]["token"] not in written and result["token"] not in written    # 密钥不进审计


def test_the_old_claim_link_and_password_no_longer_work(root):
    old_link, _ = OwnerAccount(root).claim_link(reset=True)
    owner_seat.reset_owner_seat(root)
    with pytest.raises(WrongClaim):
        OwnerAccount(root).claim(old_link, "丁", "ding@example.com", PASSWORD)


def test_each_handover_makes_a_new_token_and_link(root):
    first = owner_seat.reset_owner_seat(root)
    second = owner_seat.reset_owner_seat(root)
    assert first["token"] != second["token"] and first["claim"]["token"] != second["claim"]["token"]


def test_nothing_is_touched_when_the_audit_cannot_be_written(root, monkeypatch):
    _phones(root)
    before = ensure_home_identity(root)
    monkeypatch.setattr(owner_seat, "_audit", lambda *args, **kwargs: False)
    with pytest.raises(owner_seat.SeatError):
        owner_seat.reset_owner_seat(root)
    assert OwnerAccount(root).profile()["email"] == "ding@example.com"
    assert ensure_home_identity(root)["trust_epoch"] == before["trust_epoch"]
    assert MobileV2Sessions(root).list_devices(role="owner") != []


def test_the_seat_is_not_handed_over_while_the_service_runs(root):
    from src.utils.home_maintenance import FileLease, HomeMaintenanceError
    lock = state_dir(root) / "runtime.lock"
    lock.write_text("")
    lease = FileLease(lock).acquire()
    try:
        with pytest.raises((HomeMaintenanceError, OSError, RuntimeError)):
            owner_seat.reset_owner_seat(root)
    finally:
        lease.release()
    assert OwnerAccount(root).profile()["email"] == "ding@example.com"
