"""An isolated TLS and WebSocket check for the desktop's local DDNS preview."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import re
import secrets
import socket
import ssl
from tempfile import NamedTemporaryFile, TemporaryDirectory
import time

import aiohttp
from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from src.gateway.ddns_registry import Registry

_NAME = re.compile(r"[a-f0-9]{20}\.home\.vortoone\.test")
_FAMILIES = {"127.0.0.1": socket.AF_INET, "::1": socket.AF_INET6}


def _contexts(hostname: str) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(minutes=5))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )
    # This context checks both the hostname and certificate, trusting only this leaf.
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client.load_verify_locations(cadata=cert.decode("ascii"))
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    # SSLContext needs a path. Remove the private PEM before opening any socket.
    with TemporaryDirectory() as directory:
        with NamedTemporaryFile(dir=directory, delete=False) as pem:
            pem.write(
                key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
            pem.write(cert)
        server.load_cert_chain(pem.name)
    return server, client


class _Resolver(aiohttp.abc.AbstractResolver):
    def __init__(self, registry: Registry, hostname: str, address: str, port: int):
        self.registry, self.hostname, self.address, self.port = registry, hostname, address, port

    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_UNSPEC):
        if (host, port) != (self.hostname, self.port):
            raise ValueError("probe_failed")
        row = await asyncio.to_thread(self.registry.resolve, host, now=int(time.time()))
        if not row or row[0] != self.address:
            raise ValueError("probe_failed")
        return [
            dict(
                hostname=host,
                host=self.address,
                port=port,
                family=_FAMILIES[self.address],
                proto=socket.IPPROTO_TCP,
                flags=socket.AI_NUMERICHOST,
            )
        ]

    async def close(self) -> None:
        pass


async def _no_redirect(*_):
    # ws_connect has no allow_redirects argument. Stop before any second hop.
    raise ValueError("probe_failed")


async def _roundtrip(registry: Registry, hostname: str, address: str):
    server, client = await asyncio.to_thread(_contexts, hostname)
    nonce = secrets.token_hex(16)

    async def check(request):
        return web.Response(text=nonce)

    async def echo(request):
        ws = web.WebSocketResponse(max_msg_size=128, receive_timeout=2)
        await ws.prepare(request)
        if await ws.receive_str() == nonce:
            await ws.send_str(nonce)
        return ws

    app = web.Application()
    app.router.add_get("/", check)
    app.router.add_get("/ws", echo)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=0.5)
    await runner.setup()
    try:
        await web.TCPSite(runner, address, 0, ssl_context=server).start()
        port = runner.addresses[0][1]
        connector = aiohttp.TCPConnector(
            ssl=client,
            resolver=_Resolver(registry, hostname, address, port),
            family=_FAMILIES[address],
            force_close=True,
            use_dns_cache=False,
        )
        trace = aiohttp.TraceConfig()
        trace.on_request_redirect.append(_no_redirect)
        async with aiohttp.ClientSession(
            connector=connector,
            trust_env=False,
            cookie_jar=aiohttp.DummyCookieJar(),
            trace_configs=[trace],
        ) as session:
            async with session.get(
                f"https://{hostname}:{port}/", allow_redirects=False
            ) as response:
                if response.status != 200 or await response.text() != nonce:
                    raise ValueError("probe_failed")
            async with session.ws_connect(f"wss://{hostname}:{port}/ws", max_msg_size=128) as ws:
                await ws.send_str(nonce)
                if await ws.receive_str() != nonce:
                    raise ValueError("probe_failed")
    finally:
        await runner.cleanup()


async def probe(registry: Registry, hostname: str, address: str) -> None:
    """Check the current lease against a temporary loopback server, never a real workspace."""
    if type(hostname) is not str or not _NAME.fullmatch(hostname):
        raise ValueError("invalid")
    if type(address) is not str or address not in _FAMILIES:
        raise ValueError("invalid")
    try:
        await asyncio.wait_for(_roundtrip(registry, hostname, address), timeout=5)
    except Exception:
        raise ValueError("probe_failed") from None
