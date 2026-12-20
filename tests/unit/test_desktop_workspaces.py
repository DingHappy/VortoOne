"""Local-only desktop collaboration API. No real registration, sessions or outbound traffic."""

from __future__ import annotations

import asyncio
import secrets

import pytest

from src.gateway import desktop_workspaces
from src.gateway.desktop_workspaces import DesktopWorkspaces, Guest, GuestError
from src.gateway.relay_pairing import encode
from tests.unit.test_desktop_setup import ORIGIN, installed, sign_in  # noqa: F401

PATH = "/api/app/desktop/guest"
ROUTE = "a" * 32


def test_guest_owner_requires_authenticated_same_origin(installed):
    spawn, _marker = installed
    browser = spawn()
    body = {"action": "list"}
    assert browser.post(PATH, headers=ORIGIN, json=body).status_code in (401, 403)
    sign_in(browser)
    for headers in (
        {},
        {"Origin": "https://external.invalid"},
        {**ORIGIN, "X-Forwarded-For": "127.0.0.1"},
    ):
        assert browser.post(PATH, headers=headers, json=body).status_code == 403
    good = browser.post(PATH, headers=ORIGIN, json=body)
    assert good.status_code == 200 and good.json()["workspaces"] == []
    assert good.headers["cache-control"] == "no-store"
    invalid = browser.post(
        PATH, headers=ORIGIN, json={"action": "login", "password": "do-not-echo"}
    )
    assert "do-not-echo" not in invalid.text
    assert invalid.json()["problem"] == "invalid"


async def test_guest_binding_encrypted_restart_and_duplicate_registration(tmp_path):
    directory = DesktopWorkspaces(tmp_path)
    record = {
        "host": "peer",
        "cookie": "sensitive-session",
        "permit": "x" * 64,
        "account": "member",
    }
    guest = Guest(directory, ROUTE, record)
    directory.guests[ROUTE] = guest
    directory.active = ROUTE
    directory.save()
    assert b"sensitive-session" not in directory.store.path.read_bytes()
    assert "sensitive-session" not in str(directory.view())
    restored = DesktopWorkspaces(tmp_path)
    assert restored.guests[ROUTE].record == record
    with pytest.raises(GuestError, match="paired"):
        await restored.action(
            dict(action="register", route=ROUTE, invite=encode(b"\x02" + secrets.token_bytes(31)))
        )
    with pytest.raises(GuestError, match="invalid"):
        await guest.request({"op": "run"})
    with pytest.raises(GuestError, match="forbidden"):
        await guest.request({"op": "dm_messages"})
    pending = asyncio.create_task(restored.action(dict(action="watch", version=restored.version)))
    await asyncio.sleep(0)
    await restored.action(dict(action="forget", route=ROUTE))
    assert not (await asyncio.wait_for(pending, 1))["workspaces"]
    assert not DesktopWorkspaces(tmp_path).guests


async def test_desktop_session_does_not_follow_redirects(tmp_path):
    from yarl import URL

    manager = desktop_workspaces.DesktopWorkspaces(tmp_path)
    async with manager.client("test-only") as http:
        assert (
            http.cookie_jar.filter_cookies(URL(manager.origin))["vc_session"].value == "test-only"
        )
        assert not http.cookie_jar.filter_cookies(URL("https://other.invalid/"))
        with pytest.raises(GuestError, match="offline"):
            await http.trace_configs[0].on_request_redirect.send(http, None, None)


def test_handover_resumes_only_active_paired_workspace(installed):
    from pathlib import Path

    spawn, marker = installed
    original = marker.read_bytes()
    manager = desktop_workspaces.directory(Path.cwd())
    manager.guests[ROUTE] = Guest(manager, ROUTE, {"host": "peer"})
    manager.active = ROUTE
    sign_in(spawn(), "/desktop/join")
    sign_in(spawn(), "/", headers={"X-Forwarded-Host": "other.example"})
    manager.active = ""
    sign_in(spawn())
    assert marker.read_bytes() == original
