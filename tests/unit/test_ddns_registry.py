"""Only temporary files, injected timestamps and loopback literals are used here."""

import os
import re
import stat
from concurrent.futures import ThreadPoolExecutor

import pytest

from src.gateway import ddns_registry
from src.gateway.ddns_registry import LEASE_SECONDS, Registry


@pytest.fixture
def db(tmp_path):
    return Registry(tmp_path / "preview" / "leases.sqlite3")


def test_assignment_survives_restart_without_storing_owner_or_publishing(db):
    owner = "opaque-desktop-owner"
    assert db.hostname(owner) is None
    host = db.allocate(owner)
    assert re.fullmatch(r"[a-f0-9]{20}\.home\.vortoone\.test", host)
    assert Registry(db.path).allocate(owner) == db.hostname(owner) == host
    assert db.resolve(host, now=1) is None
    assert owner.encode() not in db.path.read_bytes()
    if os.name == "posix":
        assert stat.S_IMODE(db.path.stat().st_mode) == 0o600


def test_renew_change_and_expiry_are_distinct(db):
    host = db.allocate("alpha")
    assert db.update("alpha", host, "127.0.0.1", now=0) == 1
    assert db.update("alpha", host, "127.0.0.1", now=20) == 1
    assert db.resolve(host, now=LEASE_SECONDS) == ("127.0.0.1", 1)
    assert db.update("alpha", host, "::1", now=305) == 2
    with pytest.raises(ValueError):
        db.update("alpha", host, "127.0.0.1", now=304)
    restarted = Registry(db.path)
    assert restarted.resolve(host, now=305 + LEASE_SECONDS - 1) == ("::1", 2)
    assert restarted.resolve(host, now=305 + LEASE_SECONDS) is None
    assert restarted.hostname("alpha") == host
    assert restarted.update("alpha", host, "::1", now=800) == 2
    assert restarted.update("alpha", host, "127.0.0.1", now=810) == 3


def test_only_owner_can_publish_and_retired_name_cannot_be_reassigned(db, monkeypatch):
    names = iter(["a" * 20, "b" * 20, "a" * 20, "b" * 20, "c" * 20])
    monkeypatch.setattr(ddns_registry.secrets, "token_hex", lambda _: next(names))
    host = db.allocate("alpha")
    db.update("alpha", host, "::1", now=1)
    second = db.allocate("beta")
    assert second != host
    with pytest.raises(ValueError) as exc:
        db.update("beta", host, "127.0.0.1", now=4)
    assert "beta" not in str(exc.value)
    assert db.resolve(host, now=4) == ("::1", 1)
    db.release("alpha")
    db.release("alpha")
    assert db.hostname("alpha") is db.resolve(host, now=5) is None
    assert db.hostname("beta") == second
    # Deliberate collisions with both the retired name and an active name.
    assert db.allocate("alpha") == "c" * 20 + ".home.vortoone.test"
    with pytest.raises(ValueError):
        db.update("alpha", host, "127.0.0.1", now=5)
    assert db.resolve(host, now=5) is None


@pytest.mark.parametrize(
    "address",
    ["127.0.0.2", "0.0.0.0", "192.168.1.1", "1.1.1.1", "::", "::ffff:127.0.0.1", "localhost", None],
)
def test_only_two_preview_addresses_are_allowed(db, address):
    host = db.allocate("alpha")
    with pytest.raises(ValueError):
        db.update("alpha", host, address, now=3)
    assert db.resolve(host, now=3) is None


@pytest.mark.parametrize("now", [False, 1.0, -1, 2**63, None])
def test_invalid_time_does_not_publish(db, now):
    host = db.allocate("alpha")
    with pytest.raises(ValueError):
        db.update("alpha", host, "::1", now=now)
    with pytest.raises(ValueError):
        db.resolve(host, now=now)
    assert db.resolve(host, now=1) is None


def test_concurrent_allocations_and_renewals_are_idempotent(db):
    def publish(_):
        instance = Registry(db.path)
        host = instance.allocate("alpha")
        return host, instance.update("alpha", host, "127.0.0.1", now=100)

    with ThreadPoolExecutor(max_workers=5) as workers:
        results = list(workers.map(publish, range(15)))
    assert set(results) == {(db.hostname("alpha"), 1)}


def test_bad_owner_and_unreadable_database_fail_closed(db):
    for invalid in ("", " ", "a\0b", None):
        with pytest.raises(ValueError):
            db.allocate(invalid)
    db.path.parent.mkdir(parents=True, exist_ok=True)
    db.path.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="^ddns_unavailable$"):
        db.allocate("private-owner")
    assert db.path.read_bytes() == b"corrupt"
