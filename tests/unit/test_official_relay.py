"""Local relay management and browser pairing, using only in-memory frames and a temporary Home."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import secrets
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from src.agents.principal import OWNER, Principal
from src.gateway import official_relay as relay
from src.gateway.relay_pairing import decode, encode, new_key
from src.utils.ids import workspace_owner_id
from src.workflow.members.channels import TeamChannels
from tests.unit.test_member_agents import TOKEN, _join, home  # noqa: F401
from tests.unit.test_team_channels import _create

ROUTE = "a" * 32
HOME_TOKEN = "b" * 64


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(relay, "_hosts", {})

    def no_network(*args, **kwargs):
        pytest.fail("Relay management must be tested without an external connection")

    monkeypatch.setattr(relay.aiohttp, "ClientSession", no_network)


class Socket:
    def __init__(self):
        self.sent = []
        self.closed = True

    async def send_json(self, frame):
        self.sent.append(frame)

    async def feed(self, manager, frame):
        self.closed = False
        self.frame = frame
        await manager._listen(self)

    async def receive_json(self):
        self.closed = True
        return self.frame

    def permits(self):
        return next(f["hashes"] for f in reversed(self.sent) if f["type"] == "permits")


def online(root, channel):
    manager = relay.home(root)
    manager._save({"route": ROUTE, "token": HOME_TOKEN, "private": new_key(),
                   "channels": [channel], "devices": {}})
    manager.socket = Socket()
    manager.status = "online"
    return manager


@pytest.fixture
def local(tmp_path):
    root = str(tmp_path)
    owner = Principal(OWNER, workspace_owner_id(root), root)
    channels = TeamChannels(root, owner.id)
    grant = channels.create(owner, "研发", "", "private", [], [])["id"]
    other = channels.create(owner, "未分享", "", "public", [], [])["id"]
    return online(root, grant), channels, owner, grant, other


async def action(manager, op, item="", kind="self"):
    return await manager.change(op, [], ids=[], item=item, kind=kind)


async def invite(manager, kind="self"):
    link = urlsplit(await action(manager, "invite", kind=kind))
    assert link.path == f"/connect/h/{ROUTE}" and not link.query
    secret = decode(parse_qs(link.fragment)["invite"][0], 43)
    permit = hashlib.sha256(b"connect/permit:" + secret).hexdigest()
    assert hashlib.sha256(permit.encode()).hexdigest() in manager.socket.permits()
    assert encode(secret) not in json.dumps(manager.view([]))
    assert encode(secret) not in manager.path.read_text()
    return secret


class Browser:
    """Derive the browser side from the wire challenge, never from Link's private state."""

    def __init__(self, manager, key=None):
        self.manager = manager
        self.ws = manager.socket
        self.client = secrets.token_hex(16)
        self.key = key or ec.generate_private_key(ec.SECP256R1())
        self.public = self.key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        self.device = hashlib.sha256(self.public).hexdigest()
        self.sent = self.received = 0

    async def start(self, *, subject="1", owner=True):
        await self.ws.feed(self.manager, {"type": "open", "id": self.client, "subject": subject,
                                          "email": f"account{subject}@example.com", "owner": owner})
        nonce = secrets.token_bytes(32)
        await self.receive({"key": encode(self.public), "nonce": encode(nonce)})
        challenge = self.ws.sent[-1]["payload"]
        remote = decode(challenge["key"], 87)
        peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), remote)
        material = HKDF(algorithm=hashes.SHA256(), length=100,
                        salt=nonce + decode(challenge["nonce"], 43),
                        info=b"vortoone/connect/v1:" + ROUTE.encode() + self.public + remote
                        ).derive(self.key.exchange(ec.ECDH(), peer))
        self.tx, self.rx = AESGCM(material[:32]), AESGCM(material[32:64])
        self.binding = material[64:96]
        self.code = str(int.from_bytes(material[96:], "big") % 100_000_000).zfill(8)

    async def receive(self, payload):
        await self.ws.feed(self.manager, {"type": "data", "id": self.client, "payload": payload})

    def packet(self, request):
        body = self.tx.encrypt(self.sent.to_bytes(12, "big"), json.dumps(request).encode(), None)
        self.sent += 1
        return {"box": encode(body)}

    def reply(self):
        frame = next(f for f in reversed(self.ws.sent) if f.get("id") == self.client and f["type"] == "data")
        box = decode(frame["payload"]["box"], 288 * 1024)
        raw = self.rx.decrypt(self.received.to_bytes(12, "big"), box, None)
        self.received += 1
        return json.loads(raw)

    async def join(self, secret=b"", **identity):
        await self.start(**identity)
        proof = encode(hmac.digest(secret, self.binding, "sha256"))
        await self.receive(self.packet({"op": "join", "proof": proof, "device": "iphone"}))

    def assert_closed(self):
        assert self.client not in self.manager.peers
        assert {"type": "close", "id": self.client} in self.ws.sent


