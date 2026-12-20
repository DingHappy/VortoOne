"""Hermetic 5-workspace × 10-person desktop traffic rehearsal, Python 3.12+.

Run with the desktop virtualenv, psutil and the account dependencies on PYTHONPATH:
  ACCOUNT_SOURCE=../account .venv/bin/python -B scripts/check-desktop-capacity.py --protocol legacy
  ACCOUNT_SOURCE=../account .venv/bin/python -B scripts/check-desktop-capacity.py --protocol delta

Each mode uses a fresh relay process, local synthetic SQLite sessions and simulated paid
entitlements. No external host, STUN, production database or payment configuration.
The 5 Homes and 50 native guests share the driving process. No WAN, TLS, nginx, browser,
or CPU/memory limit is simulated. --egress-mbps serializes outgoing WebSocket frames.
WebSocket payload bytes exclude HTTP and link overhead.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import math
import multiprocessing
import os
import secrets
import socket
import sqlite3
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from uuid import uuid4

HOMES, PEOPLE, HISTORY = 5, 10, 50
TEXT = ("项目进展顺利今天可以开始联调稍后反馈结果" * 3)[:50]
NOW = time.perf_counter


def loopback(event, args):
    if event in {"socket.bind", "socket.connect", "socket.sendto", "socket.getaddrinfo"}:
        addr = args[0] if event == "socket.getaddrinfo" else args[1]
        host = addr[0] if isinstance(addr, tuple) else addr
        if host not in ("127.0.0.1", "::1", None):
            raise RuntimeError("Only loopback sockets are permitted")


sys.addaudithook(loopback)
sys.dont_write_bytecode = True


def summary(samples):
    if not samples:
        return {"n": 0}
    ordered = sorted(samples)
    return {
        "n": len(ordered),
        **{
            k: round(ordered[math.ceil(p * len(ordered)) - 1], 2)
            for k, p in (("p50", 0.5), ("p95", 0.95), ("max", 1))
        },
    }


def report(**data):
    print(json.dumps(data, ensure_ascii=False), flush=True)


async def until(test, seconds=12):
    async with asyncio.timeout(seconds):
        while not test():
            await asyncio.sleep(0.01)


def setup_accounts(path, cookies):
    from account.connect_service import account_reader
    from sqlalchemy import create_engine

    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE users(id TEXT PRIMARY KEY, email TEXT, status TEXT, email_verified_at TEXT);
        CREATE TABLE web_sessions(token_hash TEXT PRIMARY KEY, user_id TEXT, revoked_at TEXT, expires_at TEXT);
        """)
        for i, cookie in enumerate(cookies):
            db.execute(
                "INSERT INTO users VALUES (?, ?, 'active', '2020-01-01')",
                (str(i), f"user{i}@example.test"),
            )
            db.execute(
                "INSERT INTO web_sessions VALUES (?, ?, NULL, '2099-01-01')",
                (hashlib.sha256(cookie.encode()).hexdigest(), str(i)),
            )
    engine = create_engine(
        f"sqlite:///{path}",
        pool_pre_ping=True,
        pool_size=3,
        max_overflow=2,
        pool_timeout=4,
        hide_parameters=True,
    )
    return account_reader(engine)


