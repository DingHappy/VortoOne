"""Desktop DDNS preview is isolated from both the production DNS and member invitations."""

from __future__ import annotations

import os

import pytest

from src.gateway import ddns_preview
from src.gateway.desktop_link import GuestError
from src.gateway.remote_access import RemoteAccessStore, validate_public_https_origin
from src.web.routers.app_api._common import (
    _configured_invitation_origin,
    _shareable_invitation_origin,
)
from tests.unit.test_desktop_setup import ORIGIN, installed, sign_in  # noqa: F401

PATH = "/api/app/desktop/guest"


def _preview(monkeypatch):
    monkeypatch.setenv("VORTOONE_BUNDLED_DESKTOP", "1")
    monkeypatch.setenv("VORTOONE_BUNDLED_DESKTOP_VERSION", "0.3.53-preview.4")
    monkeypatch.delenv("VORTOONE_PUBLIC_URL", raising=False)


def test_trial_is_owner_only_and_never_changes_invites(installed, monkeypatch):
    _preview(monkeypatch)
    spawn, _ = installed
    client = spawn()
    store = RemoteAccessStore(os.getcwd())
    live = "https://team.example.test:8443"
    store.save(mode="custom", public_origin=live, sync_directory=False)

    def run(operation, **fields):
        response = client.post(
            PATH, headers=ORIGIN, json={"action": "ddns-preview", "operation": operation, **fields}
        )
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        return response.json()

    trial = {"action": "ddns-preview", "operation": "allocate"}
    assert client.post(PATH, headers=ORIGIN, json=trial).status_code in (401, 403)
    sign_in(client)
    for headers in ({"Origin": live}, {**ORIGIN, "X-Forwarded-For": "127.0.0.1"}):
        assert client.post(PATH, headers=headers, json=trial).status_code == 403
    assert run("status")["hostname"] is None
    assert run("allocate", address="10.0.0.1")["problem"] == "invalid"
    assert run("allocate", owner="another-user")["problem"] == "invalid"
    first = run("allocate")
    name = first["hostname"]
    assert name.endswith(".home.vortoone.test") and first["checked"]
    assert run("allocate") == first
    assert run("change", hostname="wrong")["problem"] == "stale"
    other = run("change", hostname=name)
    assert other["hostname"] == name and other["address"] == "::1"
    assert other["revision"] == 2 and other["checked"]
    assert run("check", hostname=name) == other
    assert run("status")["hostname"] == name
    assert run("release", hostname=name)["hostname"] is None
    assert run("allocate")["hostname"] != name
    assert run("release", hostname=name)["problem"] == "stale"
    assert _configured_invitation_origin() == live
    assert store.read()["sync_directory"] is False
    monkeypatch.setenv("VORTOONE_BUNDLED_DESKTOP_VERSION", "0.3.53")
    assert run("allocate")["problem"] == "unavailable"


async def test_preview_switch_failure_restores_previous_address(tmp_path, monkeypatch):
    _preview(monkeypatch)
    root = str(tmp_path)
    trial = {"action": "ddns-preview", "operation": "allocate"}
    first = await ddns_preview.preview_action(root, trial)

    async def flaky(_registry, _name, address):
        if address == "::1":
            raise ValueError("probe_failed")

    monkeypatch.setattr(ddns_preview, "probe", flaky)
    with pytest.raises(GuestError, match="probe_failed"):
        await ddns_preview.preview_action(
            root, dict(trial, operation="change", hostname=first["hostname"])
        )
    result = await ddns_preview.preview_action(root, dict(trial, operation="status"))
    assert result["address"] == first["address"] and not result["checked"]


@pytest.mark.parametrize(
    "origin",
    [
        "https://home.vortoone.test",
        "https://ab.home.vortoone.test:8443",
        "https://X.HOME.VORTOONE.TEST.",
    ],
)
def test_trial_cannot_be_used_for_member_invites(monkeypatch, origin):
    with pytest.raises(ValueError):
        validate_public_https_origin(origin)
    monkeypatch.setenv("VORTOONE_PUBLIC_URL", origin)
    assert _configured_invitation_origin() == ""
    assert _shareable_invitation_origin(origin) == ""
