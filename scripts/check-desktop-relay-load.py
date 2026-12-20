"""Loopback-only relay and native guest exercise. Run using the desktop Python environment.

Set ACCOUNT_SOURCE and add the account dependencies to PYTHONPATH.
Use --rounds 15 for bursts and --long for large messages. No real accounts or charges."""

import argparse
import asyncio
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import time

args = argparse.ArgumentParser(description=__doc__)
args.add_argument(
    "--long",
    action="store_true",
    help="also stress 1,920-byte message bodies and full history pages",
)
args.add_argument("--rounds", type=int, choices=range(5, 16), default=5)
args.add_argument("--repeats", type=int, choices=range(1, 9), default=1)
args = args.parse_args()


def local_only(event, args):
    if event in {"socket.bind", "socket.connect", "socket.sendto", "socket.getaddrinfo"}:
        addr = args[0] if event == "socket.getaddrinfo" else args[1]
        if isinstance(addr, tuple):
            addr = addr[0]
        if addr not in {"127.0.0.1", "::1", None}:
            raise RuntimeError("Test accepts loopback only")


sys.addaudithook(local_only)
sys.dont_write_bytecode = True
previous = Path.cwd()
account_source = Path(os.environ["ACCOUNT_SOURCE"]).resolve(strict=True)
tmp = tempfile.TemporaryDirectory(prefix="vorto-rehearsal-")
root = tmp.name
os.chdir(root)
os.environ.update(HOME=root, TMPDIR=root, VORTOONE_STUN_URL="", VORTOONE_STATE_DIR_MIGRATION="off")
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(account_source)]
import aioice.ice
import aiohttp
import uvicorn

aioice.ice.get_host_addresses = lambda **kw: ["127.0.0.1"]
from src.agents.principal import Principal, OWNER
from src.utils.ids import workspace_owner_id
from src.workflow.members.channels import TeamChannels
from src.gateway import official_relay as home
from src.gateway.desktop_workspaces import Guest
from src.gateway.desktop_link import Connection, GuestError
from src.gateway.relay_pairing import new_key
from account import official_relay as relay, relay_billing

source_limit = relay.MAX_ACTIVE_RELAYS
assert source_limit == 10
clock_skip = 0
relay.monotonic = lambda: time.monotonic() + clock_skip
orig_rtc = Connection.try_direct


async def rtc(self):
    if self.guest.manager.enable_direct:
        await orig_rtc(self)


Connection.try_direct = rtc
peak = {"home": 0, "client": 0}
hosts = []
client_codes = []
_orig_init = relay._Peer.__init__


def init(self, *, home=False, **options):
    _orig_init(self, home=home, **options)
    self.kind = "home" if home else "client"
    if home:
        hosts.append(self)


relay._Peer.__init__ = init
_orig_send = relay._Peer.send


def send(self, obj, **flags):
    _orig_send(self, obj, **flags)
    peak[self.kind] = max(peak[self.kind], self.outbox.qsize())
    if self.kind == "client":
        peak["client_bytes"] = max(
            peak.get("client_bytes", 0), self.queued_bytes
        )


relay._Peer.send = send
_orig_close = relay._Peer.close


def close(self, code):
    if not self.closed.is_set():
        client_codes.append((self.kind, code))
    _orig_close(self, code)


relay._Peer.close = close
billing_calls = []


def local_paid_status(ticket):
    billing_calls.append(1)
    time.sleep(0.04)
    return {
        "active": True,
        "available": True,
        "pending": False,
        "checkout_enabled": False,
        "expires_at": int(time.time()) + 3600,
    }


relay_billing._post = local_paid_status


class Manager:
    def __init__(self, origin, direct):
        self.origin = origin
        self.enable_direct = direct
        self.changes = 0

    def client(self, cookie):
        return aiohttp.ClientSession(headers={"Cookie": "vc_session=" + cookie})

    async def identity(self, http):
        return http.headers["Cookie"].split("=")[1]

    def save(self):
        pass

    def changed(self, notice=None):
        self.changes += 1


