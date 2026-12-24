import json
import secrets
import uuid

import pytest
from fastapi.testclient import TestClient

from src.gateway.mobile_devices import MobileDevices, MobileStoreError
from src.gateway.mobile_pairing import MobilePairing, PairingDenied


def proof():
    return "vcm_" + secrets.token_urlsafe(32)


def test_window_and_two_sided_confirmation_do_not_implicitly_grant_access(tmp_path):
    service = MobilePairing(str(tmp_path), clock=lambda: 100)
    rid, token = uuid.uuid4().hex, proof()
    with pytest.raises(ValueError):
        service.start(rid, "手机", token)
    service.window(True)
    pending = service.start(rid, "手机", token)
    assert service.authenticate(token) is None
    assert service.start(rid, "手机", token) == pending
    with pytest.raises(PairingDenied):
        service.start(rid, "手机", proof())
    with pytest.raises(PairingDenied):
        service.status(rid, proof())
    with pytest.raises(ValueError):
        service.decide(rid, "WRONG123", True)
    approved = service.decide(rid, pending["code"], True)
    assert approved["status"] == "approved"
    assert service.decide(rid, pending["code"], True, 90) == approved
    assert len(service.list()["devices"]) == 1
    assert service.status(rid, token) == approved
    assert MobileDevices(str(tmp_path), clock=lambda: 101).authenticate(token)
    assert token not in service.path.read_text()
    assert "digest" not in json.dumps(service.overview())


@pytest.mark.parametrize("change", ["close", "reopen", "expire", "reject", "cancel"])
def test_stale_or_cancelled_pairing_cannot_be_approved(tmp_path, change):
    now = [100]
    service = MobilePairing(str(tmp_path), clock=lambda: now[0])
    service.window(True)
    rid, token = uuid.uuid4().hex, proof()
    pending = service.start(rid, "手机", token)
    if change == "close":
        service.window(False)
    elif change == "reopen":
        service.window(True)
    elif change == "expire":
        now[0] = 400
    elif change == "reject":
        service.decide(rid, pending["code"], False)
    else:
        service.cancel(rid, token)
    with pytest.raises(ValueError):
        service.decide(rid, pending["code"], True)
    assert not service.list()["devices"]
    assert service.authenticate(token) is None


def test_cancellation_after_lost_approval_response_revokes_own_grant(tmp_path):
    service = MobilePairing(str(tmp_path), clock=lambda: 100)
    service.window(True)
    rid, token = uuid.uuid4().hex, proof()
    pending = service.start(rid, "手机", token)
    service.decide(rid, pending["code"], True)
    assert service.cancel(rid, token)["status"] == "revoked"
    assert service.authenticate(token) is None
    with pytest.raises(ValueError):
        service.decide(rid, pending["code"], True)
    assert len(service.list()["devices"]) == 1


def test_bounded_window_and_duplicate_credentials(tmp_path):
    service = MobilePairing(str(tmp_path), clock=lambda: 100)
    service.window(True)
    token = proof()
    first = service.start(uuid.uuid4().hex, "手机", token)
    with pytest.raises(ValueError):
        service.start(uuid.uuid4().hex, "重复凭证", token)
    for number in range(7):
        service.start(uuid.uuid4().hex, f"phone-{number}", proof())
    with pytest.raises(ValueError):
        service.start(uuid.uuid4().hex, "too-many", proof())
    assert service.status(first["id"], token)["status"] == "pending"


def test_corrupt_pairing_metadata_is_not_reset(tmp_path):
    service = MobilePairing(str(tmp_path), clock=lambda: 100)
    service.window(True)
    raw = json.loads(service.path.read_text())
    raw["pairings"] = [{"id": 12}]
    service.path.write_text(json.dumps(raw))
    before = service.path.read_bytes()
    with pytest.raises(MobileStoreError):
        service.window(True)
    assert service.path.read_bytes() == before


ADMIN = {"Authorization": "Bearer test-admin-pairing"}


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "test-admin-pairing")
    monkeypatch.setenv("VORTOONE_WORKSPACE_SCOPE", "general")
    from src.web.server import app

    client = TestClient(app, base_url="https://gateway.test")
    yield client
    client.close()


def test_retired_legacy_pairing_http_routes_are_not_registered(api):
    from fastapi.routing import APIRoute
    from src.web.server import app

    registered = {
        (method, route.path)
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in (route.methods - {"HEAD", "OPTIONS"})
    }
    retired = [
        ("GET", "/api/mobile/pairings"),
        ("POST", "/api/mobile/pairing-window"),
        ("POST", "/api/mobile/pairings/{request_id}/decision"),
        ("POST", "/api/mobile/pairing/start"),
        ("POST", "/api/mobile/pairing/status"),
        ("POST", "/api/mobile/pairing/cancel"),
    ]
    for item in retired:
        assert item not in registered, item
