"""Exercise offline delivery and receipts with two real loopback desktop guests.

Set ACCOUNT_SOURCE to the account checkout and include its Python dependencies
on PYTHONPATH. From the desktop project, run:
    .venv/bin/python -B scripts/check-desktop-delivery.py

The account signup fixture provides a temporary database, mailbox, relay and
Home. Neither the fixture nor either guest can use a non-loopback socket.
"""

from __future__ import annotations

import asyncio
import json
import os
import runpy
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[1]
ACCOUNT = Path(os.environ["ACCOUNT_SOURCE"]).resolve(strict=True)


def local_only(event, args):
    if event in {"socket.bind", "socket.connect", "socket.sendto", "socket.getaddrinfo"}:
        address = args[0] if event == "socket.getaddrinfo" else args[1]
        host = address[0] if isinstance(address, tuple) else address
        if host not in {"127.0.0.1", "::1", None}:
            raise RuntimeError("The delivery test accepts only local sockets")


def params(url):
    link = urlsplit(url)
    return {"route": link.path.split("/")[-1], "invite": parse_qs(link.fragment)["invite"][0]}


@asynccontextmanager
async def fixture():
    # Run the same audit hook inside the fixture process before importing its dependencies.
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-B",
        str(SCRIPT),
        "--fixture",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )

    async def host(command=None):
        if command:
            proc.stdin.write((command + "\n").encode())
            await proc.stdin.drain()
        raw = await asyncio.wait_for(proc.stdout.readline(), 20)
        if not raw:
            raise RuntimeError("The local signup fixture exited unexpectedly")
        result = json.loads(raw)
        if isinstance(result, dict) and "error" in result:
            raise RuntimeError(
                "Update the local account fixture to support pause_home and restart_home"
            )
        return result

    try:
        yield host, await host()
    finally:
        if proc.returncode is None:
            proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), 12)
            except TimeoutError:
                proc.kill()
                await proc.wait()
        assert proc.returncode == 0


async def state(manager, route, expected):
    guest = manager.guests[route]
    async with asyncio.timeout(25):
        while guest.state != expected:
            if guest.state not in {"relay", "connecting", "direct", "offline"}:
                raise AssertionError(f"Guest unexpectedly entered {guest.state}")
            await asyncio.sleep(0.05)
    return guest


async def request(manager, room, op=None, **fields):
    payload = {**room, **fields}
    if op:
        payload["op"] = op
    reply = await manager.action(
        {
            "action": "request",
            "route": manager.active,
            "request": payload,
        }
    )
    return reply["result"]


async def queued(manager):
    return (await manager.action({"action": "outbox", "route": manager.active}))["items"]


async def enqueue(manager, payload):
    result = await manager.action(
        {
            "action": "enqueue",
            "route": manager.active,
            "request": payload,
        }
    )
    matches = [item for item in result["items"] if item["clientId"] == payload["clientId"]]
    assert len(matches) == 1
    assert all(matches[0][key] == value for key, value in payload.items())


async def rejected(manager, payload, error):
    from src.gateway.desktop_link import GuestError

    try:
        await enqueue(manager, payload)
    except GuestError as exc:
        assert str(exc) == error
    else:
        raise AssertionError(f"Expected outbox rejection: {error}")


def check_storage(directory, items):
    files = list(directory.rglob("outbox-*.bin"))
    assert len(files) == 1 and files[0].stat().st_size > 0
    for path in directory.rglob("*"):
        if not path.is_file():
            continue
        blob = path.read_bytes()
        for row in items:
            assert row["text"].encode() not in blob
            assert json.dumps(row["text"]).encode() not in blob
            assert row["clientId"].encode() not in blob


def message(page, payload):
    matches = [row for row in page["messages"] if row["text"] == payload["text"]]
    assert len(matches) == 1
    return matches[0]


async def page(manager, room):
    op = "dm_messages" if "memberId" in room else "messages"
    return await request(manager, room, op, cursor="", receipts="1")


async def counts(manager, room, expected):
    snapshot = await page(manager, room)
    for payload, delivered, read in expected:
        row = message(snapshot, payload)
        assert row["mine"] and row["clientId"] == payload["clientId"]
        assert snapshot["receipts"][row["id"]] == {"delivered": delivered, "read": read}


async def confirm(manager, room, op, row, first=None):
    if "memberId" in room:
        op = "dm_" + op
    extra = {"firstMessageId": first["id"]} if first else {}
    result = await request(manager, room, op, messageId=row["id"], **extra)
    assert result["ok"] is True


