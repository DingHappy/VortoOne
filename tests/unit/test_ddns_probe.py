"""The preview uses real loopback TLS with neither public DNS nor workspace credentials."""

import socket
import ssl
import time

import pytest
from aiohttp import web

from src.gateway import ddns_probe
from src.gateway.ddns_registry import LEASE_SECONDS, Registry


@pytest.fixture
def registry(tmp_path, monkeypatch):
    def unexpected_lookup(*args, **kwargs):
        pytest.fail("the preview called the system resolver")

    monkeypatch.setattr(socket, "getaddrinfo", unexpected_lookup)
    for name in ("HTTPS_PROXY", "WSS_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    return Registry(tmp_path / "test.db")


async def test_real_tls_and_websockets_follow_preview_address_changes(registry, monkeypatch):
    host = registry.allocate("home")
    seen = []
    resolve = registry.resolve

    def track(hostname, *, now):
        result = resolve(hostname, now=now)
        seen.append((hostname, result))
        return result

    monkeypatch.setattr(registry, "resolve", track)
    for version, address in enumerate(("127.0.0.1", "::1"), start=1):
        registry.update("home", host, address, now=int(time.time()))
        assert await ddns_probe.probe(registry, host, address) is None
        assert seen == [(host, (address, version))] * 2
        seen.clear()


@pytest.mark.parametrize("case", ["unknown", "expired", "wrong_ip", "released"])
async def test_inactive_or_wrong_lease_cannot_connect(registry, case):
    host = registry.allocate("home")
    now = int(time.time())
    if case == "expired":
        registry.update("home", host, "127.0.0.1", now=now - LEASE_SECONDS)
    elif case == "wrong_ip":
        registry.update("home", host, "::1", now=now)
    elif case == "released":
        registry.update("home", host, "127.0.0.1", now=now)
        registry.release("home")
    with pytest.raises(ValueError, match="^probe_failed$"):
        await ddns_probe.probe(registry, host, "127.0.0.1")


async def test_only_synthetic_names_and_loopback_literals_allowed(registry, monkeypatch):
    async def never_bound(*args):
        pytest.fail("attempted to open a socket")

    monkeypatch.setattr(ddns_probe, "_roundtrip", never_bound)
    host = registry.allocate("home")
    for address in ("127.0.0.2", "localhost", "0.0.0.0", "192.168.1.1", "::", None):
        with pytest.raises(ValueError, match="^invalid$"):
            await ddns_probe.probe(registry, host, address)
    for invalid in ("other.home.vortoone.test", host + ".net", host + "\n", "localhost", None):
        with pytest.raises(ValueError, match="^invalid$"):
            await ddns_probe.probe(registry, invalid, "127.0.0.1")


@pytest.mark.parametrize("case", ["untrusted", "wrong_name"])
async def test_tls_still_requires_the_expected_certificate_and_name(registry, monkeypatch, case):
    host = registry.allocate("home")
    registry.update("home", host, "127.0.0.1", now=int(time.time()))
    server, client = ddns_probe._contexts(host if case == "untrusted" else "wrong.example.test")
    assert client.verify_mode == ssl.CERT_REQUIRED and client.check_hostname
    if case == "untrusted":
        _, client = ddns_probe._contexts(host)
    monkeypatch.setattr(ddns_probe, "_contexts", lambda _: (server, client))
    with pytest.raises(ValueError, match="^probe_failed$"):
        await ddns_probe.probe(registry, host, "127.0.0.1")


async def test_websocket_redirect_cannot_trigger_another_request(registry, monkeypatch):
    host = registry.allocate("home")
    registry.update("home", host, "127.0.0.1", now=int(time.time()))
    attempts = []
    resolve = registry.resolve

    def track(hostname, *, now):
        attempts.append(hostname)
        return resolve(hostname, now=now)

    async def redirect(self, request):
        raise web.HTTPTemporaryRedirect(location="/")

    monkeypatch.setattr(registry, "resolve", track)
    monkeypatch.setattr(web.WebSocketResponse, "prepare", redirect)
    with pytest.raises(ValueError, match="^probe_failed$"):
        await ddns_probe.probe(registry, host, "127.0.0.1")
    assert attempts == [host, host]


async def test_missing_echo_fails_even_after_valid_https_and_ws_handshake(registry, monkeypatch):
    host = registry.allocate("home")
    registry.update("home", host, "127.0.0.1", now=int(time.time()))
    send = web.WebSocketResponse.send_str
    sent = []

    async def wrong_reply(self, data):
        sent.append(data)
        await send(self, "wrong")

    monkeypatch.setattr(web.WebSocketResponse, "send_str", wrong_reply)
    with pytest.raises(ValueError, match="^probe_failed$"):
        await ddns_probe.probe(registry, host, "127.0.0.1")
    assert len(sent) == 1
