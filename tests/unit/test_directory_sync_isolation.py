"""A self-hosted workspace can pause directory writes without losing local accounts."""

import os

from fastapi.testclient import TestClient
import pytest

from src.gateway import platform_client
from src.gateway.mobile_v2_sessions import mint_hs256_assertion
from src.gateway.remote_access import RemoteAccessStore
from src.web import app_views
from src.web.routers.account_access import _sync_platform_home_registration
from tests.unit.test_mobile_v2 import workspace_env  # noqa: F401 - provisioned local users

ORIGIN = "https://team.example.test:8443"
ISSUER = "https://account.vortotech.com"


@pytest.fixture(autouse=True)
def no_platform_io(monkeypatch):
    for var in (
        "VORTOONE_APP_RELAY_URL", "VORTOONE_PLATFORM_HOME_TOKEN",
        "VORTOONE_PUBLIC_URL", "VORTOONE_MOBILE_PUBLIC_ORIGIN",
    ):
        monkeypatch.delenv(var, raising=False)

    async def reject(*args, **kwargs):
        pytest.fail("unexpected directory write")

    monkeypatch.setattr(platform_client.ThinPlatformClient, "_request", reject)
    monkeypatch.setattr(platform_client, "register_home_with_platform", reject)


@pytest.fixture
def bound(workspace_env):
    root = workspace_env["root"]
    binding = platform_client.PlatformBindingStore(root)
    old = binding.save(
        base_url=ISSUER, home_id=workspace_env["home_id"], home_token="vth_local_test",
        endpoint="https://previous.example.test",
    )
    owner = TestClient(
        workspace_env["app"], headers={**workspace_env["owner_headers"], "Origin": "http://testserver"}
    )
    url = f"/api/app/organizations/{app_views.home_id(root)}/remote-access"
    config = {"mode": "custom", "publicOrigin": ORIGIN, "startTunnel": False}
    saved = owner.put(url, json={**config, "syncDirectory": False})
    assert saved.status_code == 200
    assert saved.json()["platformLinked"] and not saved.json()["syncDirectory"]
    assert saved.json()["inviteOrigin"] == ORIGIN
    yield workspace_env
    assert binding.read() == old


async def test_invites_and_registration_skip_bound_directory(bound, monkeypatch):
    root = bound["root"]
    monkeypatch.setenv("VORTOONE_PUBLIC_URL", ORIGIN)
    assert platform_client._resolved_home_meta(root)[2] == ""
    assert platform_client.directory_client_from_root(root) is None
    monkeypatch.setenv("VORTOONE_PLATFORM_HOME_TOKEN", "vth_local_env_test")
    client = platform_client.platform_client_from_root(root)
    assert client is not None and client.home_token == "vth_local_env_test"
    invite = {"url": ORIGIN + "/invite/local-secret"}
    assert await platform_client.enrich_invitation_with_platform(root, invite) == invite
    assert not await platform_client.sync_platform_heartbeat_once(root, client=client)
    assert not await _sync_platform_home_registration(
        root, issuer=ISSUER, access_token="local-only", name="Self-host"
    )


def test_older_client_cannot_reenable_directory_by_editing_address(bound):
    root = bound["root"]
    owner = TestClient(
        bound["app"], headers={**bound["owner_headers"], "Origin": "http://testserver"}
    )
    base = f"/api/app/organizations/{app_views.home_id(root)}"
    replacement = "https://later.example.test:9443"
    saved = owner.put(base + "/remote-access", json={"mode": "custom", "publicOrigin": replacement})
    assert saved.json()["syncDirectory"] is False
    invite = owner.post(base + "/invitations", json={"email": "test@example.test"})
    assert invite.json()["url"].startswith(replacement + "/invite/")
    assert "platformCode" not in invite.json()


@pytest.mark.parametrize("disable_during", ["unread", "heartbeat"])
async def test_sync_can_be_stopped_during_async_collection(bound, disable_during, monkeypatch):
    root = bound["root"]
    store = RemoteAccessStore(root)
    store.save(mode="custom", public_origin=ORIGIN, sync_directory=True)
    client = platform_client.directory_client_from_root(root)
    assert client is not None
    heard = []

    def unread(*args):
        if disable_during == "unread":
            store.save(mode="custom", public_origin=ORIGIN, sync_directory=False)
        return {}

    async def heartbeat(home_id, **kwargs):
        heard.append(kwargs["endpoint"])
        store.save(mode="custom", public_origin=ORIGIN, sync_directory=False)

    monkeypatch.setattr(client, "heartbeat", heartbeat)
    assert not await platform_client.sync_platform_heartbeat_once(
        root, client=client, unread_by_subject_provider=unread
    )
    assert heard == ([] if disable_during == "unread" else [ORIGIN])


def test_mobile_sign_in_and_join_stay_local_even_with_a_previous_binding(bound):
    def assertion(subject, email):
        return mint_hs256_assertion(
            secret=os.environ["VORTOONE_PLATFORM_ASSERTION_SECRET"], issuer=ISSUER,
            subject=subject, home_id=bound["home_id"], email=email, email_verified=True,
        )

    client = TestClient(bound["app"])
    owner = client.post(
        "/api/mobile/v2/session/email",
        json={"email": "owner@example.com", "password": "OwnerPass123!", "deviceName": "Test"},
    )
    assert owner.status_code == 200
    headers = {"Authorization": "Bearer " + owner.json()["token"]}
    linked = client.post(
        "/api/mobile/v2/account/bind-platform", headers=headers,
        json={
            "assertion": assertion("sub_owner_1", "owner@example.com"),
            "platformAccessToken": "test_access_token_only",
            "publicEndpoint": ORIGIN,
        },
    )
    assert linked.status_code == 200
    assert linked.json()["homeRegistered"] is linked.json()["platformSynced"] is False

    email = "member@example.test"
    issued = client.post(
        "/api/mobile/v2/invitations/create", headers=headers, json={"email": email},
    )
    assert issued.status_code == 200
    invite = issued.json()
    assert invite["url"].startswith(ORIGIN + "/invite/")
    assert "platformCode" not in invite
    joined = client.post(
        "/api/mobile/v2/session/exchange",
        json={
            "assertion": assertion("test_member", email),
            "inviteToken": invite["url"].rsplit("/", 1)[1],
            "deviceName": "Member",
        },
    )
    assert joined.status_code == 200 and joined.json()["role"] == "member"