async def serve(pipe, cookies, tokens, egress):
    import uvicorn
    from account import official_relay as relay
    from account import relay_billing
    from account.connect_service import with_ui

    hosts, counters = [], Counter()
    real_init = relay._Peer.__init__
    real_close = relay._Peer.close
    offset = 0
    relay.monotonic = lambda: time.monotonic() + offset

    def init(peer, *, home=False, **kwargs):
        real_init(peer, home=home, **kwargs)
        if home:
            hosts.append(peer)

    def close(peer, code):
        if not peer.closed.is_set():
            counters[f"close_{code}"] += 1
        real_close(peer, code)

    def paid(_ticket):
        counters["billing"] += 1
        time.sleep(0.04)
        return {
            "active": True,
            "available": True,
            "pending": False,
            "checkout_enabled": False,
            "expires_at": int(time.time()) + 3600,
        }

    relay._Peer.__init__ = init
    relay._Peer.close = close
    relay_billing._post = paid
    plan = relay_billing.RelayBilling(secrets.token_hex(32), gate=True, server_gate=True)
    db = Path("relay.db")
    assert relay.MAX_ACTIVE_RELAYS >= PEOPLE
    registry = relay._Registry(db)
    routes = [registry.register(f"owner{i}", token) for i, token in enumerate(tokens)]
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
    lookup = setup_accounts(Path.cwd() / "sessions.db", cookies)
    app = with_ui(relay.create_app(db, lookup, origin, billing=plan), lookup)
    samples = Counter()
    next_frame = 0.0

    async def measured(scope, receive, send):
        if scope["type"] != "websocket":
            return await app(scope, receive, send)
        side = "to_home" if scope["path"].endswith("/home") else "to_guest"

        async def emit(msg):
            nonlocal next_frame
            if msg["type"] != "websocket.send":
                return await send(msg)
            n = len(msg.get("bytes") or msg["text"].encode())
            if egress:
                next_frame = max(NOW(), next_frame) + n * 8 / (egress * 1_000_000)
                await asyncio.sleep(max(0.0, next_frame - NOW()))
            await send(msg)
            counters[side] += n
            samples[int(NOW())] += n

        async def inbound():
            msg = await receive()
            if msg["type"] == "websocket.receive":
                counters["ws_in_bytes"] += len(msg.get("bytes") or msg["text"].encode())
            return msg

        await app(scope, inbound, emit)

    server = uvicorn.Server(
        uvicorn.Config(
            measured,
            host="127.0.0.1",
            port=0,
            log_level="error",
            access_log=False,
            ws_per_message_deflate=False,
            ws_max_size=320 * 1024,
            proxy_headers=False,
        )
    )
    running = asyncio.create_task(server.serve(sockets=[sock]))
    await until(lambda: server.started)
    pipe.send((origin, routes, hasattr(app.state, "relay_load")))
    try:
        while True:
            cmd = await asyncio.to_thread(pipe.recv)
            if cmd == "exit":
                break
            if cmd == "advance":
                offset += relay.RELAY_GRACE + 1
            if cmd == "start":
                samples.clear()
                counters.clear()
            live = [h for h in hosts if not h.closed.is_set()]
            peers = [p for h in live for p in h.clients.values() if not p.closed.is_set()]
            usage = getattr(app.state, "usage", None)
            totals = Counter()
            if usage is not None:
                for route in routes:
                    snapshot = usage.snapshot(route)
                    if asyncio.iscoroutine(snapshot):
                        snapshot = await snapshot
                    for k in ("attempts", "successes", "in_bytes", "out_bytes"):
                        totals[k] += snapshot[k]
            pipe.send(
                dict(
                    counters,
                    usage=dict(totals),
                    ws_bytes=counters["to_home"] + counters["to_guest"],
                    peak_sec_bytes=max(samples.values(), default=0),
                    hosts=len(live),
                    clients=len(peers),
                    direct=sum(p.direct for p in peers),
                    leases=sum(p.relay_until > relay.monotonic() for p in peers),
                    transport_known=sum(p.direct or p.relay_after < math.inf for p in peers),
                )
            )
    finally:
        server.should_exit = True
        await running
        sock.close()


def server_main(pipe, cookies, tokens, egress):
    asyncio.run(serve(pipe, cookies, tokens, egress))


