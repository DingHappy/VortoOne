"""凭据加密存储（docs/CREDENTIAL_ENCRYPTION.md，主人 2026-12-14 定）。

VortoOne 要拿去给别的服务看的凭据，存盘时用主密钥加密：AES-256-GCM，整份文件一个密文。
主密钥在家目录外：``VORTOONE_MASTER_KEY_FILE`` 指向的钥匙文件（服务器装在 ``<安装目录>/master.key``，
Docker 在 ``/data/master.key``），或宿主从系统钥匙串里取出来放进 ``VORTOONE_MASTER_KEY``。两个都没配就不加密，
文件照旧是 0600 的明文——开发和测试环境就是这样。

文件格式：``VOSEC1\\n`` + 8 字节钥匙编号 + 12 字节随机数 + 密文。文件头、钥匙编号和用途（文件名）都进附加数据：
拿另一个文件的密文换进来解不开；钥匙不对时按编号直接说「钥匙不对」，不和「文件坏了」混在一起。

本模块是下层工具：只依赖标准库和 ``cryptography``，不导入 web/workflow/gateway。
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import stat
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

MAGIC = b"VOSEC1\n"
_KEY_ID_BYTES = 8
_NONCE_BYTES = 12
KEY_BYTES = 32
_MAX_FILE = 16 * 1024 * 1024

# 家里登记在册、要加密的凭据文件（相对状态目录 .vortoone）：文件名就是用途。新加的凭据文件登记在这里，
# 启动时的迁移和 secrets-status 都按这张表走。
# 连接器令牌（~/.vortoone/connectors/*.token）不在表里：它在系统用户的主目录下，同一个系统用户的服务器安装和
# Desktop 共用，而两边的主密钥不同，一边加密了另一边就读不出来。见 docs/CREDENTIAL_ENCRYPTION.md。
SEALED_STATE_FILES = ("model_credentials.json", "provider_keys.json", "members/mailboxes.json")

_LOCK = threading.Lock()


class SecretBoxError(RuntimeError):
    """加密过的凭据读不出来。``code`` 给界面和状态分辨：key_missing / wrong_key / damaged / bad_key。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ── 主密钥 ────────────────────────────────────────────────────────────────────────────────────────────

def key_file() -> Optional[Path]:
    raw = os.environ.get("VORTOONE_MASTER_KEY_FILE", "").strip()
    return Path(raw).expanduser() if raw else None


def configured() -> bool:
    """配了主密钥的位置（文件或者钥匙本身）：配了就加密。"""
    return bool(os.environ.get("VORTOONE_MASTER_KEY", "").strip()) or key_file() is not None


def _decode(text: str) -> bytes:
    try:
        key = base64.b64decode(text.strip(), validate=True)
    except (binascii.Error, ValueError) as error:
        raise SecretBoxError("bad_key", "主密钥格式不对：应当是 32 字节的 base64") from error
    if len(key) != KEY_BYTES:
        raise SecretBoxError("bad_key", "主密钥格式不对：应当是 32 字节的 base64")
    return key


def _read_key_file(path: Path) -> bytes:
    try:
        info = path.lstat()
    except FileNotFoundError as error:
        raise SecretBoxError("key_missing", f"主密钥文件不在：{path}") from error
    if not stat.S_ISREG(info.st_mode):
        raise SecretBoxError("bad_key", f"主密钥文件要是普通文件，不能是链接或目录：{path}")
    if hasattr(os, "getuid") and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise SecretBoxError("bad_key", f"主密钥文件要是本人所有、权限 600：{path}")
    if info.st_size > 256:
        raise SecretBoxError("bad_key", "主密钥文件太大，不像一把钥匙")
    return _decode(path.read_text(encoding="ascii", errors="replace"))


def load_key() -> Optional[bytes]:
    """当前的主密钥；没配返回 None。配了但读不出来抛 SecretBoxError。"""
    inline = os.environ.get("VORTOONE_MASTER_KEY", "").strip()
    if inline:
        return _decode(inline)
    path = key_file()
    return None if path is None else _read_key_file(path)


def key_id(key: bytes) -> bytes:
    return hashlib.sha256(b"vortoone-master-key-id\0" + key).digest()[:_KEY_ID_BYTES]


def create_key_file(path: Path) -> None:
    """在 ``path`` 生成一把新钥匙（0600，已有文件绝不覆盖）。所在目录要已经存在。"""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(base64.b64encode(os.urandom(KEY_BYTES)).decode("ascii") + "\n")


