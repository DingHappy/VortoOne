"""SSO administration must leave platform bindings and unrelated password sessions alone."""

import asyncio
from unittest.mock import AsyncMock

from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
import pytest

from src.agents.principal import OWNER, Principal
from src.gateway.relay_channels import approve_member
from src.gateway.relay_members import verified_member
from src.utils.ids import workspace_owner_id
from src.web import member_auth, server
from src.web.routers import workbench
from src.workflow.members.accounts import MemberAccounts
from src.workflow.members.channels import TeamChannels
from src.workflow.members.oidc import OidcService
from src.workflow.members.registry import MemberRegistry

ISSUER = "https://id.corp.example"
EMAIL = "employee@corp.example"
ADMIN = "/api/auth/oidc/admin/identities"
WS = "/ws/workbench"


@pytest.fixture
def admin(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "owner-test-token")
    monkeypatch.setattr(server.app.state, "workbench_services", {}, raising=False)
    return TestClient(server.app, headers={"Authorization": "Bearer owner-test-token"})


def _member(token):
    client = TestClient(server.app, headers={"Origin": "http://testserver"})
    client.cookies.set(member_auth.MEMBER_COOKIE, token)
    return client


def _invite(root):
    accounts = MemberAccounts(root)
    registry = MemberRegistry(root)
    owner = Principal(OWNER, workspace_owner_id(root), root)
    _, invite = registry.invite(owner)
    aid = accounts.create(EMAIL, "Employee", "example-password")
    mid = registry.accept_invitation(invite, "Employee", email=EMAIL, account=aid)
    accounts.bind_member(aid, mid)
    return aid, mid


def _provider(service, issuer=ISSUER):
    return service.upsert_provider(
        name="Enterprise",
        issuer=issuer,
        client_id="client",
        authorization_endpoint=issuer + "/authorize",
        token_endpoint=issuer + "/token",
        jwks_uri=issuer + "/keys",
        auto_provision=True,
    )


def _sign_in(root):
    service = OidcService(root)
    return service._resolve_member_session(
        _provider(service),
        {"sub": "subject", "email": EMAIL, "email_verified": True},
        return_to="/workbench",
    )


def test_oidc_admin_cannot_revoke_relay_or_mobile_even_when_issuers_overlap(tmp_path, admin):
    root = str(tmp_path)
    owner = Principal(OWNER, workspace_owner_id(root), root)
    channels = TeamChannels(root, owner.id)
    channel = channels.create(owner, "Team", "", "public", [], [])["id"]
    relay = approve_member(root, "123", "relay@example.org", [channel])
    aid, mobile = _invite(root)
    accounts = MemberAccounts(root)
    accounts.bind_external_identity(mobile, ISSUER, "mobile-subject")

    for configured in (False, True):
        if configured:
            _provider(OidcService(root))
            _provider(OidcService(root), "https://account.vortotech.com")
        assert admin.get(ADMIN).json()["identities"] == []
        for mid in (relay, mobile):
            assert admin.delete(f"{ADMIN}/{mid}").status_code == 404
        with verified_member(root, relay, "123") as actor:
            assert actor.id == relay
        assert accounts.find_by_external_identity(ISSUER, "mobile-subject")["id"] == aid


def test_configured_platform_excluded_from_legacy_hybrid_fallback(tmp_path, admin, monkeypatch):
    root = str(tmp_path)
    monkeypatch.setenv("VORTOONE_PLATFORM_ISSUER", ISSUER)
    aid, mid = _invite(root)
    accounts = MemberAccounts(root)
    accounts.bind_external_identity(mid, ISSUER, "mobile-subject")
    with accounts._change() as state:
        del state["accounts"][aid]["external_identity_source"]
    _provider(OidcService(root))
    assert admin.get(ADMIN).json()["identities"] == []
    assert admin.delete(f"{ADMIN}/{mid}").status_code == 404
    assert accounts.find_by_external_identity(ISSUER, "mobile-subject")["id"] == aid


def test_oidc_admin_rechecks_source_if_mobile_replaces_a_listed_identity(tmp_path, admin):
    root = str(tmp_path)
    aid, mid = _invite(root)
    _sign_in(root)
    assert admin.get(ADMIN).json()["identities"][0]["memberId"] == mid
    accounts = MemberAccounts(root)
    accounts.bind_external_identity(mid, ISSUER, "new-mobile")
    assert admin.delete(f"{ADMIN}/{mid}").status_code == 404
    assert accounts.find_by_external_identity(ISSUER, "new-mobile")["id"] == aid