async def wait(pred, seconds=6):
    async with asyncio.timeout(seconds):
        while not pred():
            await asyncio.sleep(0.005)


def nrelay():
    return sum(
        not p.closed.is_set() and p.relay_until > relay.monotonic()
        for p in hosts[-1].clients.values()
    )


def ndirect():
    return sum(not p.closed.is_set() and p.direct for p in hosts[-1].clients.values())


def stats(data):
    data = sorted(data)
    return {
        k: round(data[math.ceil(len(data) * v) - 1], 1)
        for k, v in (("median", 0.5), ("p95", 0.95), ("max", 1))
    } | {"n": len(data)}


def report(**values):
    print(json.dumps(values, ensure_ascii=False), flush=True)


async def run():
    global clock_skip
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    origin = "http://127.0.0.1:" + str(sock.getsockname()[1])
    db = Path(root) / "account.db"
    sessions = {str(n): (str(n), f"test{n}@example.test") for n in range(1, 20)}
    token = secrets.token_hex(32)
    route = relay._Registry(db).register("1", token)
    plan = relay_billing.RelayBilling(secrets.token_hex(32), gate=True, server_gate=True)
    app = relay.create_app(db, sessions.get, origin, billing=plan)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=0,
            log_level="error",
            access_log=False,
            ws_per_message_deflate=False,
            ws_max_size=320 * 1024,
            proxy_headers=False,
        )
    )
    serve = asyncio.create_task(server.serve(sockets=[sock]))
    await wait(lambda: server.started)
    owner = Principal(OWNER, workspace_owner_id(root), root)
    channels = TeamChannels(root, owner.id)
    cid = channels.create(owner, "测试频道", "", "private", [], [])["id"]
    host = home.RelayHome(root)
    host.origin = origin
    host._save(
        {"route": route, "token": token, "private": new_key(), "channels": [cid], "devices": {}}
    )
    host.resume()
    guests = []
    mut = {"op": "messages", "channelId": cid}

    async def connect(direct=False):
        n = len(guests) + 2
        await host.change("invite_direct", [{"id": cid}], ids=[cid], kind="member", item="")
        raw = host.invite["secret"]
        digest = hashlib.sha256(home._invite_permit(raw).encode()).hexdigest()
        await wait(lambda: digest in hosts[-1].permits)
        g = Guest(
            Manager(origin, direct),
            route,
            {
                "key": new_key(),
                "account": str(n),
                "cookie": str(n),
                "permit": home._invite_permit(raw),
            },
            raw,
        )
        guests.append(g)
        g.resume()
        await wait(lambda: g.state not in ("connecting", "pairing"))
        assert g.state in ("relay", "direct"), (n, g.state)
        if direct:
            await wait(lambda: g.state == "direct" and ndirect() == 1)
        return g

    try:
        await wait(lambda: host.status == "online")
        report(
            source_limit=source_limit,
            actual_limit=relay.MAX_ACTIVE_RELAYS,
            client_queue=relay._Peer().outbox.maxsize,
            home_queue=hosts[-1].outbox.maxsize,
        )
        for _ in range(11):
            await connect()
        gs, full = guests[:10], guests[10]
        await wait(
            lambda: len(hosts[-1].clients) == 11
            and all(p.relay_after < float("inf") for p in hosts[-1].clients.values())
        )
        assert nrelay() == 0
        clock_skip += relay.RELAY_GRACE + 1
        pages = await asyncio.gather(*(g.request(mut) for g in gs))
        assert all(not p["messages"] for p in pages) and nrelay() == 10
        try:
            await full.request(mut)
        except GuestError as exc:
            assert str(exc) == "busy", (str(exc), client_codes)
        else:
            raise AssertionError("capacity should have closed the 11th relay")
        await wait(lambda: full.state == "busy")
        assert ("client", 4429) in client_codes
        direct = await connect(True)
        test = await direct.request(
            dict(op="send", channelId=cid, clientId="direct1", text="直连测试")
        )
        assert test["message"]["text"] == "直连测试"
        assert any(m["text"] == "直连测试" for m in (await gs[0].request(mut))["messages"])
        assert nrelay() == 10 and ndirect() == 1
        report(
            active=nrelay(),
            rejected=4429,
            rtc=ndirect(),
            rtc_msg=True,
            queue_peak=peak.copy(),
            simulated_upstream_status_reads=len(billing_calls),
        )
        await asyncio.sleep(0.25)
        latency = {"send": [], "read": []}
        rounds = []

        async def req(g, data, kind):
            t = time.perf_counter()
            result = await g.request(data)
            latency[kind].append(1000 * (time.perf_counter() - t))
            return result

        for i in range(args.rounds):
            before = [g.manager.changes for g in gs]
            now = time.perf_counter()
            texts = [
                f"第{i}轮 用户{j} 并发消息" + ("a" * 1920 if args.long else "") for j in range(10)
            ]
            sent = await asyncio.gather(
                *(
                    req(
                        g,
                        dict(op="send", channelId=cid, clientId=f"t{i}u{j}", text=texts[j]),
                        "send",
                    )
                    for j, g in enumerate(gs)
                )
            )
            ids = {item["message"]["id"] for item in sent}
            assert len(ids) == 10
            await wait(lambda: all(g.manager.changes > before[j] for j, g in enumerate(gs)))
            pages = await asyncio.gather(*(req(g, mut, "read") for g in gs))
            assert all(ids <= {m["id"] for m in page["messages"]} for page in pages)
            assert all(set(texts) <= {m["text"] for m in page["messages"]} for page in pages)
            rounds.append(1000 * (time.perf_counter() - now))
        observed = channels.messages(owner, cid, limit=50)
        assert len(observed) == 50 and len({m["id"] for m in observed}) == 50
        assert ids <= {m["id"] for m in (await direct.request(mut))["messages"]}
        assert nrelay() == 10 and ndirect() == 1 and len(hosts) == 1
        if args.long:
            heavy = []
            for j in range(4):
                start = time.perf_counter()
                pages = await asyncio.gather(*(g.request(mut) for g in gs))
                assert all(ids <= {m["id"] for m in page["messages"]} for page in pages)
                heavy.append((time.perf_counter() - start) * 1000)
            report(
                heavy_batches_10_users_ms=stats(heavy),
                page_payload_bytes=len(json.dumps(pages[0]).encode()),
            )
        report(
            sent=10 * args.rounds,
            read_checks=100 * args.rounds,
            host_db_count_latest=50,
            ms={k: stats(v) for k, v in latency.items()},
            batch_ms=stats(rounds),
            queue_peak=peak,
            hosts=len(hosts),
            direct=ndirect(),
            leases=nrelay(),
        )
        await gs[0].halt()
        await wait(lambda: nrelay() == 9)
        full.resume()
        await wait(lambda: full.state == "relay")
        await wait(lambda: all(p.relay_after < float("inf") for p in hosts[-1].clients.values()))
        clock_skip += relay.RELAY_GRACE + 1
        await asyncio.gather(*(g.request(mut) for g in [*gs[1:], full]))
        assert nrelay() == 10 and ndirect() == 1
        report(retry_success=True, active=nrelay(), direct=ndirect(), server_closes=client_codes)
    except BaseException:
        report(
            completed_rounds=len(locals().get("rounds", [])),
            home_status=host.status,
            guest_states=[g.state for g in guests],
            peer_codes=client_codes,
            queue_peak=peak,
        )
        raise
    finally:
        await asyncio.gather(*(g.halt() for g in guests), return_exceptions=True)
        await host.halt()
        server.should_exit = True
        await serve
        sock.close()


if __name__ == "__main__":
    try:
        for repeat in range(args.repeats):
            clock_skip = 0
            root = str(Path(tmp.name) / str(repeat))
            Path(root).mkdir()
            hosts.clear()
            client_codes.clear()
            billing_calls.clear()
            peak.update(home=0, client=0, client_bytes=0)
            asyncio.run(run())
    finally:
        os.chdir(previous)
        tmp.cleanup()