async def test_management_needs_direct_local_owner_and_never_discloses_saved_secrets(home):
    path = home["base"] + "/official-relay"
    channel = _create(home, "商议").rsplit("/", 1)[1]
    member = _join(home)
    cookies = "; ".join(f"{name}={value}" for name, value in member.cookies.items())
    auth = {"Authorization": f"Bearer {TOKEN}"}
    direct = httpx.ASGITransport(app=home["app"], client=("127.0.0.1", 49001))
    remote = httpx.ASGITransport(app=home["app"], client=("192.0.2.10", 49002))
    async with (httpx.AsyncClient(transport=direct, base_url="http://127.0.0.1") as local_client,
                httpx.AsyncClient(transport=remote, base_url="http://127.0.0.1") as remote_client):
        for client, headers in (
            (local_client, {}), (local_client, {"Cookie": cookies}),
            (local_client, {**auth, "Forwarded": "for=127.0.0.1"}),
            (local_client, {**auth, "X-Forwarded-For": "127.0.0.1"}),
            (local_client, {**auth, "Origin": "https://unrelated.invalid"}), (remote_client, auth),
        ):
            assert (await client.get(path, headers=headers)).status_code in {401, 403}
            response = await client.post(path, headers=headers, json={"action": "stop"})
            assert response.status_code in {401, 403}
        assert not relay._hosts
        assert (await local_client.get(path, headers=auth)).json()["status"] == "off"
        for ids in ([], [home["channel"]], [channel, "unknown"]):
            response = await local_client.post(path, headers=auth, json={"action": "start", "channelIds": ids})
            assert response.status_code == 409
        manager = online(home["root"], channel)
        response = await local_client.post(path, headers=auth, json={"action": "invite", "kind": "member"})
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert response.json()["url"].startswith(f"{relay.ORIGIN}/connect/h/{ROUTE}#invite=")
        latest = await local_client.get(path, headers=auth)
        assert latest.headers["cache-control"] == "no-store"
        assert latest.json()["url"] == "" and latest.json()["channelIds"] == [channel]
        assert channel in {row["id"] for row in latest.json()["channels"]}
        for value in (HOME_TOKEN, manager.record["private"], encode(manager.invite["secret"])):
            assert value not in latest.text


@pytest.mark.parametrize("kind,subject", [("self", "1"), ("member", "2")])
async def test_one_use_invite_local_confirmation_reconnect_and_revoke(local, kind, subject):
    manager, channels, owner, channel, other = local
    identity = {"subject": subject, "owner": kind == "self"}
    secret = await invite(manager, kind)
    device = Browser(manager)
    await device.join(secret, **identity)
    assert device.reply() == {"type": "pairing"}
    assert manager.socket.permits() == [] and not manager.record["devices"]
    assert manager.view([])["pending"] == [{
        "id": device.client, "name": "iPhone", "email": f"account{subject}@example.com",
        "code": device.code, "kind": kind,
    }]
    reuse = Browser(manager)
    await reuse.join(secret, **identity)
    assert reuse.reply() == {"type": "denied"}
    reuse.assert_closed()

    await action(manager, "approve", device.client)
    ready = device.reply()
    assert ready["type"] == "ready" and len(ready["permit"]) == 64
    assert manager.socket.permits() == [hashlib.sha256(ready["permit"].encode()).hexdigest()]
    assert manager.path.stat().st_mode & 0o777 == 0o600
    assert ready["permit"] not in manager.path.read_text()
    assert manager.view([])["devices"] == [{"id": device.device, "name": "iPhone",
                                           "kind": kind, "email": f"account{subject}@example.com"}]
    record = manager.record["devices"][device.device]
    assert record["subject"] == subject and record["kind"] == kind
    assert bool(record["member"]) == (kind == "member")
    await device.receive(device.packet({"op": "channels"}))
    assert device.reply() == {"result": {"channels": [{"id": channel, "name": "研发"}]}}
    await device.receive(device.packet({"op": "messages", "channelId": other}))
    assert device.reply() == {"error": "unavailable"}
    await device.receive(device.packet({"op": "send", "text": "已阅", "clientId": "receipt", "channelId": channel}))
    assert "result" in device.reply()
    assert channels.messages(owner, channel)[0]["author"]["id"] == (record["member"] or owner.id)

    for wrong in ({**identity, "owner": not identity["owner"]}, {**identity, "subject": "3"}):
        foreign = Browser(manager, device.key)
        await foreign.join(**wrong)
        foreign.assert_closed()
    resumed = Browser(manager, device.key)
    await resumed.join(**identity)
    assert resumed.reply() == {"type": "ready", "permit": ""}
    await action(manager, "revoke", device.device)
    for current in (device, resumed):
        assert current.reply() == {"type": "revoked"}
        current.assert_closed()
    assert not manager.record["devices"] and manager.socket.permits() == []
    revoked = Browser(manager, device.key)
    await revoked.join(**identity)
    assert revoked.reply() == {"type": "denied"}
    revoked.assert_closed()


