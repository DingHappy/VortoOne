"""Mobile read grants must never become administrator or write authority."""

import json
import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from src.gateway.mobile_devices import MobileDevices, MobileStoreError


def test_grant_survives_restart_without_persisting_plaintext(tmp_path):
    store = MobileDevices(str(tmp_path), clock=lambda: 100)
    grant = store.issue("我的手机")
    saved = store.path.read_text()
    assert grant["token"] not in saved
    assert "digest" in saved
    assert MobileDevices(str(tmp_path), clock=lambda: 101).authenticate(grant["token"]) == {
        "instance_id": grant["instance_id"],
        "device": grant["device"],
    }
    assert "digest" not in json.dumps(store.list())
    assert "token" not in json.dumps(store.list())
    if os.name != "nt":
        assert store.path.stat().st_mode & 0o777 == 0o600
        assert store.directory.stat().st_mode & 0o777 == 0o700


def test_expiry_and_revocation_are_independent_per_device(tmp_path):
    now = [100]
    store = MobileDevices(str(tmp_path), clock=lambda: now[0])
    first, second = store.issue("A", 1), store.issue("B", 2)
    store.revoke(first["device"]["id"])
    assert store.authenticate(first["token"]) is None
    assert store.authenticate(second["token"])
    assert store.revoke(first["device"]["id"])["revoked_at"] == 100
    now[0] += 2 * 86400
    assert store.authenticate(second["token"]) is None


def test_reads_do_not_create_state_and_corruption_never_reinitializes(tmp_path):
    store = MobileDevices(str(tmp_path))
    assert store.list() == {"instance_id": None, "devices": []}
    assert store.authenticate("vcm_" + "x" * 43) is None
    assert list(tmp_path.iterdir()) == []
    grant = store.issue("A")
    store.path.write_text("bad")
    for operation in (
        lambda: store.authenticate(grant["token"]),
        store.list,
        lambda: store.issue("B"),
    ):
        with pytest.raises(MobileStoreError):
            operation()
    assert store.path.read_text() == "bad"


def test_device_store_refuses_symlink(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / ".vortoone").mkdir()
    (tmp_path / ".vortoone" / "mobile-devices").symlink_to(outside, target_is_directory=True)
    with pytest.raises(MobileStoreError):
        MobileDevices(str(tmp_path)).issue("A")
    assert not list(outside.iterdir())


@pytest.mark.parametrize("token", ["", "秘密", "Bearer x", "vcm_" + "x" * 42, "vcm_" + "x" * 44])
def test_invalid_token_rejected_without_reading_storage(tmp_path, token):
    assert MobileDevices(str(tmp_path)).authenticate(token) is None
    assert not list(tmp_path.iterdir())


def test_concurrent_issuance_never_loses_existing_grants(tmp_path):
    store = MobileDevices(str(tmp_path))
    store.issue("initial")

    def issue(number):
        try:
            return MobileDevices(str(tmp_path)).issue(f"phone-{number}")
        except MobileStoreError:
            return None  # A busy lock is explicit; no write is reported as accepted.

    with ThreadPoolExecutor(max_workers=6) as executor:
        accepted = [grant for grant in executor.map(issue, range(18)) if grant]
    assert accepted
    assert len(store.list()["devices"]) == len(accepted) + 1
    assert all(store.authenticate(grant["token"]) for grant in accepted)


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "admin-test-only")
    monkeypatch.delenv("AUTODEV_API_TOKEN", raising=False)
    monkeypatch.setenv("VORTOONE_WORKSPACE_SCOPE", "general")
    from src.web.server import app

    client = TestClient(app, base_url="https://gateway.test")
    try:
        yield client, tmp_path
    finally:
        client.close()


ADMIN = {"Authorization": "Bearer admin-test-only"}


def test_retired_mobile_v1_device_routes_are_not_registered(api):
    from fastapi.routing import APIRoute
    from src.web.server import app

    registered = {
        (method, route.path)
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in (route.methods - {"HEAD", "OPTIONS"})
    }
    retired = [
        ("GET", "/api/mobile/v1/bootstrap"),
        ("GET", "/api/mobile/v1/snapshot"),
        ("GET", "/api/mobile/devices"),
        ("POST", "/api/mobile/devices"),
        ("DELETE", "/api/mobile/devices/{device_id}"),
    ]
    for item in retired:
        assert item not in registered, item


@pytest.mark.asyncio
async def test_snapshot_projects_existing_domains_without_mutating_or_exporting_private_profile(tmp_path):
    from src.gateway.main_conversation import claim_main_chat
    from src.memory.assistant_profile import save_profile
    from src.web.routers.mobile import read_mobile_snapshot

    save_profile(str(tmp_path), name="助手", soul="private-soul", about_you="private-persona")
    claim_main_chat(str(tmp_path), "sid-main")
    before = {
        str(path.relative_to(tmp_path)): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file()
    }
    snapshot = await read_mobile_snapshot(str(tmp_path), "inst-1")
    assert "private-" not in str(snapshot)
    sources = snapshot["sources"]
    assert sources["profile"]["data"] == {"name": "助手"}
    assert sources["main_chat"]["data"] == {"sid": "main"}
    assert set(sources) == {"profile", "main_chat"}
    assert all(item["status"] == "current" and item["checked_at"] for item in sources.values())
    after = {
        str(path.relative_to(tmp_path)): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file()
    }
    assert after == before


@pytest.mark.asyncio
async def test_source_failure_is_not_a_successful_empty_list(tmp_path, monkeypatch):
    from src.web.routers import mobile

    def broken(_root):
        raise OSError("private/path/secret")

    monkeypatch.setattr(mobile, "_profile", broken)
    (tmp_path / ".vortoone").mkdir(parents=True, exist_ok=True)
    (tmp_path / ".vortoone" / "main_chat.json").write_text("broken")
    snapshot = await mobile.read_mobile_snapshot(str(tmp_path), "inst-1")
    assert "private/path" not in str(snapshot)
    sources = snapshot["sources"]
    assert (
        sources["main_chat"]
        == sources["profile"]
        == {"status": "unavailable", "checked_at": None, "data": None}
    )
