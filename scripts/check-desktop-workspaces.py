"""Run against a temporary Home and local account fixture. No external accounts or mail.

Set ACCOUNT_SOURCE to the account checkout and include its dependencies on PYTHONPATH.
Run from the VortoOne repository using the desktop Python environment.
"""

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse, parse_qs

root = str(Path(__file__).resolve().parents[1])
sys.path.insert(0, root)
os.environ["VORTOONE_SOURCE"] = root
os.environ["VORTOONE_STATE_DIR_MIGRATION"] = "off"
from src.gateway.desktop_workspaces import DesktopWorkspaces


async def main():
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-B",
        os.environ["ACCOUNT_SOURCE"] + "/scripts/check-signup-local.py",
        "--serve",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )

    async def host(action=None):
        if action:
            proc.stdin.write((action + "\n").encode())
        line = await asyncio.wait_for(proc.stdout.readline(), timeout=15)
        return json.loads(line)

    def params(url):
        path = urlparse(url)
        return dict(route=path.path.rsplit("/", 1)[1], invite=parse_qs(path.fragment)["invite"][0])

    async def direct(manager):
        g = manager.guests[manager.active]
        for n in range(135):
            if g.state == "direct":
                return g
            if g.state not in ("relay", "offline", "connecting"):
                raise RuntimeError(g.state)
            await asyncio.sleep(0.1)
        raise RuntimeError("not direct: " + g.state)

    async def push(manager, sender, request, snapshot, kind):
        version = manager.version
        watching = asyncio.create_task(manager.action({"action": "watch", "version": version}))
        await asyncio.sleep(0)
        sent = await sender.request(request)
        result = await asyncio.wait_for(watching, 5)
        notice = result["notice"]
        assert notice["type"] == kind and notice["route"] == manager.active
        assert notice["generation"] == manager.guests[manager.active].generation
        assert notice["channelId"] == request["channelId"]
        assert notice["previousCursor"] == snapshot["cursor"]
        page = notice["page"]
        assert page["delta"] and page["cursor"] != snapshot["cursor"]
        assert [m["id"] for m in page["messages"]] == [sent["message"]["id"]]
        assert page["messages"][0]["text"] == request["text"]
        assert "notice" not in await manager.action({"action": "watch", "version": version})
        return notice

    with tempfile.TemporaryDirectory() as work:
        guests = []
        try:
            cfg = await host()

            def guest(n):
                path = Path(work) / str(n)
                path.mkdir(exist_ok=True)
                manager = DesktopWorkspaces(str(path), origin=cfg["origin"])
                guests.append(manager)
                return manager

            a = guest(1)
            await a.action(
                dict(
                    action="login",
                    email=cfg["existing"],
                    password=cfg["password"],
                    **params(cfg["url"]),
                )
            )
            first = await direct(a)
            print("PASS local account login and native WebRTC", flush=True)
            channel = cfg["channel"]
            req = dict(op="messages", channelId=channel)
            assert len((await first.request(dict(op="channels")))["channels"]) == 1
            assert (await first.request(req))["messages"][0]["text"] == "欢迎加入"
            await first.request(
                dict(op="send", channelId=channel, text="来自客户端", clientId="mac1")
            )
            assert (await host("messages"))[-1] == "来自客户端"
            print("PASS native channel history, host received, hidden channel excluded", flush=True)
            await a.halt()
            a = guest(1)
            a.resume()
            first = await direct(a)
            assert (await first.request(req))["messages"][-1]["text"] == "来自客户端"
            print("PASS encrypted pairing restored across guest restart", flush=True)
            b = guest(2)
            join = dict(email=cfg["new"], **params(await host("invite")))
            challenge = await b.action(dict(action="code", **join))
            code = await host("mail")
            await b.action(
                dict(
                    action="register",
                    password=cfg["newPassword"],
                    **join,
                    code=code,
                    agree=True,
                    **challenge,
                )
            )
            second = await direct(b)
            print("PASS invite-only registration and second native client direct", flush=True)
            assert first.delta and second.delta
            snapshot = await first.request(dict(req, cursor=""))
            assert not snapshot["delta"]
            notice = await push(
                a, second, dict(op="send", channelId=channel, text="来自第二个客户端", clientId="win1"),
                snapshot, "channel_changed",
            )
            idle = await first.request(dict(req, cursor=notice["page"]["cursor"]))
            assert idle["delta"] and not idle["messages"]
            print("PASS direct incremental channel push and empty idle read", flush=True)
            assert first.dm and second.dm

            async def ids(g):
                return (await g.request(dict(op="members", channelId=channel)))["members"]

            left, right = await ids(first), await ids(second)
            myid = next(i["id"] for i in left if i["mine"])
            theirid = next(i["id"] for i in right if i["mine"])
            convo = dict(channelId=channel, memberId=theirid)
            other = dict(channelId=channel, memberId=myid)
            snapshot = await first.request(dict(op="dm_messages", cursor="", **convo))
            assert not snapshot["delta"]
            notice = await push(
                a, second, dict(op="dm_send", text="只给你看", clientId="private1", **other),
                snapshot, "dm_changed",
            )
            assert notice["memberId"] == theirid
            stale = notice["page"]["cursor"]
            generation = first.generation
            assert "只给你看" not in await host("messages")
            print("PASS live DM to other member, not in channel", flush=True)
            link = first.link
            await link.ws.close(code=1011)
            await asyncio.sleep(0.3)
            assert (await direct(a)).link is not link
            assert first.generation and generation != first.generation
            restored = await first.request(dict(op="dm_messages", cursor=stale, **convo))
            assert not restored["delta"] and restored["messages"][-1]["text"] == "只给你看"
            print("PASS link failure reconnect restores DM snapshot", flush=True)
            await host("revoke")
            await asyncio.sleep(0.8)
            print("revoke states", first.state, second.state, flush=True)
            assert first.state == second.state == "revoked"
        finally:
            for manager in guests:
                await manager.halt()
            if proc.returncode is None:
                await host("stop")
                await asyncio.wait_for(proc.wait(), 12)


asyncio.run(main())
