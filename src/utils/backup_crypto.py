"""异地备份的加密（docs/OFFSITE_BACKUP.md）：加密给所有者的公钥，服务器上只有公钥，解开要所有者手里的私钥。

和 ``scripts/assistant-backup.py`` 同一套密钥（X25519 公钥 + HKDF-SHA256 + AES-256-GCM），但整个家可能有几个 GB，
不能像那个脚本一样一次读进内存加密，所以按块流式加密（STREAM 构造）：

    MAGIC(7) | 临时公钥(32) | nonce 前缀(7) | 块大小(4, 大端) | 块 0 | 块 1 | … | 最后一块

- 每块明文 ``块大小`` 字节（最后一块可以更短，也可以是 0 字节），密文多 16 字节校验码；
- 每块的 nonce = 前缀(7) + 块序号(4, 大端) + 是否最后一块(1)，附加数据是整个文件头：
  换块、删块、截掉尾巴、改文件头都解不开。
- 密钥 = HKDF(X25519(临时私钥, 所有者公钥), salt=临时公钥, info=INFO)；每份备份一个临时密钥，互不相干。

只依赖 ``cryptography``，不导入本仓库的其它模块。
"""
from __future__ import annotations

import os
import struct
from typing import BinaryIO

MAGIC = b"VOBAK2\n"
INFO = b"vortoone-offsite-backup-v2"
CHUNK = 4 * 1024 * 1024
_TAG = 16
_HEADER = len(MAGIC) + 32 + 7 + 4
_MAX_CHUNK = 64 * 1024 * 1024


class BackupCryptoError(ValueError):
    """密钥不对、文件被改过或不是这种格式；消息给人看。"""


def _primitives():
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    return hashes, serialization, X25519PrivateKey, X25519PublicKey, AESGCM, HKDF


def _key(shared: bytes, salt: bytes) -> bytes:
    hashes, _s, _x, _p, _a, HKDF = _primitives()
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=INFO).derive(shared)


def _nonce(prefix: bytes, index: int, last: bool) -> bytes:
    if index >= 2 ** 32:
        raise BackupCryptoError("备份太大，块序号用完了")
    return prefix + struct.pack(">I", index) + (b"\x01" if last else b"\x00")


def generate_keypair() -> tuple[bytes, str]:
    """新的一对钥匙：(私钥 PEM, 公钥十六进制)。私钥交给所有者自己保管，服务器上只配公钥。"""
    _h, serialization, X25519PrivateKey, _p, _a, _k = _primitives()
    private = X25519PrivateKey.generate()
    pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return pem, public.hex()


def public_key_of(private_pem: bytes) -> str:
    """私钥对应的公钥（十六进制），用来核对手里的私钥是不是配着的那把。"""
    _h, serialization, X25519PrivateKey, _p, _a, _k = _primitives()
    private = _load_private(private_pem)
    return private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()


def check_public_key(public_hex: str) -> bytes:
    raw = (public_hex or "").strip().lower()
    try:
        value = bytes.fromhex(raw)
    except ValueError:
        value = b""
    if len(value) != 32:
        raise BackupCryptoError("公钥要是 64 位十六进制（32 字节的 X25519 公钥）")
    return value


def _load_private(private_pem: bytes):
    _h, serialization, X25519PrivateKey, _p, _a, _k = _primitives()
    try:
        private = serialization.load_pem_private_key(private_pem, password=None)
    except (TypeError, ValueError) as error:
        raise BackupCryptoError("私钥读不出来：要是 offsite-keygen 生成的 PEM 文件") from error
    if not isinstance(private, X25519PrivateKey):
        raise BackupCryptoError("这不是 X25519 私钥")
    return private


def _read_exactly(source: BinaryIO, size: int) -> bytes:
    parts, left = [], size
    while left > 0:
        piece = source.read(left)
        if not piece:
            break
        parts.append(piece)
        left -= len(piece)
    return b"".join(parts)


def encrypt_stream(source: BinaryIO, target: BinaryIO, public_hex: str, *, chunk: int = CHUNK) -> int:
    """把 source 加密写进 target，返回写了多少字节。"""
    if not 1 <= chunk <= _MAX_CHUNK:
        raise BackupCryptoError("块大小不对")
    _h, serialization, X25519PrivateKey, X25519PublicKey, AESGCM, _k = _primitives()
    recipient = X25519PublicKey.from_public_bytes(check_public_key(public_hex))
    ephemeral = X25519PrivateKey.generate()
    eph_pub = ephemeral.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    prefix = os.urandom(7)
    header = MAGIC + eph_pub + prefix + struct.pack(">I", chunk)
    cipher = AESGCM(_key(ephemeral.exchange(recipient), eph_pub))
    target.write(header)
    written, index = len(header), 0
    current = _read_exactly(source, chunk)
    while True:
        following = _read_exactly(source, chunk) if len(current) == chunk else b""
        last = not following
        sealed = cipher.encrypt(_nonce(prefix, index, last), current, header)
        target.write(sealed)
        written += len(sealed)
        if last:
            return written
        current, index = following, index + 1


def decrypt_stream(source: BinaryIO, target: BinaryIO, private_pem: bytes) -> int:
    """把 source 解开写进 target，返回明文字节数。中途发现不对就抛 BackupCryptoError，target 里的不能用。"""
    from cryptography.exceptions import InvalidTag
    _h, _s, _x, X25519PublicKey, AESGCM, _k = _primitives()
    header = _read_exactly(source, _HEADER)
    if len(header) < _HEADER or not header.startswith(MAGIC):
        raise BackupCryptoError("这不是 VortoOne 的异地备份（文件头不对）")
    eph_pub = header[len(MAGIC):len(MAGIC) + 32]
    prefix = header[len(MAGIC) + 32:len(MAGIC) + 39]
    (chunk,) = struct.unpack(">I", header[len(MAGIC) + 39:])
    if not 1 <= chunk <= _MAX_CHUNK:
        raise BackupCryptoError("文件头里的块大小不对")
    private = _load_private(private_pem)
    cipher = AESGCM(_key(private.exchange(X25519PublicKey.from_public_bytes(eph_pub)), eph_pub))
    size, index = 0, 0
    current = _read_exactly(source, chunk + _TAG)
    while True:
        following = _read_exactly(source, chunk + _TAG) if len(current) == chunk + _TAG else b""
        last = not following
        try:
            plain = cipher.decrypt(_nonce(prefix, index, last), current, header)
        except InvalidTag as error:
            raise BackupCryptoError("解不开：私钥不对，或文件被改过、不完整") from error
        target.write(plain)
        size += len(plain)
        if last:
            return size
        current, index = following, index + 1


def looks_like_backup(source: BinaryIO) -> bool:
    """只看文件头：是不是这种格式、块大小合不合理。解不解得开要私钥，服务器上核不了。"""
    header = _read_exactly(source, _HEADER)
    return (len(header) == _HEADER and header.startswith(MAGIC)
            and 1 <= struct.unpack(">I", header[len(MAGIC) + 39:])[0] <= _MAX_CHUNK)
