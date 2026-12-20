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


def paired_guest(tmp_path, *, delta=1):
    from src.gateway.desktop_link import Connection
    from src.gateway.relay_pairing import new_key

    manager = DesktopWorkspaces(str(tmp_path), origin="http://127.0.0.1:12345")
    guest = Guest(manager, ROUTE, {"host": "test", "key": new_key()})
    manager.guests[ROUTE] = guest
    manager.active = ROUTE
    guest.paired({"live": 1, "dm": 1, "delta": delta}, "test")
    guest.status("relay")
    guest.link = Connection(guest, None)
    guest.link.link.open = lambda packet: packet
    return manager, guest


@pytest.mark.parametrize(
    ("code", "notice", "reason"),
    [
        (1000, None, "offline"),
        (1006, None, "offline"),
        (4402, None, "payment"),
        (4429, None, "busy"),
        (1000, "revoked", "revoked"),
        (1000, "denied", "offline"),
        (1000, "expired", "offline"),
    ],
)
async def test_transport_close_alone_cannot_revoke_a_pairing(tmp_path, code, notice, reason):
    _, guest = paired_guest(tmp_path)

    class ClosedSocket:
        close_code = code

        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

    guest.link.ws = ClosedSocket()
    if notice:
        guest.link.incoming({"type": notice})
    await guest.link.listen()
    assert guest.link.dead.is_set() and guest.link.error == reason


async def waiting_watch(manager):
    task = asyncio.create_task(manager.action({"action": "watch", "version": manager.version}))
    await asyncio.sleep(0)
    assert manager._watchers
    return task


@pytest.mark.parametrize("dm", [True, False])
async def test_live_notice_is_one_shot_scoped_to_the_current_connection(tmp_path, dm):
    manager, guest = paired_guest(tmp_path)
    before = manager.view()
    active = before["workspaces"][0]
    assert active["delta"] and active["generation"] == guest.generation
    message = {"id": "one", "text": "private test content"}
    event = {
        "type": "dm_changed" if dm else "channel_changed",
        "channelId": "shared",
        "previousCursor": "a" * 32,
        "page": {"messages": [message], "cursor": "c" * 32, "delta": True, "more": False},
    }
    if dm:
        event["memberId"] = "peer"
    waiting = await waiting_watch(manager)
    guest.link.incoming({**event, "route": "untrusted", "generation": "untrusted"})
    result = await asyncio.wait_for(waiting, 1)
    assert result["notice"] == {**event, "route": ROUTE, "generation": guest.generation}
    assert result["version"] != before["version"]
    assert not manager._watchers
    assert "notice" not in await manager.action({"action": "list"})
    assert "notice" not in await manager.action({"action": "watch", "version": before["version"]})
    assert "private test content" not in str(manager.store._read())
    previous = guest.generation
    guest.paired({"live": 1, "dm": 1, "delta": 1}, "test")
    assert previous != guest.generation


@pytest.mark.parametrize("stale", ["disconnect", "superseded", "changed_route", "new_generation"])
async def test_notices_are_dropped_if_a_connection_changed_before_delivery(tmp_path, stale):
    manager, guest = paired_guest(tmp_path)
    waiting = await waiting_watch(manager)
    guest.link.incoming({"type": "channel_changed", "channelId": "shared"})
    if stale == "disconnect":
        guest.status("offline")
    elif stale == "superseded":
        manager.changed()
    elif stale == "changed_route":
        manager.active = ""
    else:
        guest.paired({"live": 1, "delta": 1}, "test")
    assert "notice" not in await asyncio.wait_for(waiting, 1)
    assert not manager._watchers


@pytest.mark.parametrize("delta", [None, "1", True, 0])
async def test_legacy_host_only_wakes_watch_without_sending_a_body(tmp_path, delta):
    manager, guest = paired_guest(tmp_path, delta=delta)
    assert not guest.delta
    waiting = await waiting_watch(manager)
    event = {"type": "channel_changed", "channelId": "shared"}
    guest.link.incoming({**event, "page": {"messages": [{"text": "never"}]}, "previousCursor": "a" * 32})
    result = await asyncio.wait_for(waiting, 1)
    assert result["notice"] == {**event, "route": ROUTE, "generation": guest.generation}
    cancelled = await waiting_watch(manager)
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    assert not manager._watchers