class Meter:
    def __init__(self, proc):
        self.proc = proc
        self.peaks = []
        self.rss = 0
        self.begin = self.last = self.cpu()

    def cpu(self):
        use = self.proc.cpu_times()
        return NOW(), use.user + use.system

    def sample(self):
        self.rss = max(self.rss, self.proc.memory_info().rss)
        now, spent = self.cpu()
        if now - self.last[0] >= 0.95:
            self.peaks.append((spent - self.last[1]) / (now - self.last[0]))
            self.last = now, spent

    def result(self):
        self.sample()
        end, spent = self.cpu()
        return {
            "peak_mib": round(self.rss / 1048576, 1),
            "cpu_average_cores": round((spent - self.begin[1]) / (end - self.begin[0]), 3),
            "cpu_peak_1s_cores": round(max(self.peaks, default=0), 3),
        }


async def exercise(pipe, pid, cookies, tokens, mode, args):
    import aiohttp
    import aioice.ice
    import psutil

    from src.agents.principal import MEMBER, OWNER, Principal
    from src.gateway import desktop_workspaces as clients
    from src.gateway import official_relay
    from src.gateway.relay_pairing import new_key
    from src.utils.ids import workspace_owner_id
    from src.workflow.members.channels import TeamChannels

    aioice.ice.get_host_addresses = lambda **kw: ["127.0.0.1"]
    origin, routes, health_route = await asyncio.wait_for(asyncio.to_thread(pipe.recv), timeout=20)
    hosts, people, tasks = [], [], []
    observed, sent, messages = {}, {}, {}
    timing = {
        k: []
        for k in (
            "send",
            "delivery",
            "other_members",
            "page",
            "read",
            "identity",
            "health",
            "page_health",
        )
    }
    count = Counter(offline_transitions=0, http_errors=0, push=0, refresh=0, rtc_payload_bytes=0)
    acknowledged = set()
    meters = {"relay": Meter(psutil.Process(pid)), "driver": Meter(psutil.Process())}
    started = False

    async def relay_stats(cmd="stats"):
        pipe.send(cmd)
        return await asyncio.wait_for(asyncio.to_thread(pipe.recv), timeout=6)

    async def sample():
        while True:
            for meter in meters.values():
                meter.sample()
            await asyncio.sleep(0.2)

    class Client(clients.DesktopWorkspaces):
        def __init__(self, index, channel):
            self.origin, self.tls = origin, None
            self.index, self.channel = index, channel
            self.direct = mode == "direct" or mode == "mixed" and index % 2 == 0
            self.events = asyncio.Queue()
            self.cursor = ""
            self.latest = ""
            self.guest = None

        def save(self):
            pass

        def changed(self, notice=None):
            if not started:
                return
            if self.guest.state not in {"relay", "direct"}:
                count["offline_transitions"] += 1
            elif notice is not None:
                assert notice["route"] == self.guest.route
                assert notice["generation"] == self.guest.generation
                assert notice["type"] == "channel_changed" and notice["channelId"] == self.channel
                self.events.put_nowait(notice)
            elif not hasattr(self.guest, "generation"):
                # The previous release provided only a single change signal per guest.
                self.events.put_nowait({})

        async def rpc(self, kind, op, **fields):
            start = NOW()
            data = await self.guest.request(dict(op=op, channelId=self.channel, **fields))
            if started:
                timing[kind].append((NOW() - start) * 1000)
            return data

        async def page(self, cursor=""):
            extra = {"cursor": cursor} if args.protocol == "delta" else {}
            if args.receipts:
                extra["receipts"] = "1"
            return await self.rpc("page", "messages", **extra)

        def apply(self, page):
            if args.protocol == "delta":
                self.cursor = page["cursor"]
                assert len(self.cursor) == 32
            if args.receipts:
                for mid, receipt in page["receipts"].items():
                    assert 0 <= receipt["read"] <= receipt["delivered"] < PEOPLE
                    if receipt["read"] == PEOPLE - 1:
                        acknowledged.add((self.index, mid))
            for message in page["messages"]:
                text = message["text"]
                if text not in sent:
                    continue
                author, when = sent[text]
                assert self.index // PEOPLE == author // PEOPLE, "cross-workspace delivery"
                key = self.index, text
                if key in observed:
                    assert observed[key] == message["id"]
                    continue
                observed[key] = message["id"]
                elapsed = (NOW() - when) * 1000
                timing["delivery"].append(elapsed)
                if self.index != author:
                    timing["other_members"].append(elapsed)
            if page["messages"]:
                self.latest = page["messages"][-1]["id"]

        async def watch(self):
            while True:
                batch = [await self.events.get()]
                while not self.events.empty():
                    batch.append(self.events.get_nowait())
                previous = self.latest
                for event in batch:
                    if (
                        args.protocol == "delta"
                        and event.get("previousCursor") == self.cursor
                        and event.get("page", {}).get("delta") is True
                    ):
                        self.apply(event["page"])
                        count["push" if event["page"]["messages"] else "receipt_events"] += 1
                    else:
                        count["refresh"] += 1
                        self.apply(await self.page(self.cursor if not event.get("page") else ""))
                        break
                if self.latest != previous:
                    await self.rpc("read", "read", messageId=self.latest)

    original_connection = clients.Connection

    class ObservedConnection(original_connection):
        def fragment(self, chunk):
            if started:
                count["rtc_payload_bytes"] += len(chunk.encode())
            super().fragment(chunk)

        async def try_direct(self):
            if self.guest.manager.direct:
                await super().try_direct()

    clients.Connection = ObservedConnection
    direct_count = {"relay": 0, "mixed": 25, "direct": 50}[mode]

    async def setup(i):
        root = str(Path.cwd() / f"home{i}")
        Path(root).mkdir()
        owner = Principal(OWNER, workspace_owner_id(root), root)
        channels = TeamChannels(root, owner.id)
        cid = channels.create(owner, "测试频道", "", "private", [], [])["id"]
        host = official_relay.RelayHome(root)
        hosts.append(host)
        host.origin = origin
        host._save(
            {
                "route": routes[i],
                "token": tokens[i],
                "private": new_key(),
                "channels": [cid],
                "devices": {},
            }
        )
        host.resume()
        await until(lambda: host.status == "online")
        for j in range(PEOPLE):
            index = i * PEOPLE + j
            await host.change("invite_direct", [{"id": cid}], ids=[cid], kind="member", item="")
            raw = host.invite["secret"]
            manager = Client(index, cid)
            people.append(manager)
            g = manager.guest = clients.Guest(
                manager,
                routes[i],
                {
                    "key": new_key(),
                    "account": str(index),
                    "cookie": cookies[index],
                    "permit": official_relay._invite_permit(raw),
                },
                raw,
            )
            g.resume()
            await until(lambda g=g: g.state not in ("connecting", "pairing"))
            assert g.state in ("relay", "direct"), (index, g.state)
        members = [
            Principal(MEMBER, row["member"], root) for row in host.record["devices"].values()
        ]
        assert len(members) == PEOPLE
        for k in range(HISTORY):
            channels.post_with_receipt(
                members[k % PEOPLE], cid, TEXT, client_id="relay:" + str(uuid4())
            )

    async def probes():
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as http:
            i = 0
            while True:
                for kind, path in [
                    ("identity", "/connect/api/identity"),
                    ("page_health", "/connect/"),
                    ("health", "/internal/health"),
                ]:
                    if kind == "health" and not health_route:
                        continue
                    start = NOW()
                    try:
                        async with http.get(
                            origin + path, cookies={"vc_session": cookies[i]}, allow_redirects=False
                        ) as res:
                            if kind == "health":
                                valid = res.status == 204
                            else:
                                valid = res.status == 200 and (
                                    (await res.json()) == {"account": str(i)}
                                    if kind == "identity"
                                    else b"<html" in await res.read()
                                )
                            if not valid:
                                count["http_errors"] += 1
                    except (TimeoutError, aiohttp.ClientError, ValueError):
                        count["http_errors"] += 1
                    timing[kind].append((NOW() - start) * 1000)
                i = (i + 1) % len(cookies)
                await asyncio.sleep(max(0, 1 - (NOW() - start)))

    async def warm(person):
        if args.protocol == "delta":
            assert person.guest.delta, "Home did not advertise delta"
        page = await person.page()
        assert len(page["messages"]) == HISTORY
        person.apply(page)
        if not args.receipts:
            await person.rpc("read", "read", messageId=person.latest)

    async def post(i, n):
        who = roster[i * PEOPLE + n % PEOPLE]
        text = (f"工作区{i}第{n}条" + TEXT)[:50]
        sent[text] = who.index, NOW()
        result = await who.rpc("send", "send", clientId=str(uuid4()), text=text)
        assert result["message"]["text"] == text
        messages[text] = result["message"]["id"]

    try:
        tasks.append(asyncio.create_task(sample()))
        await asyncio.gather(*(setup(i) for i in range(HOMES)))
        roster = sorted(people, key=lambda person: person.index)
        await until(
            lambda: all(p.guest.state == ("direct" if p.direct else "relay") for p in roster), 40
        )
        async with asyncio.timeout(8):
            while True:
                status = await relay_stats()
                if status["transport_known"] == len(roster) and status["direct"] == direct_count:
                    break
                await asyncio.sleep(0.02)
        connected = await relay_stats("advance")
        await relay_stats("start")
        ts = NOW()
        await asyncio.gather(*(warm(p) for p in roster))
        warm_ms = round((NOW() - ts) * 1000)
        first = await relay_stats()
        assert first["leases"] == len(roster) - direct_count, first
        await asyncio.sleep(0.3)
        report(
            mode=mode,
            connected=connected,
            history_per_user=HISTORY,
            first_page_ms=warm_ms,
            first_page=first,
        )
        await relay_stats("start")
        started = True
        tasks += [asyncio.create_task(p.watch()) for p in roster]
        tasks.append(asyncio.create_task(probes()))
        start = NOW()
        jobs = []
        for n in range(args.seconds // 2):
            for i in range(HOMES):
                await asyncio.sleep(max(0, start + n * 2 + i * 0.4 - NOW()))
                jobs.append(asyncio.create_task(post(i, n)))
        await asyncio.gather(*jobs)
        expected = len(sent) * PEOPLE
        async with asyncio.timeout(20):
            while (
                len(observed) != expected
                or len(timing["read"]) < expected
                or (args.receipts and len(acknowledged) < len(sent))
                or NOW() < start + args.seconds
            ):
                for task in tasks:
                    if task.done():
                        task.result()
                await asyncio.sleep(0.03)
        elapsed = NOW() - start
        final = await relay_stats()
        report(
            protocol=args.protocol,
            mode=mode,
            seconds=round(elapsed, 2),
            egress_mbps=args.egress_mbps,
            homes_with_push=sum(bool(getattr(h, "push_reports", False)) for h in hosts),
            sent=len(sent),
            delivered=len(observed),
            fully_read=len(acknowledged) if args.receipts else None,
            expected=expected,
            expected_direct=direct_count,
            ws=final,
            ws_mbps=round(final["ws_bytes"] * 8 / elapsed / 1e6, 4),
            ms={k: summary(v) for k, v in timing.items()},
            counts=count,
            **{k: v.result() for k, v in meters.items()},
        )
        assert len(set(messages.values())) == len(sent) == HOMES * args.seconds // 2
        if args.require_push:
            assert all(h.push_reports for h in hosts) and count["push"] == expected
        if args.require_usage:
            assert final["usage"], "account relay did not expose usage"
        if final["usage"]:
            assert final["usage"]["successes"] == final["usage"]["attempts"] == direct_count
            assert final["usage"]["out_bytes"] - first["usage"]["out_bytes"] == final["ws_bytes"]
            assert final["usage"]["in_bytes"] - first["usage"]["in_bytes"] == final.get(
                "ws_in_bytes", 0
            )
        assert bool(count["rtc_payload_bytes"]) == bool(direct_count)
        if args.receipts:
            assert acknowledged == {(sent[text][0], mid) for text, mid in messages.items()}
        assert len(timing["read"]) == expected
        assert len(timing["identity"]) and len(timing["page_health"])
        if health_route:
            assert len(timing["health"])
        assert all(messages[text] == mid for (_, text), mid in observed.items())
        assert count["http_errors"] == count["offline_transitions"] == 0
        assert len(roster) == HOMES * PEOPLE
        assert final["hosts"] == HOMES and final["clients"] == len(roster)
        assert final["direct"] == direct_count and final["leases"] == len(roster) - direct_count
        for phase in (connected, first, final):
            assert not any(k.startswith("close_") for k in phase)
    except BaseException:
        report(
            mode=mode,
            states=Counter(p.guest.state for p in people),
            counts=count,
            sent=len(sent),
            delivered=len(observed),
            relay=await relay_stats(),
        )
        raise
    finally:
        started = False
        clients.Connection = original_connection
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(*(p.guest.halt() for p in people))
        await asyncio.gather(*(h.halt() for h in hosts))


def run(mode, args):
    previous = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="vorto-capacity-") as tmp:
        os.chdir(tmp)
        os.environ.update(
            HOME=tmp, TMPDIR=tmp, VORTOONE_STUN_URL="", VORTOONE_STATE_DIR_MIGRATION="off"
        )
        cookies = [secrets.token_hex(16) for _ in range(HOMES * PEOPLE)]
        tokens = [secrets.token_hex(32) for _ in range(HOMES)]
        context = multiprocessing.get_context("spawn")
        admin, child = context.Pipe()
        process = context.Process(
            target=server_main, args=(child, cookies, tokens, args.egress_mbps)
        )
        process.start()
        child.close()
        try:
            asyncio.run(exercise(admin, process.pid, cookies, tokens, mode, args))
        finally:
            os.chdir(previous)
            if process.is_alive():
                with contextlib.suppress(BrokenPipeError):
                    admin.send("exit")
                process.join(timeout=12)
            if process.is_alive():
                process.terminate()
                process.join()
            admin.close()
        assert process.exitcode == 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protocol", choices=["legacy", "delta"], default="legacy")
    parser.add_argument("--seconds", type=int, default=30, choices=range(2, 122, 2), metavar="EVEN")
    parser.add_argument("--mode", choices=["relay", "direct", "mixed", "all"], default="all")
    parser.add_argument(
        "--require-push",
        action="store_true",
        help="assert every notification contained a contiguous page",
    )
    parser.add_argument(
        "--egress-mbps",
        type=float,
        default=0,
        help="optional aggregate WS egress limit; 0 = no limit",
    )
    parser.add_argument(
        "--require-usage", action="store_true", help="require and reconcile the server counters"
    )
    parser.add_argument(
        "--receipts", action="store_true", help="require every sender to see all nine peer reads"
    )
    options = parser.parse_args()
    if options.receipts and options.protocol != "delta":
        parser.error("--receipts requires --protocol delta")
    if not __debug__:
        parser.error("assertions must be enabled")
    if options.require_push and options.protocol != "delta":
        parser.error("--require-push requires --protocol delta")
    if not 0 <= options.egress_mbps <= 1000:
        parser.error("expected an egress limit between 0 and 1000 Mbps")
    desktop = os.environ.get("DESKTOP_SOURCE", Path(__file__).resolve().parents[1])
    sys.path[:0] = [
        str(Path(p).resolve(strict=True)) for p in (desktop, os.environ["ACCOUNT_SOURCE"])
    ]
    for scenario in ["relay", "direct", "mixed"] if options.mode == "all" else [options.mode]:
        run(scenario, options)
