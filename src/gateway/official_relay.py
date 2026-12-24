"""Local owner control and outbound transport for the official invitation relay."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import secrets
import tempfile
import time

import aiohttp

from src.gateway import relay_direct
from src.utils.state_dir import state_dir

ORIGIN = "https://account.vortotech.com"
SIGNUP_PROTOCOL = "vortoone.signup.v1"
INVITE_TTL = 600
RELAY_LIMIT = 320 * 1024
_hosts: dict[str, "RelayHome"] = {}


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def _invite_permit(raw: bytes) -> str:
    return hashlib.sha256(b"connect/permit:" + raw).hexdigest()


class RelayHome:
    """Only the Home holds pairing keys, channel grants and the local account mapping."""

    def __init__(self, root: str):
        self.root = os.path.realpath(root)
        self.path = state_dir(self.root) / "mobile-v2" / "official-relay.json"
        self.origin = ORIGIN
        self.record = {}
        self.status, self.error = "off", ""
        self.task = None
        self.socket = None
        self.transport_reports = False
        self.push_reports = False
        self.link_code = ""
        self.linking_channels = []
        self.invite = None
        self.peers: dict[str, dict] = {}
        self.lock = asyncio.Lock()

    def _save(self, record: dict) -> None:
        parent = self.path.parent
        if parent.is_symlink() or parent.parent.is_symlink():
            raise ValueError("unsafe_storage")
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(record, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp, self.path)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temp)
        self.record = record

    def resume(self) -> None:
        if self.task is not None or not self.path.exists():
            return
        try:
            if self.path.is_symlink() or self.path.parent.is_symlink() or self.path.parent.parent.is_symlink():
                raise ValueError
            data = json.loads(self.path.read_text("utf-8"))
            if data and (not re.fullmatch(r"[a-f0-9]{32}", data["route"])
                         or not re.fullmatch(r"[0-9a-f]{64}", data["token"])):
                raise ValueError
            self.record = data
            if data:
                self.status = "connecting"
                self.task = asyncio.create_task(self._run())
        except (OSError, ValueError, TypeError, KeyError):
            self.status, self.error = "error", "invalid_storage"

    async def halt(self):
        task, self.task = self.task, None
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self.socket = self.invite = None
        await self._clear_peers()
        self.link_code = ""
        self.linking_channels = []

    def view(self, channels: list, url: str = "") -> dict:
        invite = self.invite
        if invite and invite["until"] <= time.time():
            invite = None
        return {
            "directReady": relay_direct.available(),
            "workspaceSignup": getattr(self.socket, "protocol", None) == SIGNUP_PROTOCOL,
            "status": self.status, "enabled": bool((self.record and not self.record.get("disabled")) or self.link_code),
            "error": self.error, "channels": channels, "channelIds": self.record.get("channels", self.linking_channels),
            "pending": [{"id": i, "name": p["name"], "code": p["link"].code, "email": p["email"],
                         "kind": p["kind"]} for i, p in self.peers.items() if p.get("stage") == "pending"],
            "devices": [{"id": key, "name": d["name"], "email": d["email"], "kind": d["kind"]}
                        for key, d in self.record.get("devices", {}).items()],
            "url": url, "inviteExpiresAt": invite["until"] if invite else 0,
            "loginUrl": f"{self.origin}/connect/link" if self.link_code else "", "linkCode": self.link_code,
        }

    async def _post(self, op: str, token: str = "", **values):
        headers = {"Authorization": "Bearer " + token} if token else {}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=9)) as client:
            async with client.post(f"{self.origin}/connect/api/{op}", json=values, allow_redirects=False,
                                   headers=headers, ssl=self._tls()) as response:
                if op == "disable" and response.status == 403:
                    return {}
                if response.status != 200:
                    raise ValueError("service_unavailable")
                return await response.json()

    def _tls(self):
        from src.gateway.computer_connector import _tls_context
        return _tls_context()

    async def change(self, action: str, channels: list, *, ids: list[str], item: str, kind: str) -> str:
        from src.gateway.relay_pairing import encode
        async with self.lock:
            if action == "stop":
                await self.halt()
                token = self.record.get("token")
                if token:
                    self._save({"disabled": True, "route": self.record["route"], "token": token})
                    self.task = asyncio.create_task(self._run())
                else:
                    self._save({})
                self.status, self.error = "off", ""
            elif action == "start":
                if (self.record and not self.record.get("disabled")) or self.link_code or not ids or not set(ids) <= {c["id"] for c in channels}:
                    raise ValueError("unavailable")
                await self.halt()
                if self.record.get("disabled"):
                    await self._post("disable", token=self.record["token"])
                    self._save({})
                ticket = await self._post("link")
                self.status, self.error = "linking", ""
                self.link_code = ticket["code"]
                self.linking_channels = ids
                self.task = asyncio.create_task(self._run(ticket["secret"], list(dict.fromkeys(ids))))
            elif action == "revoke":
                devices = dict(self.record.get("devices", {}))
                if not devices.pop(item, None):
                    raise ValueError("unknown_device")
                self._save({**self.record, "devices": devices})
                for client, peer in list(self.peers.items()):
                    if peer.get("device") == item:
                        await self._close(client, "revoked")
                await self._permits()
            elif action in {"reject", "approve"}:
                peer = self.peers.get(item)
                if not peer or peer.get("stage") != "pending" or peer["deadline"] <= time.monotonic():
                    raise ValueError("not_pending")
                if action == "reject":
                    await self._close(item, "denied")
                else:
                    await self._approve(item, peer)
            elif action == "cancel_invite":
                self.invite = None
                await self._permits()
            elif action in {"invite", "invite_direct"}:
                if self.status != "online" or not self.socket or kind not in {"self", "member"}:
                    raise ValueError("offline")
                direct = action == "invite_direct"
                if direct:
                    grants = self.record.get("channels", [])
                    if (kind != "member" or not relay_direct.available() or not grants
                            or not set(grants) <= {row["id"] for row in channels}
                            or (ids and set(ids) != set(grants))):
                        raise ValueError("unavailable")
                raw = bytes([2 if direct else 0 if kind == "self" else 1]) + secrets.token_bytes(31)
                until = int(time.time()) + INVITE_TTL
                if self.invite and until == self.invite["until"]:
                    until -= 1
                self.invite = {"secret": raw, "kind": kind, "until": until, "direct": direct}
                try:
                    await self._permits()
                except BaseException:
                    self.invite = None
                    raise
                if direct and self.origin == ORIGIN:
                    return f"https://vortoone.com/join/{self.record['route']}#invite={encode(raw)}"
                return f"{self.origin}/connect/h/{self.record['route']}#invite={encode(raw)}"
            else:
                raise ValueError("invalid_action")
        return ""

    async def _run(self, secret="", channels=None):
        try:
            if secret:
                from src.gateway.relay_pairing import new_key
                for _ in range(150):
                    await asyncio.sleep(2)
                    try:
                        data = await self._post("poll", secret=secret)
                    except (aiohttp.ClientError, asyncio.TimeoutError):
                        continue  # the server preserves the same enrollment receipt during recovery
                    if data.get("pending"):
                        continue
                    if not re.fullmatch("[a-f0-9]{32}", data["route"]) or not re.fullmatch(
                            "[0-9a-f]{64}", data["token"]):
                        raise ValueError
                    self._save({"route": data["route"], "token": data["token"], "private": new_key(),
                                "channels": channels, "devices": {}})
                    self.link_code = ""
                    self.status = "connecting"
                    break
                else:
                    raise ValueError
            delay = 1
            while True:
                try:
                    if self.record.get("disabled"):
                        self.status = "off"
                        await self._post("disable", token=self.record["token"])
                        self._save({})
                        self.error = ""
                        return
                    async with aiohttp.ClientSession() as client:
                        url = self.origin.replace("https://", "wss://").replace("http://", "ws://")
                        async with client.ws_connect(url + "/connect/api/home", ssl=self._tls(), heartbeat=20,
                                headers={"Authorization": "Bearer " + self.record["token"],
                                         "X-VortoOne-Transport": "1", "X-VortoOne-Push": "1"},
                                protocols=(SIGNUP_PROTOCOL,),
                                max_msg_size=RELAY_LIMIT) as ws:
                            ready = await asyncio.wait_for(ws.receive_json(), timeout=10)
                            expected = {"type": "ready", "route": self.record["route"]}
                            modern = {**expected, "transport": 1}
                            push = ready == {**modern, "push": 1} and type(ready["push"]) is int
                            if ready != expected and not (
                                    (ready == modern or push) and type(ready["transport"]) is int):
                                raise ValueError
                            self.transport_reports = ready != expected
                            self.push_reports = push
                            self.socket = ws
                            await self._permits()
                            self.status, self.error, delay = "online", "", 1
                            await self._listen(ws)
                except Exception:
                    self.error = "disconnect_pending" if self.record.get("disabled") else "unreachable"
                finally:
                    self.socket = None
                    self.transport_reports = self.push_reports = False
                    await self._clear_peers()
                    self.status = "off" if not self.record or self.record.get("disabled") else "offline"
                await asyncio.sleep(delay)
                delay = min(30, delay * 2)
        except Exception:
            self.status, self.error = "error", "link_expired"
        finally:
            self.link_code = ""

    async def _listen(self, ws):
        while not ws.closed:
            try:
                frame = await asyncio.wait_for(ws.receive_json(), timeout=5)
            except asyncio.TimeoutError:
                frame = None
            async with self.lock:
                for key, p in list(self.peers.items()):
                    if p["deadline"] <= time.monotonic():
                        await self._close(key, "expired")
                if self.invite and self.invite["until"] <= time.time():
                    self.invite = None
                    await self._permits()
                if frame:
                    client = frame["id"]
                    try:
                        await self._handle(client, frame)
                    except Exception:
                        await self._close(client)

    def _permit_frame(self, extra=""):
        hashes = [d["permitHash"] for d in self.record["devices"].values()]
        if extra:
            hashes.append(extra)
        frame = {"type": "permits", "hashes": hashes}
        if self.invite and self.invite["until"] > time.time():
            digest = _digest(_invite_permit(self.invite["secret"]))
            hashes.append(digest)
            # Only the host can designate a current single-use member invitation.
            # Unmarked hashes include device reconnects and manual owner pairings.
            if (self.invite.get("direct") and self.invite["kind"] == "member"
                    and getattr(self.socket, "protocol", None) == SIGNUP_PROTOCOL):
                frame["signup"] = {"hash": digest, "until": self.invite["until"]}
        # Older relays reject >100 hashes. New relays accept any list that fits
        # the actual control frame; do not silently drop an existing device.
        if (not self.transport_reports and len(hashes) > 100) or len(json.dumps(frame).encode()) > RELAY_LIMIT:
            raise ValueError("permits_too_large")
        return frame

    async def _permits(self):
        if self.socket:
            await self.socket.send_json(self._permit_frame())

    async def _transport(self, client, mode):
        if self.transport_reports:
            await self.socket.send_json({"type": "transport", "id": client, "mode": mode})

    async def _clear_peers(self):
        peers, self.peers = self.peers, {}
        for peer in peers.values():
            await self._end_direct(peer)

    @staticmethod
    def _unwatch(peer):
        peer.pop("dm_watch", None)
        peer.pop("window", None)
        if watch := peer.pop("watch", None):
            watch.close()
        job = peer.pop("watch_task", None)
        if job and job is not asyncio.current_task():
            job.cancel()
        peer.pop("changed", None)

    async def _end_direct(self, peer):
        self._unwatch(peer)
        job = peer.pop("negotiation", None)
        if job and job is not asyncio.current_task():
            job.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await job
        direct = peer.pop("direct", None)
        if direct:
            await direct.close()

    async def _close(self, client, reason=None):
        peer = self.peers.pop(client, None)
        try:
            if self.socket:
                if reason and peer and peer.get("link"):
                    await self._reply(client, peer, {"type": reason})
                    if peer.get("live"):
                        # An immediate relay close can cancel its queued notification.
                        # Revoke access now and let the guest close after consuming it.
                        # _listen reaps this inert entry if the guest never responds.
                        self.peers[client] = {"stage": "draining", "deadline": time.monotonic() + 5}
                        return
                await self.socket.send_json({"type": "close", "id": client})
        finally:
            if peer:
                await self._end_direct(peer)

    async def _reply(self, client, peer, data):
        packet = peer["link"].seal(data)
        frame = {"type": "data", "id": client, "payload": packet}
        if "page" in data:
            # Only unsolicited bodies need an independent relay lease check.
            if not self.push_reports:
                raise ValueError("push_not_negotiated")
            frame["push"] = True
        await self.socket.send_json(frame)

    async def _deliver(self, client, peer, data):
        # Responses and notifications share one ordered stream. Once committed,
        # direct failures must tear down this session rather than replay on WSS.
        if peer.get("using_direct"):
            packet = peer["link"].seal(data)
            try:
                peer["direct"].send(packet)
            except ConnectionError:
                # Older browser clients treat a relay close(1000) as revocation.
                # Never replay a possibly sent packet. Let the browser reconnect
                # on DC loss, bounding cleanup if its socket remains half-open.
                peer.update(stage="draining", deadline=time.monotonic() + 20)
                await self._end_direct(peer)
        else:
            await self._reply(client, peer, data)

    def _identity(self, peer):
        record = self.record["devices"][peer["device"]]
        if record["subject"] != peer["subject"] or record["kind"] != peer["kind"]:
            raise ValueError("identity_changed")
        if peer["kind"] == "member":
            if not record.get("member") or not peer["subject"]:
                raise ValueError("missing_member")
            return {"member_id": record["member"], "subject": peer["subject"]}
        return {}

    def _watch(self, client, peer, channel, identity, *, dm=None, receipts=False):
        from src.utils.ids import workspace_owner_id
        from src.workflow.members.channel_events import ChannelWatch

        if peer.get("watch") and peer["watch"].channel == channel and peer.get("dm_watch") == dm:
            peer["watch"].receipts = receipts
            return
        self._unwatch(peer)
        member = identity.get("member_id") or workspace_owner_id(self.root)
        watch = peer["watch"] = ChannelWatch(self.root, member, channel)
        watch.receipts = receipts
        if dm:
            peer["dm_watch"] = dm
        peer["watch_task"] = asyncio.create_task(self._changes(client, peer, watch))

    async def _notification(self, peer, watch, dm):
        from src.gateway import relay_channels

        room = {"channelId": dm[0], "memberId": dm[1]} if dm else {"channelId": watch.channel}
        event = {"type": "dm_changed" if dm else "channel_changed", **room}
        window = peer.get("window")
        if not window or not (peer.get("using_direct") or self.push_reports):
            return event
        # No access decision or body is cached. Re-read through the same native
        # identity, membership, DM and content checks as a client-initiated read.
        previous = window.cursor
        request = {"op": "dm_messages" if dm else "messages", "cursor": previous, **room}
        if watch.receipts:
            request["receipts"] = "1"
        page = await relay_channels.dispatch(self.root, self.record["channels"], request,
                                             window=window, **self._identity(peer))
        if not page["delta"]:
            # Do not transmit replacement history on a background notification.
            # A fresh request will recheck current permissions before recovery.
            peer.pop("window", None)
            return event
        if not page["messages"] and not page.get("receipts"):
            return None  # a racing foreground request already drained this change
        return {**event, "previousCursor": previous, "page": page}

    async def _changes(self, client, peer, watch):
        from src.gateway import relay_channels

        while peer.get("watch") is watch:
            changed = await watch.wait()
            async with self.lock:
                if self.peers.get(client) is not peer or peer.get("watch") is not watch:
                    return
                try:
                    dm = peer.get("dm_watch")
                    event = None
                    if changed and not peer.get("switching"):
                        event = await self._notification(peer, watch, dm)
                    allowed = await asyncio.to_thread(
                        relay_channels.can_notify, self.root, self.record["channels"], watch.channel,
                        dm=dm, **self._identity(peer),
                    )
                    if self.peers.get(client) is not peer or not self.socket:
                        return
                    if not allowed:
                        await self._close(client, "denied")
                        return
                    if not changed:
                        continue
                    if peer.get("switching"):
                        peer["changed"] = True
                    elif event:
                        await self._deliver(client, peer, event)
                except ValueError:
                    if self.peers.get(client) is peer:
                        with contextlib.suppress(Exception):
                            await self._close(client, "denied")
                    return
                except Exception:
                    if self.peers.get(client) is peer:
                        with contextlib.suppress(Exception):
                            await self._close(client)
                    return

    async def _rtc_answer(self, client, peer, sdp):
        if peer.get("live"):
            await self._reply(client, peer, {"type": "rtc_answer", "sdp": sdp or ""})
        else:
            await self._reply(client, peer, {"result": {"sdp": sdp}} if sdp else {"error": "unavailable"})

    async def _negotiate(self, client, peer, sdp):
        # ICE gathering may take seconds. Never hold the membership lock or block
        # the Home socket, including when someone revokes a device midway through.
        async def receive(packet):
            async with self.lock:
                if self.peers.get(client) is not peer or peer.get("direct") is not direct:
                    raise ConnectionError("stale")
                try:
                    await self._handle(client, {"type": "data", "payload": packet}, direct=direct)
                except Exception:
                    await self._close(client)

        direct = relay_direct.DirectChannel(receive)
        try:
            try:
                await asyncio.to_thread(__import__, "aiortc")
                answer = await asyncio.wait_for(direct.answer(sdp, peer["ice"]), timeout=8)
            except Exception:
                answer = None
            async with self.lock:
                if self.peers.get(client) is not peer or not self.socket:
                    return
                if answer:
                    # A member may have lost access while ICE was gathering.
                    from src.gateway import relay_channels
                    try:
                        visible = await relay_channels.dispatch(
                            self.root, self.record["channels"], {"op": "channels"}, **self._identity(peer))
                    except ValueError:
                        visible = {}
                    if not visible.get("channels"):
                        answer = None
                if self.peers.get(client) is not peer or not self.socket:
                    return
                peer.pop("negotiation", None)
                if answer:
                    peer["direct"] = direct
                await self._rtc_answer(client, peer, answer)
        finally:
            if peer.get("direct") is not direct:
                await direct.close()

    async def _handle(self, client, frame, *, direct=None):
        from src.gateway.relay_pairing import Link
        from src.gateway import relay_channels
        if frame["type"] == "close":
            if peer := self.peers.pop(client, None):
                await self._end_direct(peer)
            return
        if frame["type"] == "open":
            if (type(frame.get("owner")) is not bool or not isinstance(frame.get("subject"), str)
                    or not isinstance(frame.get("email"), str) or client in self.peers):
                raise ValueError("invalid_identity")
            self.peers[client] = {"stage": "hello", "deadline": time.monotonic() + 20,
                                  "email": frame["email"], "subject": frame["subject"],
                                  "kind": "self" if frame["owner"] else "member"}
            return
        p = self.peers[client]
        if p["stage"] == "draining":
            return
        packet = frame["payload"]
        if p["stage"] == "hello":
            link = Link(self.record["route"], self.record["private"], packet)
            p.update(link=link, device=link.device, stage="auth")
            await self.socket.send_json({"type": "data", "id": client, "payload": link.challenge})
            return
        request = p["link"].open(packet)
        if p["stage"] == "auth":
            if request.get("op") != "join":
                raise ValueError
            p["live"] = type(request.get("live")) is int and request["live"] == 1
            device = self.record["devices"].get(p["device"])
            if device:
                if device["subject"] != p["subject"] or device["kind"] != p["kind"]:
                    raise ValueError
                await self._ready(client, p)
                return
            invite = self.invite
            if (not invite or invite["until"] <= time.time() or invite["kind"] != p["kind"]
                    or not p["link"].verifies(invite["secret"], request.get("proof", ""))):
                await self._close(client, "denied")
                return
            self.invite = None
            p.update(stage="pending", deadline=time.monotonic() + 180,
                     name={"iphone": "iPhone", "ipad": "iPad", "mac": "Mac", "android": "Android",
                           "windows": "Windows"}.get(request.get("device"), "浏览器"))
            await self._permits()
            if invite.get("direct") and p["kind"] == "member":
                # Only this specific one-use member invitation was pre-authorized.
                # A client-supplied flag can never change an approval or owner pairing.
                p["preauthorized"] = True
                try:
                    await self._approve(client, p)
                except ValueError:
                    await self._close(client, "denied")
            else:
                await self._reply(client, p, {"type": "pairing"})
            return
        if p["stage"] != "active":
            raise ValueError
        args = self._identity(p)
        live = p.get("live")
        if (p.get("using_direct") and not direct) or (p.get("negotiation") and not live):
            raise ValueError("out_of_sequence")
        if live:
            # The ack is the last WSS application frame. The first direct request
            # confirms the switch before any queued invalidation is released.
            if p.get("switching"):
                if not direct or request != {"op": "channels"}:
                    raise ValueError("switch_not_confirmed")
            elif direct and not p.get("using_direct"):
                raise ValueError("switch_required")
            if request.get("op") == "rtc_switch":
                if direct or request != {"op": "rtc_switch"} or not p.get("direct"):
                    raise ValueError("switch_unavailable")
                p.update(switching=True, deadline=time.monotonic() + 20)
                await self._reply(client, p, {"result": {"ok": True}})
                return
        if request.get("op") == "rtc_offer":
            if direct or p.get("negotiation"):
                raise ValueError("out_of_sequence")
            if ("ice" not in p or set(request) != {"op", "sdp"} or p.get("offered")
                    or not relay_direct.valid_offer(request["sdp"])):
                await self._rtc_answer(client, p, None)
                return
            # Only a current member may cause the Home to start ICE or disclose its candidates.
            try:
                visible = await relay_channels.dispatch(self.root, self.record["channels"], {"op": "channels"}, **args)
            except ValueError:
                visible = {}
            if not visible.get("channels"):
                await self._rtc_answer(client, p, None)
                return
            p["offered"] = True
            p["negotiation"] = asyncio.create_task(self._negotiate(client, p, request["sdp"]))
            return
        first_direct = direct and not p.get("using_direct")
        if direct:
            p.update(using_direct=True, deadline=float("inf"))
            p.pop("switching", None)
        elif p.get("direct") and not live:
            # Legacy clients complete ICE before the first application request.
            await self._end_direct(p)
        receipts = request.get("receipts") == "1"
        follow = (live and request.get("op") == "messages" and isinstance(request.get("channelId"), str)
                  and set(request) <= {"op", "channelId", "cursor", "receipts"})
        follow_dm = live and request.get("op") == "dm_messages" and "before" not in request
        if follow and request["channelId"] not in self.record["channels"]:
            self._unwatch(p)
        elif follow:
            # Register before taking the snapshot. The lock prevents any event
            # from being sent until the read and its access check have succeeded.
            self._watch(client, p, request["channelId"], args, receipts=receipts)
        elif follow_dm:
            def watch_dm(key):
                self._watch(client, p, key, args, dm=(request["channelId"], request["memberId"]),
                            receipts=receipts)

            args = {**args, "watch_dm": watch_dm}
        if (follow or follow_dm) and "cursor" in request:
            args["window"] = p.get("window") or relay_channels.LatestPage()
        try:
            if (isinstance(request.get("op"), str) and request["op"] in relay_channels.TASK_OPS
                    and (not live or not args.get("member_id"))):
                raise ValueError("forbidden")
            result = await relay_channels.dispatch(self.root, self.record["channels"], request, **args)
            if follow or follow_dm:
                p["window"] = args.get("window")
            response = {"result": result}
        except ValueError:
            if follow or follow_dm:
                self._unwatch(p)
            response = {"error": "unavailable"}
        await self._deliver(client, p, response)
        if first_direct and "result" in response and p["stage"] == "active":
            # Only report a completed, authenticated data-channel round trip.
            # ICE offers, answers and the WSS switch ack are not proof of a direct path.
            await self._transport(client, "direct")
        if direct and p.pop("changed", False):
            p["watch"].changed()

    async def _approve(self, client, p):
        devices = dict(self.record["devices"])
        if p["device"] in devices or p["stage"] != "pending":
            raise ValueError("already_paired")
        if not p["subject"]:
            raise ValueError("missing_subject")
        permit = secrets.token_hex(32)
        self._permit_frame(_digest(permit))  # check before creating the member or storing any device

        def save_device(member: str):
            if p["kind"] == "member" and not member:
                raise ValueError("invalid_member")
            devices[p["device"]] = {"name": p["name"], "subject": p["subject"], "email": p["email"],
                                    "kind": p["kind"], "member": member, "permitHash": _digest(permit)}
            if p.get("preauthorized"):
                devices[p["device"]]["direct"] = True
            self._save({**self.record, "devices": devices})

        if p["kind"] == "member":
            from src.gateway.relay_channels import approve_member
            # Keep the change lock until the worker finishes or rolls back, even if the HTTP client goes away.
            worker = asyncio.create_task(asyncio.to_thread(
                approve_member, self.root, p["subject"], p["email"], self.record["channels"], save_device=save_device,
            ))
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                await worker
                raise
        else:
            save_device("")
        await self._permits()
        await self._ready(client, p, permit)

    async def _ready(self, client, p, permit=""):
        p.update(stage="active", deadline=float("inf"))
        ready = {"type": "ready", "permit": permit}
        if p.get("live"):
            ready.update(live=1, delta=1, receipts=1)
        device = self.record["devices"][p["device"]]
        if p["kind"] == "member":
            from src.gateway import relay_channels
            from src.workflow import desktop_setup
            try:
                visible = await relay_channels.dispatch(
                    self.root, self.record["channels"], {"op": "channels"},
                    member_id=device["member"], subject=p["subject"],
                )
            except ValueError:
                visible = {}
            if not visible.get("channels"):
                await self._close(client, "denied")
                return
            ready["dm"] = 1
            if p.get("live"):
                ready["tasks"] = 1
            profile = await asyncio.to_thread(desktop_setup.preferences, self.root)
            if isinstance(profile.get("name"), str):
                ready["workspace"] = profile["name"][:100]
            if device.get("direct") and relay_direct.available():
                p["ice"] = relay_direct.ice_servers(self.origin)
                ready.update(rtc=True, iceServers=p["ice"])
        await self._reply(client, p, ready)
        await self._transport(client, "relay")


def home(root: str) -> RelayHome:
    key = os.path.realpath(root)
    if key not in _hosts:
        _hosts[key] = RelayHome(key)
    return _hosts[key]


async def shutdown():
    for manager in list(_hosts.values()):
        await manager.halt()
    _hosts.clear()
