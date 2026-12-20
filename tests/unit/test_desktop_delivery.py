"""Local owner delivery with real encrypted storage and a controllable, network-free link."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from src.gateway.desktop_workspaces import DesktopWorkspaces, Guest, GuestError
from src.utils.state_dir import state_dir

ORIGIN = "http://127.0.0.1:12345"
ROUTE = "a" * 32
OTHER = "b" * 32
POST = {"op": "send", "channelId": "shared", "clientId": "local-1", "text": "private draft"}
DM = {**POST, "op": "dm_send", "clientId": "local-2", "memberId": "peer", "text": "private DM"}
RECORD = {
    "host": "fake-host",
    "account": "member",
    "key": "test-key",
    "cookie": "synthetic-cookie",
    "dm": True,
}


def receipt(request=POST, **changes):
    return {
        "message": {
            "mine": True,
            "id": "server-id",
            "clientId": request["clientId"],
            "text": request["text"],
            **changes,
        }
    }


class Link:
    """Block each send until the test supplies a receipt or interrupts it."""

    def __init__(self, guest, *, receipts=True, direct=False):
        self.serial = asyncio.Lock()
        self.sent = asyncio.Queue()
        self.direct = direct
        self.receipts = receipts
        self.paused = self.stopped = False
        guest.link = self
        capabilities = {"dm": 1, "live": 1}
        if receipts:
            capabilities["receipts"] = 1
        guest.paired(capabilities, guest.record["host"])
        guest.status("direct" if direct else "relay")

    async def exchange(self, request):
        if request["op"] == "channels":
            return {"channels": [{"id": "shared", "name": "Team"}]}
        if request["op"] == "members":
            return {
                "members": [
                    {"id": "me", "name": "Me", "mine": True},
                    {"id": "peer", "name": "Peer", "mine": False},
                ]
            }
        reply = asyncio.get_running_loop().create_future()
        self.sent.put_nowait((request, reply))
        return await reply

    async def next(self, expected=POST):
        request, reply = await asyncio.wait_for(self.sent.get(), timeout=2)
        assert request == ({**expected, "receipts": "1"} if self.receipts else expected)
        return reply

    def stop(self):
        self.stopped = True


async def paired(manager, route=ROUTE, *, receipts=True):
    guest = manager.guests[route] = Guest(manager, route, RECORD.copy())
    link = Link(guest, receipts=receipts)
    # Populate choices through the actual owner RPC response path.
    await guest.request({"op": "channels"})
    await guest.request({"op": "members", "channelId": "shared"})
    return guest, link


@pytest.fixture
async def workspace(tmp_path, monkeypatch):
    resumes = []
    # No network transport may start. Tests explicitly supply each Link.
    monkeypatch.setattr(Guest, "resume", lambda guest: resumes.append(guest.route))
    manager = DesktopWorkspaces(tmp_path, origin=ORIGIN)
    manager.active = ROUTE
    guest, link = await paired(manager)
    try:
        yield manager, guest, link, resumes
    finally:
        await manager.halt()


def action(manager, op, route=ROUTE, **fields):
    return manager.action({"action": op, "route": route, **fields})


async def drained(guest):
    await asyncio.wait_for(guest.delivery.task, timeout=2)
    assert not guest.delivery.inflight


async def test_local_commit_precedes_send_and_only_local_outbox_shows_text(workspace, tmp_path):
    manager, guest, link, _ = workspace
    version = manager.version
    local = await action(manager, "enqueue", request=POST)
    assert local["items"][0]["text"] == POST["text"] and link.sent.empty()
    restarted = DesktopWorkspaces(tmp_path, origin=ORIGIN)
    assert (await action(restarted, "outbox"))["items"] == local["items"]
    for view in (await action(manager, "list"), await action(manager, "watch", version=version)):
        assert POST["text"] not in str(view)
        assert view["workspaces"][0]["pending"] == 1
    reply = await link.next()
    assert (await action(manager, "enqueue", request=POST))["items"] == local["items"]
    for op in ("discard", "resend"):
        with pytest.raises(GuestError, match="^sending$"):
            await action(manager, op, clientId=POST["clientId"])
    reply.set_result(receipt())
    await drained(guest)
    assert link.sent.empty()
    assert not (await action(manager, "outbox"))["items"]
    assert not DesktopWorkspaces(tmp_path, origin=ORIGIN).guests[ROUTE].delivery.items


@pytest.mark.parametrize(
    "failure", [TimeoutError(), ConnectionError(), GuestError("offline"), GuestError("payment")]
)
async def test_lost_reply_restarts_in_order_with_the_original_ids(workspace, tmp_path, failure):
    manager, guest, link, resumes = workspace
    await action(manager, "enqueue", request=POST)
    await action(manager, "enqueue", request=DM)
    (await link.next()).set_exception(failure)
    await drained(guest)
    assert link.sent.empty()
    if isinstance(failure, OSError):
        assert link.stopped
    await manager.halt()
    restored = DesktopWorkspaces(tmp_path, origin=ORIGIN)
    resumes.clear()
    restored.resume()
    assert resumes == [ROUTE]
    again = restored.guests[ROUTE]
    assert [i["clientId"] for i in again.delivery.items] == ["local-1", "local-2"]
    try:
        direct = Link(again, direct=True)
        (await direct.next()).set_result(receipt())
        (await direct.next(DM)).set_result(receipt(DM))
        await drained(again)
        assert not (await action(restored, "outbox"))["items"]
    finally:
        await restored.halt()


@pytest.mark.parametrize(
    "change",
    [
        {"mine": False},
        {"mine": 1},
        {"id": ""},
        {"id": "  "},
        {"id": True},
        {"id": 42},
        {"id": "bad\nreceipt"},
        {"id": "x" * 129},
        {"clientId": "wrong"},
        {"text": "different"},
        {"missing": "clientId"},
        {"missing": "id"},
    ],
)
async def test_malformed_or_mismatched_receipts_require_review(workspace, tmp_path, change):
    manager, guest, link, _ = workspace
    await action(manager, "enqueue", request=POST)
    reply = receipt()
    if "missing" in change:
        reply["message"].pop(change["missing"])
    else:
        reply["message"].update(change)
    (await link.next()).set_result(reply)
    await drained(guest)
    restored = DesktopWorkspaces(tmp_path, origin=ORIGIN)
    (failed,) = restored.guests[ROUTE].delivery.items
    assert failed["failed"] and failed["text"] == POST["text"]
    assert not guest.delivery.pending and link.sent.empty()


@pytest.mark.parametrize("receipts", [False, True])
async def test_reviewed_rejection_waits_for_manual_retry_and_legacy_ack_is_accepted(
    workspace, receipts
):
    manager, guest, _, _ = workspace
    link = Link(guest, receipts=receipts)
    await action(manager, "enqueue", request=DM)
    (await link.next(DM)).set_exception(GuestError("forbidden"))
    await drained(guest)
    assert (await action(manager, "outbox"))["items"][0]["failed"]
    again = Link(guest, receipts=receipts)
    assert not guest.delivery.pending
    if not receipts:
        for req in ({"op": "delivered"}, {"op": "messages", "receipts": "1"}):
            with pytest.raises(GuestError, match="^forbidden$"):
                await guest.request(req)
    await action(manager, "resend", clientId=DM["clientId"])
    ack = receipt(DM)
    if not receipts:
        del ack["message"]["clientId"]
    (await again.next(DM)).set_result(ack)
    await drained(guest)
    assert not (await action(manager, "outbox"))["items"]


async def test_paused_link_waits_until_direct_upgrade_or_entitlement_recovery(workspace):
    manager, guest, link, _ = workspace
    link.paused = True
    guest.status("payment")
    await action(manager, "enqueue", request=DM)
    assert guest.delivery.pending and guest.delivery.task is None and link.sent.empty()
    guest.status("relay")
    await drained(guest)
    assert guest.delivery.pending and link.sent.empty()
    link.direct = True
    guest.status("direct")
    (await link.next(DM)).set_result(receipt(DM))
    await drained(guest)
    assert not guest.delivery.items


async def test_switch_cancels_inflight_then_drains_only_the_original_pairing(workspace):
    manager, first, link, resumes = workspace
    second, sibling = await paired(manager, OTHER)
    await action(manager, "enqueue", request=POST)
    pending = await link.next()
    resumes.clear()
    await action(manager, "open", OTHER)
    assert pending.cancelled()
    assert manager.active == OTHER and set(resumes) == {ROUTE, OTHER}
    with pytest.raises(GuestError, match="^offline$"):
        await action(manager, "outbox")
    assert not (await action(manager, "outbox", OTHER))["items"]
    other_message = {**POST, "text": "independent workspace"}
    await action(manager, "enqueue", OTHER, request=other_message)
    other_reply = await sibling.next(other_message)
    background = Link(first)
    (await background.next()).set_result(receipt())
    await drained(first)
    assert background.stopped and not sibling.stopped and not first.delivery.items
    assert (await action(manager, "outbox", OTHER))["items"][0]["text"] == other_message["text"]
    other_reply.set_result(receipt(other_message))
    await drained(second)
    assert not second.delivery.items and manager.active == OTHER


async def test_unauthorized_targets_and_logged_out_drafts_do_not_reach_transport(workspace):
    manager, guest, link, _ = workspace
    for request in (
        {**POST, "channelId": "unknown"},
        {**DM, "memberId": "me"},
        {**DM, "memberId": "missing"},
    ):
        with pytest.raises(GuestError, match="^forbidden$"):
            await action(manager, "enqueue", request=request)
    guest.dm = False
    with pytest.raises(GuestError, match="^forbidden$"):
        await action(manager, "enqueue", request=DM)
    guest.status("offline")
    await action(manager, "enqueue", request=POST)
    guest.status("login")
    for op in ("enqueue", "outbox", "resend", "discard"):
        with pytest.raises(GuestError, match="^offline$"):
            await action(manager, op, request=POST, clientId=POST["clientId"])
    assert link.sent.empty() and guest.delivery.pending


@pytest.mark.parametrize("reason", ["revoked", "expired", "denied"])
async def test_terminal_rejection_erases_private_outbox_before_forgetting_record(
    workspace, reason, monkeypatch
):
    manager, guest, link, _ = workspace
    guest.status("offline")
    await action(manager, "enqueue", request=POST)

    @asynccontextmanager
    async def rejected(_cookie):
        raise GuestError(reason)
        yield

    monkeypatch.setattr(manager, "client", rejected)
    await asyncio.wait_for(guest.run(), timeout=2)
    assert guest.state == reason and not guest.record and not guest.delivery.items
    assert not manager.outbox.snapshot(ROUTE, RECORD)["items"]
    assert link.sent.empty()


async def test_failed_first_write_never_sends_and_failed_ack_checkpoint_retains_id(
    workspace, tmp_path, monkeypatch
):
    manager, guest, link, _ = workspace
    original = os.replace

    def fail_outbox_write(source, target):
        if Path(target).name.startswith("outbox-"):
            raise OSError("simulated write failure")
        original(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_outbox_write)
        with pytest.raises(GuestError, match="^storage$"):
            await action(manager, "enqueue", request=POST)
    assert link.sent.empty() and guest.delivery.task is None
    await action(manager, "enqueue", request=POST)
    reply = await link.next()
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_outbox_write)
        reply.set_result(receipt())
        await drained(guest)
    assert guest.delivery.error
    restored = DesktopWorkspaces(tmp_path, origin=ORIGIN)
    assert restored.guests[ROUTE].delivery.items[0]["clientId"] == POST["clientId"]
    assert not link.stopped


async def test_corrupted_file_preserves_pairing_but_prevents_blind_replay(workspace, tmp_path):
    manager, guest, link, _ = workspace
    guest.status("offline")
    await action(manager, "enqueue", request=POST)
    file = next((state_dir(tmp_path) / "desktop-workspaces").glob("outbox-*.bin"))
    file.write_bytes(b"unreadable")
    restarted = DesktopWorkspaces(tmp_path, origin=ORIGIN)
    state = restarted.view()["workspaces"][0]
    assert state["paired"] and state["storageError"] and not state["pending"]
    for op in ("enqueue", "outbox"):
        with pytest.raises(GuestError, match="^storage$"):
            await action(restarted, op, request=DM)
    assert file.read_bytes() == b"unreadable" and link.sent.empty()


@pytest.mark.parametrize(
    "bad", [{"id": True}, {"id": "xx\n"}, {"id": ""}, {"clientId": "different"}]
)
async def test_legacy_receipts_still_require_a_valid_id_and_no_conflicting_client_id(
    workspace, bad
):
    manager, guest, _, _ = workspace
    link = Link(guest, receipts=False)
    await action(manager, "enqueue", request=POST)
    ack = receipt()
    del ack["message"]["clientId"]
    ack["message"].update(bad)
    (await link.next()).set_result(ack)
    await drained(guest)
    (item,) = (await action(manager, "outbox"))["items"]
    assert item["failed"] is True and item["clientId"] == POST["clientId"]


async def test_manual_discard_only_affects_review_item_while_next_private_send_is_pending(
    workspace,
):
    manager, guest, link, _ = workspace
    await action(manager, "enqueue", request=POST)
    await action(manager, "enqueue", request=DM)
    (await link.next()).set_result(None)
    dm = await link.next(DM)
    waiting, sending = (await action(manager, "outbox"))["items"]
    assert waiting["failed"] and sending["clientId"] == DM["clientId"]
    result = await action(manager, "discard", clientId=POST["clientId"])
    assert result["items"] == [sending] and not dm.done()
    dm.set_result(receipt(DM))
    await drained(guest)
    assert not guest.delivery.items