async def live_receipt(sender, receiver, source, target, op, row):
    """The sender learns of the count change without polling or a new message."""
    before = await page(sender, source)
    watching = asyncio.create_task(sender.action({"action": "watch", "version": sender.version}))
    await asyncio.sleep(0)
    try:
        await confirm(receiver, target, op, row)
        notice = (await asyncio.wait_for(watching, 6))["notice"]
    finally:
        if not watching.done():
            watching.cancel()
            await asyncio.gather(watching, return_exceptions=True)
    assert notice["route"] == sender.active
    assert notice["generation"] == sender.guests[sender.active].generation
    assert notice["type"] == ("dm_changed" if "memberId" in source else "channel_changed")
    assert all(notice[k] == value for k, value in source.items())
    assert notice["previousCursor"] == before["cursor"]
    delta = notice["page"]
    assert delta["cursor"] != before["cursor"] and delta["delta"] and not delta["messages"]
    assert delta["receipts"] == {row["id"]: {"delivered": 1, "read": int(op == "read")}}


async def self_id(manager, room):
    channels = await request(manager, {}, "channels")
    assert [row["id"] for row in channels["channels"]] == [room["channelId"]]
    members = (await request(manager, room, "members"))["members"]
    return next(row["id"] for row in members if row["mine"])


