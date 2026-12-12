"""Encrypted, ordered frames for a single browser ↔ Home connection.

Static P-256 keys are local to a single route. Fresh nonces and direction-specific
keys prevent replay across connections. An unpaired device also proves knowledge
of the one-time invitation, then waits for an explicit local confirmation.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


def encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode(value: str, limit: int) -> bytes:
    if not isinstance(value, str) or not 1 <= len(value) <= limit:
        raise ValueError("bad encoding")
    raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    if encode(raw) != value:
        raise ValueError("non-canonical encoding")
    return raw


def new_key() -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    return encode(key.private_numbers().private_value.to_bytes(32, "big"))


class Link:
    def __init__(self, route: str, secret: str, hello: dict):
        private = ec.derive_private_key(int.from_bytes(decode(secret, 43), "big"), ec.SECP256R1())
        remote = decode(hello["key"], 87)
        nonce = decode(hello["nonce"], 43)
        if len(remote) != 65 or len(nonce) != 32:
            raise ValueError("bad hello")
        peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), remote)
        public = private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        salt = secrets.token_bytes(32)
        info = b"vortoone/connect/v1:" + route.encode("ascii") + remote + public
        self.challenge = {"key": encode(public), "nonce": encode(salt)}
        material = HKDF(algorithm=hashes.SHA256(), length=100, salt=nonce + salt, info=info).derive(
            private.exchange(ec.ECDH(), peer))
        self._rx = AESGCM(material[:32])
        self._tx = AESGCM(material[32:64])
        self._binding = material[64:96]
        self.code = str(int.from_bytes(material[96:], "big") % 100_000_000).zfill(8)
        self.device = hashlib.sha256(remote).hexdigest()
        self._read = self._sent = 0

    def verifies(self, invitation: bytes, proof: str) -> bool:
        return bool(invitation) and hmac.compare_digest(
            encode(hmac.digest(invitation, self._binding, "sha256")), proof)

    def seal(self, payload: dict) -> dict:
        plain = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        if len(plain) > 200 * 1024:
            raise ValueError("too large")
        data = self._tx.encrypt(self._sent.to_bytes(12, "big"), plain, None)
        self._sent += 1
        return {"box": encode(data)}

    def open(self, packet: dict) -> dict:
        raw = self._rx.decrypt(self._read.to_bytes(12, "big"), decode(packet["box"], 16384), None)
        self._read += 1
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("bad frame")
        return payload