@pytest.mark.parametrize("evidence", ["session", "provider", "source"])
def test_legacy_and_current_hybrid_bindings_survive_restart(tmp_path, admin, evidence):
    root = str(tmp_path)
    aid, mid = _invite(root)
    accounts = MemberAccounts(root)
    password = accounts.open_session(aid)
    login = _sign_in(root)
    if evidence != "source":
        with accounts._change() as state:
            del state["accounts"][aid]["external_identity_source"]
    if evidence == "provider":
        accounts.sign_out(login["sessionToken"])
    else:
        service = OidcService(root)
        service.delete_provider(service.list_admin_providers()[0]["id"])
    rows = OidcService(root).list_bound_identities()
    assert len(rows) == 1 and rows[0]["authMode"] == "hybrid"
    response = admin.delete(f"{ADMIN}/{mid}")
    assert response.status_code == 200, response.text
    assert response.json()["revokedSessions"] == (0 if evidence == "provider" else 1)
    assert MemberAccounts(root).session(login["sessionToken"]) is None
    assert MemberAccounts(root).session(password)["id"] == aid
    assert admin.get(ADMIN).json()["identities"] == []


def _subscribe(ws, desk):
    ws.send_json({"op": "subscribe", "deskId": desk})
    assert ws.receive_json() == {"event": "subscribed", "deskId": desk}


@pytest.mark.parametrize("trigger", ["incoming", "outgoing", "idle"])
def test_unbind_closes_workbench_socket_and_preserves_password_session(
    tmp_path, admin, monkeypatch, trigger
):
    root = str(tmp_path)
    aid, mid = _invite(root)
    password = _member(MemberAccounts(root).open_session(aid))
    browser = _member(_sign_in(root)["sessionToken"])
    created = browser.post("/api/workbench/desks", json={"title": "Member desk"})
    assert created.status_code == 200, created.text
    desk = created.json()["desk"]["id"]
    svc = workbench._service(server.app)
    prompt = AsyncMock()
    monkeypatch.setattr(svc, "send_prompt", prompt)
    # A long timer in the first two cases proves frame checks do not rely on the idle sweep.
    monkeypatch.setattr(workbench, "_MEMBER_WS_RECHECK_SECONDS", 0.05 if trigger == "idle" else 60)
    with browser.websocket_connect(WS) as ws:
        _subscribe(ws, desk)
        response = admin.delete(f"{ADMIN}/{mid}")
        assert response.status_code == 200 and response.json()["revokedSessions"] == 1
        if trigger == "incoming":
            ws.send_json({"op": "session.prompt", "sessionId": "stale", "text": "ignore"})
        elif trigger == "outgoing":
            ws.portal.call(
                svc._broadcast,
                desk,
                {"event": "session.state", "sessionId": "private", "state": "idle"},
            )
        # Bound the wait even if a regression leaves an idle connection open forever.
        close = ws.portal.call(asyncio.wait_for, ws._send_rx.receive(), 3.0)
        assert close["type"] == "websocket.close" and close["code"] == 4401
        prompt.assert_not_awaited()

    assert browser.get("/api/workbench/desks").status_code == 401
    with pytest.raises(WebSocketDisconnect) as exc, browser.websocket_connect(WS):
        pytest.fail("A revoked cookie reopened a workbench socket")
    assert exc.value.code == 4401
    with password.websocket_connect(WS) as ws:
        _subscribe(ws, desk)


def test_invalid_workbench_event_is_reported_without_payload_and_stream_continues(tmp_path, admin):
    member = _member(_sign_in(str(tmp_path))["sessionToken"])
    created = member.post("/api/workbench/desks", json={"title": "Member desk"})
    assert created.status_code == 200, created.text
    desk = created.json()["desk"]["id"]
    svc = workbench._service(server.app)
    with member.websocket_connect(WS) as ws:
        _subscribe(ws, desk)
        ws.portal.call(svc._broadcast, desk, {"event": "private-event", "test": "private-data"})
        valid = {"event": "session.state", "sessionId": "s1", "state": "idle"}
        ws.portal.call(svc._broadcast, desk, valid)
        error = ws.receive_json()
        assert error["event"] == "error" and error["status"] == 500
        assert "private" not in str(error)
        assert ws.receive_json() == valid
