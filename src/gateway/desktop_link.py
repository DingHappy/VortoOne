"""Native desktop guest. The UI never handles the device key or the account cookie."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import secrets
import sys

import aiohttp
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

if sys.version_info < (3, 11):
    from async_timeout import timeout
else:
    from asyncio import timeout

from src.gateway import relay_direct
from src.gateway.relay_pairing import Link, decode, encode


class GuestError(Exception):
    """Only stable error codes may cross the local API."""


class GuestLink(Link):
    """Client half of the existing v1 record protocol; sequence numbers are per direction."""

    def __init__(self, key: str):
        self._key = ec.derive_private_key(int.from_bytes(decode(key, 43), "big"), ec.SECP256R1())
        self.public = self._key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        self.nonce = secrets.token_bytes(32)
        self.hello = {"key": encode(self.public), "nonce": encode(self.nonce)}
        self._sent = self._read = 0

    def start(self, route, challenge, invite):
        remote, salt = decode(challenge["key"], 87), decode(challenge["nonce"], 43)
        if len(remote) != 65 or len(salt) != 32:
            raise GuestError("invalid")
        pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), remote)
        info = b"vortoone/connect/v1:" + route.encode("ascii") + self.public + remote
        material = HKDF(
            algorithm=hashes.SHA256(), length=100, salt=self.nonce + salt, info=info
        ).derive(self._key.exchange(ec.ECDH(), pub))
        self._tx, self._rx = AESGCM(material[:32]), AESGCM(material[32:64])
        self.code = str(int.from_bytes(material[96:], "big") % 100_000_000).zfill(8)
        return encode(hmac.digest(invite, material[64:96], "sha256")) if invite else ""

    def open(self, packet):
        # History pages are larger than the requests accepted by Home.
        data = self._rx.decrypt(
            self._read.to_bytes(12, "big"), decode(packet["box"], 300_000), None
        )
        self._read += 1
        obj = json.loads(data)
        if not isinstance(obj, dict):
            raise GuestError("invalid")
        return obj


class Connection:
    """One ordered session, one in-flight RPC. Switching drains the stream before using RTC."""

    def __init__(self, guest, ws):
        self.guest, self.ws = guest, ws
        self.link = GuestLink(guest.record["key"])
        self.serial = asyncio.Lock()
        self.dc = self.pc = self.reply = self.answer = None
        self.direct = self.control = self.active = False
        self.dead = asyncio.Event()
        self.parts = ""
        self.error = "offline"
        self.paused = False
        self.returning = False

    def stop(self, reason="offline"):
        if self.dead.is_set():
            return
        self.error = reason
        self.dead.set()
        if self.reply and not self.reply.done():
            self.reply.set_exception(GuestError(reason))

    def incoming(self, packet):
        data = self.link.open(packet)
        kind = data.get("type")
        if kind in {"denied", "revoked", "expired"}:
            # A channel denial or switch timeout need not invalidate other
            # conversations. Recheck membership at the next handshake.
            self.stop("revoked" if kind == "revoked" else "offline")
        elif kind in {"channel_changed", "dm_changed"}:
            if self.dead.is_set() or self.guest.link is not self:
                return
            notice = {"type": kind, "channelId": data.get("channelId")}
            if kind == "dm_changed":
                if not self.guest.dm:
                    return
                notice["memberId"] = data.get("memberId")
            if self.guest.delta and "page" in data and "previousCursor" in data:
                notice.update(page=data["page"], previousCursor=data["previousCursor"])
            self.guest.changed(notice)
        elif kind == "rtc_answer":
            if self.answer and not self.answer.done():
                self.answer.set_result(data.get("sdp"))
        elif self.reply and not self.reply.done() and ("result" in data or "error" in data):
            self.reply.set_result(data)
        else:
            self.stop()

    def fragment(self, chunk):
        try:
            if (
                not isinstance(chunk, str)
                or len(chunk) < 2
                or chunk[0] not in "01"
                or not self.direct
            ):
                raise ValueError
            self.parts += chunk[1:]
            if len(self.parts) > 320 * 1024:
                raise ValueError
            if chunk[0] == "1":
                packet, self.parts = json.loads(self.parts), ""
                self.incoming(packet)
        except Exception:
            self.stop()

    async def send(self, data):
        packet = self.link.seal(data)
        if self.direct:
            self.dc.send(json.dumps(packet, separators=(",", ":")))
        elif self.control and data["op"] in ("rtc_offer", "rtc_switch"):
            await self.ws.send_json({"relay_control": data["op"], "payload": packet})
        else:
            await self.ws.send_json(packet)

    async def exchange(self, request):
        if not self.active or self.dead.is_set():
            raise GuestError("offline")
        reply = self.reply = asyncio.get_running_loop().create_future()
        try:
            async with timeout(16):
                await self.send(request)
                result = await reply
        except BaseException:
            self.stop()
            raise
        finally:
            self.reply = None
        if "error" in result:
            raise GuestError(
                result["error"] if result["error"] in ("invalid", "forbidden") else "unavailable"
            )
        return result["result"]

    async def negotiate(self):
        import aiortc

        servers = [
            aiortc.RTCIceServer(**row) for row in relay_direct.ice_servers(self.guest.origin)
        ]
        pc = self.pc = aiortc.RTCPeerConnection(aiortc.RTCConfiguration(iceServers=servers))
        dc = self.dc = pc.createDataChannel("vortoone", ordered=True)
        opened = asyncio.Event()
        dc.on("open", opened.set)
        dc.on("message", self.fragment)

        def lost():
            if self.direct and self.active:
                # Home closes the data channel and sends revocation on WSS concurrently.
                asyncio.get_running_loop().call_later(0.65, self.stop)

        dc.on("close", lost)
        pc.on(
            "connectionstatechange",
            lambda: lost() if pc.connectionState in ("failed", "closed") else None,
        )
        async with timeout(32):
            await pc.setLocalDescription(await pc.createOffer())
            if not relay_direct.valid_offer(pc.localDescription.sdp):
                return
            async with self.serial:
                if self.dead.is_set():
                    return
                self.answer = asyncio.get_running_loop().create_future()
                await self.send({"op": "rtc_offer", "sdp": pc.localDescription.sdp})
            sdp = await self.answer
            if not isinstance(sdp, str) or not relay_direct.valid_offer(sdp):
                return
            await pc.setRemoteDescription(aiortc.RTCSessionDescription(sdp=sdp, type="answer"))
            await opened.wait()
            async with self.serial:
                try:
                    if (await self.exchange({"op": "rtc_switch"})) != {"ok": True}:
                        raise ValueError
                    self.direct = True
                    await self.exchange({"op": "channels"})
                    self.guest.status("direct")
                except BaseException:
                    # A switch acknowledgement cannot safely be replayed.
                    self.stop()
                    raise

    async def try_direct(self):
        try:
            await self.negotiate()
        except Exception:
            pass  # Network may not allow WebRTC. Keep the working relay.
        finally:
            if not self.direct and self.pc:
                await self.pc.close()

    async def check_relay(self):
        # A free WebRTC path never consults the payment service. Pausing the
        # conversation must not interrupt an offer, a switch or a revocation.
        await asyncio.sleep(12 if self.returning else 55)
        while self.active and not self.direct:
            try:
                guest = self.guest
                async with guest.manager.client(guest.record["cookie"]) as http:
                    proof = hashlib.sha256(guest.record["permit"].encode("ascii")).hexdigest()
                    async with http.post(
                        guest.origin + "/connect/api/relay-access",
                        headers={"Origin": guest.origin, "X-VortoOne-Device": proof},
                        json={"route": guest.route},
                        allow_redirects=False,
                        timeout=aiohttp.ClientTimeout(total=7),
                    ) as res:
                        result = await res.json() if res.status == 200 else {}
                if self.direct or not self.active:
                    return
                required = result.get("required")
                if type(required) is bool and self.paused != required:
                    self.paused = required
                    guest.status("payment" if required else "relay")
            except (aiohttp.ClientError, TimeoutError, ValueError):
                pass
            await asyncio.sleep(30 if self.paused else 120)

    async def run(self):
        guest = self.guest
        record = guest.record
        jobs = []
        try:
            async with timeout(20):
                await self.ws.send_json({"permit": record["permit"]})
                await self.ws.send_json(self.link.hello)
                challenge = await self.ws.receive_json()
                if challenge.get("type") == "relay_control" and challenge.get("version") == 1:
                    self.control = True
                    self.returning = challenge.get("returning") is True
                    challenge = await self.ws.receive_json()
                if record.get("host") and record["host"] != challenge["key"]:
                    raise GuestError("denied")
                proof = self.link.start(guest.route, challenge, guest.invite)
                device = {"darwin": "mac", "win32": "windows"}.get(sys.platform, "desktop")
                await self.send({"op": "join", "device": device, "proof": proof, "live": 1})
                ready = self.link.open(await self.ws.receive_json())
            if ready.get("type") == "pairing":
                guest.status("pairing", self.link.code)
                ready = self.link.open(await self.ws.receive_json(timeout=185))
            if ready.get("type") != "ready":
                raise GuestError("revoked" if ready.get("type") == "revoked" else "denied")
            guest.paired(ready, challenge["key"])
            self.active = True
            guest.status("relay")
            jobs.append(asyncio.create_task(self.listen()))
            jobs.append(asyncio.create_task(self.check_relay()))
            if ready.get("rtc") and ready.get("live") == 1 and relay_direct.available():
                jobs.append(asyncio.create_task(self.try_direct()))
            await self.dead.wait()
            raise GuestError(self.error)
        finally:
            self.active = False
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            if self.pc:
                await self.pc.close()

    async def listen(self):
        try:
            async for msg in self.ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    break
                self.incoming(msg.json())
        finally:
            # Home may close normally after a transient failure. Only its authenticated
            # revocation in incoming() may remove a live pairing and its outbox.
            self.stop({4402: "payment", 4429: "busy"}.get(self.ws.close_code, "offline"))
