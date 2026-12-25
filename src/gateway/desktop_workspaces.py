"""Desktop workspace membership, scoped to the local owner. No agent or filesystem RPC."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import secrets

import aiohttp
from yarl import URL

from src.gateway.computer_connector import _tls_context
from src.gateway.desktop_delivery import Delivery
from src.gateway.desktop_link import Connection, GuestError
from src.gateway.desktop_outbox import Outbox
from src.gateway.desktop_tasks import TASK_OPS, validate_request
from src.gateway.mobile_session_store import NativeSessionStore
from src.gateway.official_relay import _invite_permit
from src.gateway.relay_pairing import decode, new_key
from src.utils.state_dir import state_dir

ACCOUNT = "https://account.vortoone.com"
ROUTE = re.compile(r"[0-9a-f]{32}")
OPS = {
    *TASK_OPS,
    "channels",
    "members",
    "messages",
    "read",
    "send",
    "dm_messages",
    "dm_send",
    "dm_read",
    "delivered",
    "dm_delivered",
}
_hosts: dict[str, DesktopWorkspaces] = {}


class DeviceStore(NativeSessionStore):
    """Separate key and atomic encrypted state, independent of the local port."""

    def __init__(self, root):
        self.directory = state_dir(root) / "desktop-workspaces"
        self.path = self.directory / "connections.bin"
        self.key_path = self.directory / "connections.key"
        if any(
            p.is_symlink()
            for p in (self.directory.parent, self.directory, self.path, self.key_path)
        ):
            raise OSError("unsafe desktop state")


def invitation(value):
    raw = decode(value, 43)
    if len(raw) != 32 or raw[0] not in (0, 1, 2):
        raise GuestError("invalid")
    return raw


class Guest:
    def __init__(self, manager, route, record, invite=b""):
        self.manager, self.origin = manager, manager.origin
        self.route, self.record, self.invite = route, record, invite
        self.state, self.code = "offline", ""
        self.dm = record.get("dm") is True
        self.tasks = False
        self.delta = self.receipts = False
        self.generation = ""
        self.task = self.link = None
        self.delivery = Delivery(self, manager.outbox) if hasattr(manager, "outbox") else None

    def changed(self, notice=None):
        if notice is not None:
            if not self.generation or self.state not in ("relay", "direct"):
                return
            notice = {**notice, "route": self.route, "generation": self.generation}
        self.manager.changed(notice)

    def status(self, state, code=""):
        self.state, self.code = state, code
        if state not in ("relay", "direct", "payment"):
            self.generation = ""
            self.delta = self.receipts = self.tasks = False
        self.changed()
        if self.delivery:
            self.delivery.start()

    def paired(self, ready, host):
        if self.invite:
            if not re.fullmatch("[a-f0-9]{64}", ready.get("permit", "")):
                raise GuestError("denied")
            self.record.update(host=host, permit=ready["permit"])
            self.invite = b""
        self.dm = ready.get("dm") == 1
        self.tasks = self.dm and type(ready.get("tasks")) is int and ready["tasks"] == 1
        self.record["dm"] = self.dm
        self.receipts = type(ready.get("receipts")) is int and ready["receipts"] == 1
        self.generation = secrets.token_hex(16)
        self.delta = all(type(ready.get(k)) is int and ready[k] == 1 for k in ("live", "delta"))
        if isinstance(ready.get("workspace"), str) and ready["workspace"].strip():
            self.record["name"] = ready["workspace"][:100]
        self.manager.save()

    def resume(self):
        if not self.task or self.task.done():
            self.status("connecting")
            self.task = asyncio.create_task(self.run())

    async def halt(self):
        if self.delivery:
            await self.delivery.stop()
        if self.task:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task
        self.task = None

    async def run(self):
        delay = 1
        while True:
            try:
                async with self.manager.client(self.record["cookie"]) as http:
                    identity = await self.manager.identity(http)
                    if identity != self.record["account"]:
                        raise GuestError("login")
                    url = self.origin + "/connect/api/client/" + self.route + "?relay_control=1"
                    async with http.ws_connect(
                        url, origin=self.origin, heartbeat=25, max_msg_size=320 * 1024, compress=0
                    ) as ws:
                        self.link = Connection(self, ws)
                        try:
                            await self.link.run()
                        except (TypeError, aiohttp.WSServerHandshakeError):
                            raise GuestError("unavailable" if self.invite else "offline") from None
                        finally:
                            if self.state in {"relay", "direct"}:
                                delay = 1
                            if self.delivery:
                                await self.delivery.stop()
                            self.link = None
            except GuestError as exc:
                reason = str(exc)
                if reason in {
                    "revoked",
                    "denied",
                    "expired",
                    "payment",
                    "busy",
                    "login",
                    "unavailable",
                }:
                    if reason in {"revoked", "denied", "expired"}:
                        if self.delivery and self.record.get("host"):
                            with contextlib.suppress(GuestError):
                                self.delivery.call(self.manager.outbox.clear)
                            self.delivery.items = []
                        self.record.clear()
                        self.invite = b""
                        self.manager.save()
                    self.status(reason)
                    if reason in {"busy", "payment"} and self.delivery and self.delivery.pending:
                        await asyncio.sleep(30)
                        continue
                    return
            except Exception:
                pass  # Never log authentication frames, account data, or reconnect credentials.
            if self.invite:
                self.status("unavailable")
                return
            self.status("offline")
            if self.delivery and self.manager.active != self.route and not self.delivery.pending:
                return
            await asyncio.sleep(delay + secrets.randbelow(400) / 1000)
            delay = min(delay * 2, 30)

    async def request(self, data):
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("op"), str)
            or data["op"] not in OPS
            or len(data) > (7 if data["op"] == "task_action" else 6)
            or not all(
                isinstance(v, str) and len(v) <= (2000 if k == "text" else 128)
                for k, v in data.items()
            )
        ):
            raise GuestError("invalid")
        if data["op"] in TASK_OPS:
            if not self.tasks:
                raise GuestError("forbidden")
            try:
                validate_request(data)
            except ValueError:
                raise GuestError("invalid") from None
        if not self.dm and (data["op"].startswith("dm_") or data["op"] == "members"):
            raise GuestError("forbidden")
        if not self.receipts and (
            data["op"] in {"delivered", "dm_delivered"} or "receipts" in data
        ):
            raise GuestError("forbidden")
        link = self.link
        if not link:
            raise GuestError(self.state)
        async with link.serial:
            if self.link is not link:
                raise GuestError("offline")
            if link.paused and not link.direct:
                raise GuestError("payment")
            result = await link.exchange(data)
            if self.delivery and data["op"] in ("channels", "members"):
                self.delivery.remember(data, result)
            return result


class DesktopWorkspaces:
    def __init__(self, root, *, origin=ACCOUNT):
        # Non-HTTPS transport is only for isolated loopback tests. Never selected by a request.
        if origin != ACCOUNT and not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+", origin):
            raise ValueError("unsupported issuer")
        self.origin = origin
        self.store = DeviceStore(root)
        self.outbox = Outbox(root, origin)
        self.lock = asyncio.Lock()
        self.version = secrets.token_hex(8)
        self._watchers = set()
        self.guests = {}
        self.active = ""
        data = self.store._read()
        if data.get("origin") == origin:
            for route, row in data.get("routes", {}).items():
                if ROUTE.fullmatch(route) and row.get("host"):
                    self.guests[route] = Guest(self, route, row)
            if data.get("active") in self.guests:
                self.active = data["active"]
        self.tls = _tls_context() if origin == ACCOUNT else None

    def save(self):
        self.store._write(
            {
                "origin": self.origin,
                "active": self.active,
                "routes": {k: v.record for k, v in self.guests.items() if v.record.get("host")},
            }
        )

    def resume(self):
        for route, guest in self.guests.items():
            if guest.record and (route == self.active or guest.delivery.pending):
                guest.resume()

    def changed(self, notice=None):
        self.version = secrets.token_hex(8)
        # Deliver only to waiting calls. Never keep a message on the directory,
        # include it in a list response, or write it to the paired-device store.
        for waiter in self._watchers:
            if not waiter.done():
                waiter.set_result((self.version, notice))

    async def _watch(self):
        waiter = asyncio.get_running_loop().create_future()
        self._watchers.add(waiter)
        try:
            version, notice = await asyncio.wait_for(waiter, timeout=22)
        except TimeoutError:
            return self.view()
        finally:
            self._watchers.discard(waiter)
        current = self.guests.get(self.active)
        if (
            version == self.version
            and notice
            and current
            and self.active == notice["route"]
            and current.generation == notice["generation"]
            and current.state in ("relay", "direct")
        ):
            return {**self.view(), "notice": notice}
        # A missed, superseded or stale notification prompts a cursor read.
        return self.view()

    def view(self):
        return {
            "version": self.version,
            "active": self.active,
            "workspaces": [
                {
                    "route": k,
                    "name": g.record.get("name", ""),
                    "state": g.state,
                    "dm": g.dm,
                    "tasks": g.tasks,
                    "delta": g.delta,
                    "receipts": g.receipts,
                    "outboxVersion": g.delivery.version,
                    "pending": len(g.delivery.items),
                    "storageError": g.delivery.error,
                    "generation": g.generation,
                    "code": g.code,
                    "paired": bool(g.record.get("host")),
                }
                for k, g in self.guests.items()
            ],
        }

    def client(self, cookie=""):
        jar = aiohttp.CookieJar(unsafe=self.origin != ACCOUNT)
        if cookie:
            jar.update_cookies({"vc_session": cookie}, response_url=URL(self.origin))
        trace = aiohttp.TraceConfig()

        async def reject_redirect(_session, _context, _params):
            raise GuestError("offline")

        # aiohttp's WebSocket upgrade follows redirects unless stopped by a trace.
        trace.on_request_redirect.append(reject_redirect)
        return aiohttp.ClientSession(
            cookie_jar=jar,
            trace_configs=[trace],
            timeout=aiohttp.ClientTimeout(total=28, sock_connect=9),
            connector=aiohttp.TCPConnector(ssl=self.tls if self.tls else True),
        )

    async def identity(self, http):
        async with http.get(self.origin + "/connect/api/identity", allow_redirects=False) as res:
            if res.status == 401:
                raise GuestError("login")
            if res.status != 200:
                raise GuestError("offline")
            return (await res.json())["account"]

    async def auth(self, route, data, raw):
        email, password = data["email"].strip(), data.get("password", "")
        if not email or len(email) > 254 or len(password) > 512:
            raise GuestError("invalid")
        async with self.client() as http:
            if data["action"] == "login":
                async with http.get(self.origin + "/login", allow_redirects=False) as res:
                    if res.status != 200 or "vc_csrf" not in res.cookies:
                        raise GuestError("offline")
                    csrf = res.cookies["vc_csrf"].value
                path = "/login"
                args = {
                    "data": {"email": email, "password": password, "next": "/account", "csrf": csrf}
                }
            else:
                if not raw or raw[0] != 2:
                    raise GuestError("invalid")
                form = {"route": route, "permit": _invite_permit(raw), "email": email}
                path = "/workspace-signup/send"
                if data["action"] == "register":
                    if data.get("agree") is not True:
                        raise GuestError("consent")
                    path = "/workspace-signup/finish"
                    form.update(password=password, challenge=data["challenge"], code=data["code"])
                args = {"json": form}
            async with http.post(
                self.origin + path, headers={"Origin": self.origin}, allow_redirects=False, **args
            ) as res:
                if res.status == 429:
                    raise GuestError("limited")
                if path == "/login":
                    if res.status != 303:
                        raise GuestError("credentials")
                elif res.status != 200:
                    raise GuestError("account_exists" if res.status == 409 else "signup")
                elif data["action"] == "code":
                    return {"challenge": (await res.json())["challenge"]}
                if "vc_session" not in res.cookies:
                    raise GuestError("login")
                cookie = res.cookies["vc_session"].value
            return {"cookie": cookie, "account": await self.identity(http)}

    async def action(self, data):
        action = data["action"]
        if action == "watch" and data.get("version") == self.version:
            return await self._watch()
        if action in ("list", "watch"):
            return self.view()
        route = data.get("route", "")
        if action != "local" and not ROUTE.fullmatch(route):
            raise GuestError("invalid")
        if action == "request":
            guest = self.guests.get(route)
            if not guest or self.active != route:
                raise GuestError("offline")
            return {"result": await guest.request(data["request"])}
        async with self.lock:
            guest = self.guests.get(route)
            if action in {"enqueue", "outbox", "resend", "discard"}:
                if (
                    not guest
                    or self.active != route
                    or not guest.record.get("host")
                    or guest.state == "login"
                ):
                    raise GuestError("offline")
                result = guest.delivery.action(action, data)
                if guest.delivery.pending and action in {"enqueue", "resend"}:
                    guest.resume()
                return result
            if action in ("login", "code", "register"):
                raw = invitation(data["invite"]) if data.get("invite") else b""
                if not raw and not (guest and guest.record.get("host")):
                    raise GuestError("invalid")
                if raw and guest and guest.record.get("host"):
                    raise GuestError("paired")
                auth = await self.auth(route, data, raw)
                if action == "code":
                    return auth
                if guest and guest.record.get("host"):
                    if auth["account"] != guest.record["account"]:
                        raise GuestError("other")
                    await guest.halt()
                    guest.record.update(auth)
                else:
                    if guest:
                        await guest.halt()
                    guest = Guest(
                        self, route, dict(auth, key=new_key(), permit=_invite_permit(raw)), raw
                    )
                    self.guests[route] = guest
            elif action == "forget" and guest:
                await guest.halt()
                if guest.record.get("host") and guest.record.get("key"):
                    guest.delivery.call(self.outbox.clear)
                self.guests.pop(route)
                if self.active == route:
                    self.active = ""
                self.changed()
                self.save()
                self.resume()
                return self.view()
            elif action != "local" and not (action in ("open", "retry") and guest and guest.record):
                raise GuestError("invalid")
            if self.active and (self.active != route or action == "local" or action == "retry"):
                current = self.guests[self.active]
                await current.halt()
                current.status("offline")
            self.active = "" if action == "local" else route
            self.save()
            self.resume()
            self.changed()
            return self.view()

    async def halt(self):
        for guest in self.guests.values():
            await guest.halt()


def directory(root):
    root = os.path.realpath(root)
    if root not in _hosts:
        _hosts[root] = DesktopWorkspaces(root)
    return _hosts[root]


async def shutdown():
    for current in list(_hosts.values()):
        await current.halt()
    _hosts.clear()
