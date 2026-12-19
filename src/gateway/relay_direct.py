"""One authenticated browser ↔ Home WebRTC data channel, negotiated over the paired socket.

The browser is the offerer. The only traffic here is the same ordered, sealed envelopes as
on the socket. No listening HTTP server, media tracks, TURN credentials or address book.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from importlib.util import find_spec
import json
import os
import re
import time

_MAX_INBOUND = 17 * 1024
_PART = 12 * 1024  # fits even browsers with conservative SCTP message limits


def available() -> bool:
    return find_spec("aiortc") is not None


def ice_servers(origin: str) -> list[dict[str, str]]:
    """Use only the host's STUN setting. Never accept server URLs from a remote offer."""
    if not origin.startswith("https://"):
        return []  # loopback development and hermetic pairing tests
    url = os.getenv("VORTOONE_STUN_URL", "stun:stun.cloudflare.com:3478").strip()
    if not re.fullmatch(r"stun:[a-zA-Z0-9.-]{1,253}(?::[1-9][0-9]{0,4})?", url):
        return []
    return [{"urls": url}]


def valid_offer(sdp: str) -> bool:
    if not isinstance(sdp, str) or len(sdp) > 10_240:
        return False
    lines = sdp.splitlines()
    media = [line for line in lines if line.startswith("m=")]
    return (len(media) == 1 and media[0].startswith("m=application ")
            and "webrtc-datachannel" in media[0] and "a=ice-lite" not in lines
            and sum(line.startswith("a=candidate:") for line in lines) <= 32)


class DirectChannel:
    def __init__(self, receive: Callable[[dict], Awaitable[None]]) -> None:
        self._receive = receive
        self._pc = self._dc = None
        self._reader: asyncio.Task | None = None
        self._incoming: asyncio.Queue[str | None] = asyncio.Queue(8)
        self._closed = False

    async def answer(self, sdp: str, servers: list[dict[str, str]]) -> str:
        if self._pc or self._closed or not valid_offer(sdp):
            raise ValueError("invalid_offer")
        # Loading the optional native library can take a while on first use.
        import aiortc

        config = aiortc.RTCConfiguration(iceServers=[aiortc.RTCIceServer(**row) for row in servers])
        pc = self._pc = aiortc.RTCPeerConnection(config)

        @pc.on("datachannel")
        def opened(channel):
            if (self._closed or self._dc or channel.label != "vortoone" or not channel.ordered
                    or channel.maxPacketLifeTime is not None or channel.maxRetransmits is not None):
                channel.close()
                return
            self._dc = channel
            channel.on("message", self._enqueue)
            channel.on("close", lambda: self._enqueue(None))

        @pc.on("connectionstatechange")
        def changed():
            if pc.connectionState in {"failed", "closed"}:
                self._enqueue(None)

        await pc.setRemoteDescription(aiortc.RTCSessionDescription(sdp=sdp, type="offer"))
        await pc.setLocalDescription(await pc.createAnswer())
        self._reader = asyncio.create_task(self._read())
        return pc.localDescription.sdp

    def _enqueue(self, data) -> None:
        if self._closed:
            return
        if self._incoming.full():
            self._incoming.get_nowait()
            data = None
        self._incoming.put_nowait(data if isinstance(data, str) and len(data) <= _MAX_INBOUND else None)

    async def _read(self) -> None:
        start, count = time.monotonic(), 0
        try:
            # Reclaim unused offers. Once used, the authenticated Home socket and
            # peer lifecycle own cleanup, even when a background tab stops polling.
            first = True
            while not self._closed:
                data = await asyncio.wait_for(self._incoming.get(), 20) if first else await self._incoming.get()
                first = False
                if data is None:
                    return
                if time.monotonic() - start >= 10:
                    start, count = time.monotonic(), 0
                count += 1
                if count > 80:
                    return
                packet = json.loads(data)
                if not isinstance(packet, dict) or packet.keys() != {"box"}:
                    return
                await self._receive(packet)
        except (ValueError, RecursionError, asyncio.TimeoutError, ConnectionError):
            pass
        finally:
            await self.close()

    def send(self, packet: dict) -> None:
        dc = self._dc
        if self._closed or not dc or dc.readyState != "open" or dc.bufferedAmount > 512 * 1024:
            raise ConnectionError("direct_unavailable")
        raw = json.dumps(packet, separators=(",", ":"))
        for pos in range(0, len(raw), _PART):
            dc.send(("1" if pos + _PART >= len(raw) else "0") + raw[pos:pos + _PART])

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._reader and self._reader is not asyncio.current_task():
            self._reader.cancel()
        if self._pc is not None:
            await self._pc.close()