async def test_wrong_role_forgery_expiry_and_local_denial(local):
    manager = local[0]
    secret = await invite(manager)
    for proof, owner in ((secret, False), (secrets.token_bytes(32), True)):
        bad = Browser(manager)
        await bad.join(proof, owner=owner)
        assert bad.reply() == {"type": "denied"}
        bad.assert_closed()
        assert manager.invite and not manager.view([])["pending"]
    manager.invite["until"] = 0
    late = Browser(manager)
    await late.join(secret)
    late.assert_closed()
    assert manager.socket.permits() == []
    for decision in ("reject", "timeout", "early_request"):
        device = Browser(manager)
        await device.join(await invite(manager))
        assert device.reply()["type"] == "pairing"
        if decision == "reject":
            await action(manager, "reject", device.client)
            assert device.reply()["type"] == "denied"
        elif decision == "timeout":
            manager.peers[device.client]["deadline"] = 0
            with pytest.raises(ValueError, match="not_pending"):
                await action(manager, "approve", device.client)
            await manager.socket.feed(manager, {"type": "close", "id": "unrelated"})
            assert device.reply()["type"] == "expired"
        else:
            await device.receive(device.packet({"op": "channels"}))
        device.assert_closed()
    assert not manager.record["devices"]


async def test_encrypted_frames_reject_tampering_replay_and_wrong_session(local):
    manager, channels, owner, channel, _ = local
    device = Browser(manager)
    await device.join(await invite(manager))
    await action(manager, "approve", device.client)
    request = device.packet({"op": "send", "channelId": channel, "clientId": "sent-1", "text": "hello"})
    await device.receive(request)
    assert len(channels.messages(owner, channel)) == 1
    await device.receive(request)
    device.assert_closed()
    for tamper in (False, True):
        resumed = Browser(manager, device.key)
        await resumed.join()
        assert resumed.reply()["type"] == "ready"
        if tamper:
            raw = decode(resumed.packet({"op": "channels"})["box"], 16384)
            await resumed.receive({"box": encode(bytes([raw[0] ^ 1]) + raw[1:])})
        else:
            await resumed.receive(request)
        resumed.assert_closed()
    assert len(channels.messages(owner, channel)) == 1


async def test_stopping_removes_local_grants_before_offline_deregistration_and_restores_retry(local, monkeypatch):
    manager = local[0]
    device = Browser(manager)
    await device.join(await invite(manager))
    await action(manager, "approve", device.client)
    await invite(manager)
    attempts = []

    async def disable(self, op, token="", **kwargs):
        attempts.append((op, token))
        if len(attempts) == 1:
            raise OSError("offline")
        return {}

    monkeypatch.setattr(relay.RelayHome, "_post", disable)
    await action(manager, "stop")
    try:
        assert not manager.invite and not manager.peers and not manager.view([])["enabled"]
        assert json.loads(manager.path.read_text()) == {"route": ROUTE, "token": HOME_TOKEN, "disabled": True}
        await asyncio.sleep(0)
        assert attempts == [("disable", HOME_TOKEN)]
    finally:
        await manager.halt()
    restarted = relay.RelayHome(manager.root)
    restarted.resume()
    try:
        await asyncio.wait_for(restarted.task, timeout=2)
        assert attempts == [("disable", HOME_TOKEN)] * 2
        assert restarted.record == {} and json.loads(manager.path.read_text()) == {}
    finally:
        await restarted.halt()