# ── 加密与解密 ────────────────────────────────────────────────────────────────────────────────────────

def _aesgcm(key: bytes):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    return AESGCM(key)


def _aad(kid: bytes, purpose: str) -> bytes:
    return MAGIC + kid + purpose.encode("utf-8")


def is_sealed(blob: bytes) -> bool:
    return blob.startswith(MAGIC)


def seal(data: bytes, key: bytes, purpose: str) -> bytes:
    kid = key_id(key)
    nonce = os.urandom(_NONCE_BYTES)
    return MAGIC + kid + nonce + _aesgcm(key).encrypt(nonce, data, _aad(kid, purpose))


def open_sealed(blob: bytes, key: Optional[bytes], purpose: str) -> bytes:
    from cryptography.exceptions import InvalidTag
    if not is_sealed(blob) or len(blob) < len(MAGIC) + _KEY_ID_BYTES + _NONCE_BYTES + 16:
        raise SecretBoxError("damaged", "加密的凭据文件不完整")
    head = len(MAGIC)
    kid = blob[head:head + _KEY_ID_BYTES]
    nonce = blob[head + _KEY_ID_BYTES:head + _KEY_ID_BYTES + _NONCE_BYTES]
    if key is None:
        raise SecretBoxError("key_missing", "凭据是加密的，但没配主密钥（VORTOONE_MASTER_KEY_FILE）")
    if kid != key_id(key):
        raise SecretBoxError("wrong_key", "凭据是用另一把主密钥加密的：主密钥不对")
    try:
        return _aesgcm(key).decrypt(nonce, blob[head + _KEY_ID_BYTES + _NONCE_BYTES:], _aad(kid, purpose))
    except InvalidTag as error:
        raise SecretBoxError("damaged", "加密的凭据文件被改过或者坏了") from error


# ── 凭据文件 ──────────────────────────────────────────────────────────────────────────────────────────

def _read_bytes(path: Path) -> Optional[bytes]:
    try:
        with path.open("rb") as handle:
            blob = handle.read(_MAX_FILE + 1)
    except FileNotFoundError:
        return None
    if len(blob) > _MAX_FILE:
        raise SecretBoxError("damaged", "凭据文件太大")
    return blob


def read_json(path: Path, purpose: Optional[str] = None) -> Optional[Any]:
    """读一份凭据 JSON：密文就解开，明文（还没迁移的、没配主密钥的）照读。文件不在返回 None。

    密文读不出来（钥匙不在、不对、文件坏了）抛 SecretBoxError；明文 JSON 坏了抛 ValueError，和原来一样。"""
    blob = _read_bytes(path)
    if blob is None:
        return None
    if is_sealed(blob):
        blob = open_sealed(blob, load_key(), purpose or path.name)
    return json.loads(blob.decode("utf-8"))


def write_json(path: Path, data: Any, purpose: Optional[str] = None) -> None:
    """写一份凭据 JSON（0600，原子替换）：配了主密钥就加密。

    原来是密文、现在的钥匙解不开的（没配、不对），拒绝写（抛 SecretBoxError）：不能用明文或新钥匙的密文
    把还能用旧钥匙解开的凭据冲掉。"""
    key = load_key()
    before = _read_bytes(path) or b""
    if is_sealed(before):
        if key is None:
            raise SecretBoxError("key_missing", "凭据是加密的，但没配主密钥，不改动")
        if before[len(MAGIC):len(MAGIC) + _KEY_ID_BYTES] != key_id(key):
            raise SecretBoxError("wrong_key", "凭据是用另一把主密钥加密的，不改动")
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    if key is not None:
        body = seal(body, key, purpose or path.name)
    _replace(path, body)