async def test(work):
    import aioice.ice
    from src.gateway.desktop_workspaces import DesktopWorkspaces

    aioice.ice.get_host_addresses = lambda **kwargs: ["127.0.0.1"]
    async with fixture() as (host, cfg):
        managers = []

        def desktop(name):
            directory = work / name
            directory.mkdir(exist_ok=True)
            client = DesktopWorkspaces(str(directory), origin=cfg["origin"])
            managers.append(client)
            return client

        try:
            a, b = desktop("first"), desktop("second")
            await a.action(
                {
                    "action": "login",
                    "email": cfg["existing"],
                    "password": cfg["password"],
                    **params(cfg["url"]),
                }
            )
            route = a.active
            first = await state(a, route, "direct")
            signup = {"email": cfg["new"], **params(await host("invite"))}
            challenge = await b.action({"action": "code", **signup})
            await b.action(
                {
                    "action": "register",
                    **signup,
                    **challenge,
                    "code": await host("mail"),
                    "password": cfg["newPassword"],
                    "agree": True,
                }
            )
            second = await state(b, route, "direct")
            assert a.active == b.active and first.dm and second.dm
            peers = await host("peers")
            assert len(peers) == 2 and all(peer["direct"] for peer in peers)
            channel = {"channelId": cfg["channel"]}
            mine, theirs = await asyncio.gather(self_id(a, channel), self_id(b, channel))
            assert mine != theirs
            outgoing = {**channel, "memberId": theirs}
            incoming = {**channel, "memberId": mine}
            print("PASS two distinct verified members connected via WebRTC", flush=True)

            retry = {**channel, "op": "send", "text": "保留原消息编号", "clientId": "retry_01"}
            # Simulate a previous attempt committed by Home but not acknowledged locally.
            original = (await request(a, retry))["message"]
            later = {
                **channel,
                "op": "send",
                "text": "断线时发来的频道消息",
                "clientId": "offline_02",
            }
            direct = {**outgoing, "op": "dm_send", "text": "只该送到私聊", "clientId": "private_03"}
            reverse = {**channel, "op": "send", "text": "第二台离线排队", "clientId": "reverse_04"}
            assert await host("pause_home") is True
            await asyncio.gather(state(a, route, "offline"), state(b, route, "offline"))
            assert not await host("peers")
            assert first.link is None and second.link is None
            print("PASS Home stopped and both real connections went offline", flush=True)
            for payload in (retry, later, direct, direct):
                await enqueue(a, payload)
            await enqueue(b, reverse)
            await rejected(a, {**direct, "text": "重复编号不能换内容"}, "conflict")
            await rejected(a, {**direct, "memberId": mine, "clientId": "self"}, "forbidden")
            pending = await queued(a)
            assert [item["clientId"] for item in pending] == [
                row["clientId"] for row in (retry, later, direct)
            ]
            assert len(await queued(b)) == 1
            assert await host("messages") == ["欢迎加入", retry["text"]]
            assert direct["text"] not in json.dumps(a.view(), ensure_ascii=False)
            # The background workspace must be able to drain without being selected again.
            await a.action({"action": "local"})
            await asyncio.gather(a.halt(), b.halt())
            check_storage(work / "first", pending)
            check_storage(work / "second", [reverse])
            a, b = desktop("first"), desktop("second")
            assert not a.active and b.active == route
            assert a.guests[route].delivery.items == pending
            assert (await queued(b))[0]["clientId"] == reverse["clientId"]
            a.resume()
            b.resume()
            await asyncio.gather(state(a, route, "offline"), state(b, route, "offline"))
            assert a.guests[route].delivery.items == pending
            print(
                "PASS both encrypted outboxes survived a restart while Home was offline", flush=True
            )

            assert await host("restart_home") == 2
            await state(b, route, "direct")
            async with asyncio.timeout(25):
                while a.guests[route].delivery.items or await queued(b):
                    await asyncio.sleep(0.05)
            assert not a.active
            texts = await host("messages")
            assert len(texts) == 4 and all(
                texts.count(row["text"]) == 1 for row in (retry, later, reverse)
            )
            assert direct["text"] not in texts
            # Observe the recipient's history before switching the sender back to the workspace.
            received = await request(b, channel, "messages")
            assert message(received, retry)["id"] == original["id"]
            assert message(received, later)["mine"] is False
            assert message(await request(b, incoming, "dm_messages"), direct)["mine"] is False
            print(
                "PASS background replay delivered channel and DM once with the original ID",
                flush=True,
            )

            await a.action({"action": "open", "route": route})
            first = await state(a, route, "direct")
            assert not await queued(a)
            assert first.receipts and b.guests[route].receipts
            before = [(retry, 0, 0), (later, 0, 0)]
            await counts(a, channel, before)
            await counts(a, outgoing, [(direct, 0, 0)])
            await counts(b, channel, [(reverse, 0, 0)])
            received = await page(b, channel)
            dm = await page(b, incoming)
            old, new, private = (
                message(received, retry),
                message(received, later),
                message(dm, direct),
            )
            for row, snapshot in [(old, received), (new, received), (private, dm)]:
                assert not row["mine"] and "clientId" not in row
                assert row["id"] not in snapshot.get("receipts", {})

            # Fetching history alone does not acknowledge any displayed message.
            await counts(a, channel, before)
            await live_receipt(a, b, channel, channel, "delivered", new)
            await confirm(b, channel, "delivered", new)
            await counts(a, channel, [(retry, 0, 0), (later, 1, 0)])
            await confirm(b, channel, "delivered", new, first=old)
            await counts(a, channel, [(retry, 1, 0), (later, 1, 0)])
            await live_receipt(a, b, channel, channel, "read", old)
            await counts(a, channel, [(retry, 1, 1), (later, 1, 0)])
            await confirm(b, channel, "read", new)
            await confirm(b, channel, "read", new)
            await confirm(b, channel, "delivered", old)
            after = [(retry, 1, 1), (later, 1, 1)]
            await counts(a, channel, after)
            await counts(a, outgoing, [(direct, 0, 0)])
            print("PASS exact IDs, inclusive ranges and idempotent channel receipts", flush=True)

            await live_receipt(a, b, outgoing, incoming, "delivered", private)
            await counts(a, outgoing, [(direct, 1, 0)])
            await live_receipt(a, b, outgoing, incoming, "read", private)
            await counts(a, outgoing, [(direct, 1, 1)])
            await counts(b, channel, [(reverse, 0, 0)])
            print("PASS receipt-only live channel and DM pushes without polling", flush=True)
            await confirm(a, channel, "read", message(await page(a, channel), reverse))
            await counts(b, channel, [(reverse, 1, 1)])
            assert (await request(a, retry))["message"]["id"] == old["id"]
            assert (await request(a, direct))["message"]["id"] == private["id"]
            assert await host("messages") == texts
            print(
                "PASS private receipts, read implies delivered, replay preserved message IDs",
                flush=True,
            )

            assert await host("pause_home") is True
            await asyncio.gather(state(a, route, "offline"), state(b, route, "offline"))
            assert await host("restart_home") == 2
            await asyncio.gather(state(a, route, "direct"), state(b, route, "direct"))
            await counts(a, channel, after)
            await counts(a, outgoing, [(direct, 1, 1)])
            await counts(b, channel, [(reverse, 1, 1)])
            assert await host("messages") == texts
            print("PASS receipt counts persisted across another Home restart", flush=True)
        finally:
            for manager in managers:
                await manager.halt()


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable Python assertions to run this check")
    sys.dont_write_bytecode = True
    sys.addaudithook(local_only)
    sys.path.insert(0, str(ROOT))
    os.environ.update(
        ACCOUNT_SOURCE=str(ACCOUNT),
        VORTOONE_SOURCE=str(ROOT),
        VORTOONE_STATE_DIR_MIGRATION="off",
        VORTOONE_STUN_URL="",
    )
    if sys.argv[1:] == ["--fixture"]:
        path = ACCOUNT / "scripts/check-signup-local.py"
        sys.argv = [str(path), "--serve"]
        runpy.run_path(str(path), run_name="__main__")
    else:
        base = Path.cwd()
        with TemporaryDirectory(prefix="desktop-delivery-") as tmp:
            os.environ.update(HOME=tmp, TMPDIR=tmp)
            os.chdir(tmp)
            try:
                asyncio.run(test(Path(tmp)))
            finally:
                os.chdir(base)