async def test_a_second_pending_pairing_cannot_replace_the_same_device_under_a_different_identity(local):
    manager = local[0]
    own = Browser(manager)
    await own.join(await invite(manager))
    other = Browser(manager, own.key)
    await other.join(await invite(manager, "member"), subject="2", owner=False)
    assert len(manager.view([])["pending"]) == 2
    await action(manager, "approve", own.client)
    before = manager.path.read_bytes()
    with pytest.raises(ValueError, match="already_paired"):
        await action(manager, "approve", other.client)
    assert manager.path.read_bytes() == before and manager.record["devices"][own.device]["subject"] == "1"
    await action(manager, "revoke", own.device)
    own.assert_closed()
    other.assert_closed()
    with pytest.raises(ValueError, match="not_pending"):
        await action(manager, "approve", other.client)


async def test_invalid_open_cannot_escalate_or_replace_a_connection(local):
    manager = local[0]
    frame = {"type": "open", "id": "connection", "owner": False, "subject": "2", "email": "guest@example.com"}
    for invalid in ({"owner": "false"}, {"owner": 1}, {"subject": None}, {"email": ["guest@example.com"]}):
        await manager.socket.feed(manager, {**frame, **invalid})
        assert not manager.peers
        assert manager.socket.sent[-1] == {"type": "close", "id": "connection"}
    await manager.socket.feed(manager, frame)
    assert manager.peers["connection"]["kind"] == "member"
    await manager.socket.feed(manager, {**frame, "owner": True})
    assert not manager.peers


async def test_enrollment_uses_same_secret_after_a_lost_poll_reply_and_persists_only_the_grant(tmp_path, monkeypatch):
    manager = relay.home(str(tmp_path))
    sent = []
    connect_started = asyncio.Event()
    sleep = asyncio.sleep

    async def quick_sleep(delay):
        await sleep(0)

    async def post(op, **kwargs):
        sent.append((op, kwargs))
        if op == "link":
            return {"code": "SYNTHETIC", "secret": "single-enrollment-secret"}
        if len(sent) == 2:
            raise asyncio.TimeoutError
        if len(sent) == 3:
            return {"pending": True}
        return {"route": ROUTE, "token": HOME_TOKEN}

    class StopBeforeConnection:
        async def __aenter__(self):
            connect_started.set()
            await asyncio.Event().wait()

        async def __aexit__(self, *args):
            pass

    monkeypatch.setattr(manager, "_post", post)
    monkeypatch.setattr(relay.asyncio, "sleep", quick_sleep)
    monkeypatch.setattr(relay.aiohttp, "ClientSession", StopBeforeConnection)
    await manager.change("start", [{"id": "dev"}], ids=["dev", "dev"], item="", kind="")
    try:
        view = manager.view([])
        assert view["linkCode"] == "SYNTHETIC" and view["status"] == "linking"
        assert "single-enrollment-secret" not in json.dumps(view)
        await asyncio.wait_for(connect_started.wait(), timeout=2)
        assert sent == [("link", {})] + [("poll", {"secret": "single-enrollment-secret"})] * 3
        assert manager.view([])["linkCode"] == ""
        assert manager.record["channels"] == ["dev"]
        assert manager.record["route"] == ROUTE and manager.record["token"] == HOME_TOKEN
        assert "single-enrollment-secret" not in manager.path.read_text()
    finally:
        await manager.halt()


async def test_failed_device_save_undoes_new_membership_and_allows_retry(local, monkeypatch):
    from src.workflow.members.accounts import MemberAccounts

    manager, channels, _, _, _ = local
    before = channels.registry.snapshot()["members"]
    old = manager.path.read_bytes()
    device = Browser(manager)
    await device.join(await invite(manager, "member"), subject="20", owner=False)
    assert device.reply()["type"] == "pairing"

    def unavailable(_):
        raise OSError("simulated write failure")

    with monkeypatch.context() as failing:
        failing.setattr(manager, "_save", unavailable)
        with pytest.raises(ValueError):
            await action(manager, "approve", device.client)
    assert not manager.record["devices"] and not manager.socket.permits()
    assert channels.registry.snapshot()["members"] == before
    assert MemberAccounts(manager.root).account_with_email("account20@example.com") is None
    assert manager.path.read_bytes() == old
    await action(manager, "approve", device.client)
    assert device.reply()["type"] == "ready"
    assert len(channels.registry.snapshot()["members"]) == len(before) + 1