def _replace(path: Path, body: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


# ── 启动时：生成钥匙、迁移明文；状态 ───────────────────────────────────────────────────────────────────

def _state_files(root: str) -> List[Path]:
    from src.utils.state_dir import state_dir
    base = state_dir(root)
    return [base / name for name in SEALED_STATE_FILES]


def _kinds(root: str) -> Dict[str, str]:
    """每个登记的凭据文件现在是什么：absent / plain / sealed。"""
    result = {}
    for path in _state_files(root):
        try:
            blob = _read_bytes(path)
        except SecretBoxError:
            blob = MAGIC
        result[path.name] = "absent" if blob is None else ("sealed" if is_sealed(blob) else "plain")
    return result


def prepare(root: str) -> Dict[str, Any]:
    """服务启动时跑一次：需要时生成钥匙，把还是明文的凭据加密。返回 ``status``。

    钥匙文件不在时，只有家里还没有任何密文才生成新钥匙；有密文就报 key_missing，不动任何文件。"""
    with _LOCK:
        if not configured():
            return status(root)
        path = key_file()
        if (path is not None and not os.environ.get("VORTOONE_MASTER_KEY", "").strip()
                and not path.exists() and "sealed" not in _kinds(root).values()):
            try:
                create_key_file(path)
            except FileExistsError:
                pass
            except OSError as error:
                return {**status(root), "problem": f"主密钥文件建不出来：{error}"}
        try:
            key = load_key()
        except SecretBoxError:
            return status(root)
        assert key is not None
        for target in _state_files(root):
            try:
                blob = _read_bytes(target)
            except SecretBoxError:
                continue
            if blob is None or is_sealed(blob):
                continue
            try:
                json.loads(blob.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue                       # 明文本身坏了：留给原来的「读不出来」处理，不加密一份坏数据
            _replace(target, seal(blob, key, target.name))
        return status(root)


def status(root: str) -> Dict[str, Any]:
    """凭据加密的状态：off（没配）/ on / key_missing / wrong_key / bad_key，以及每个文件是密文还是明文。

    不给钥匙，也不给钥匙编号以外的任何东西。"""
    kinds = _kinds(root)
    result: Dict[str, Any] = {"state": "off", "keyFile": str(key_file() or ""), "files": kinds, "problem": ""}
    if not configured():
        if "sealed" in kinds.values():              # 原来配过、现在没配：凭据读不出来，不能报「没开」
            return {**result, "state": "key_missing", "problem": "凭据是加密的，但没配主密钥"}
        return result
    try:
        key = load_key()
    except SecretBoxError as error:
        return {**result, "state": error.code, "problem": str(error)}
    assert key is not None
    kid = key_id(key)
    for path in _state_files(root):
        if kinds[path.name] != "sealed":
            continue
        blob = _read_bytes(path) or b""
        if blob[len(MAGIC):len(MAGIC) + _KEY_ID_BYTES] != kid:
            return {**result, "state": "wrong_key", "problem": f"{path.name} 是用另一把主密钥加密的"}
    return {**result, "state": "on"}


# ── 主密钥找不回来时：把读不出来的凭据挪开，重新填 ─────────────────────────────────────────────────────────

ASIDE_DIR = "unreadable-credentials"


def _current_key() -> Optional[bytes]:
    try:
        return load_key()
    except SecretBoxError:
        return None


def unreadable(root: str) -> List[str]:
    """现在的钥匙解不开的凭据文件（相对状态目录）：钥匙不在、不对，或者文件坏了。"""
    key = _current_key()
    found = []
    for name, path in zip(SEALED_STATE_FILES, _state_files(root)):
        try:
            blob = _read_bytes(path)
        except SecretBoxError:
            continue
        if blob is None or not is_sealed(blob):
            continue
        try:
            open_sealed(blob, key, path.name)
        except SecretBoxError:
            found.append(name)
    return found


def set_aside(root: str) -> Dict[str, Any]:
    """主密钥找不回来时，所有者确认后调用：把现在解不开的凭据文件挪到
    ``.vortoone/unreadable-credentials/<时间>/``（原样保留，不删；找回旧钥匙还能解开），然后照启动时一样准备，
    好让所有者重新填。返回 ``status``，加上挪了哪些、挪到哪。

    钥匙文件本身坏了（bad_key）不挪：那要先修好或拿掉钥匙文件，挪开凭据也写不进去。"""
    from src.utils.state_dir import state_dir
    if status(root)["state"] == "bad_key":
        return {**status(root), "setAside": [], "folder": ""}
    with _LOCK:
        names = unreadable(root)
        folder = state_dir(root) / ASIDE_DIR / time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        if names:
            suffix = 1
            while folder.exists():
                suffix += 1
                folder = folder.with_name(folder.name.split("-")[0] + f"-{suffix}")
            for name in names:
                target = folder / name
                target.parent.mkdir(parents=True, exist_ok=True)
                for directory in {folder.parent, folder, target.parent}:     # 只有本人能进
                    os.chmod(directory, 0o700)
                os.replace(state_dir(root) / name, target)
    return {**prepare(root), "setAside": names, "folder": str(folder) if names else ""}

