"""Mobile Gateway v2 统一移动设备会话、平台短期断言核验与硬件签名校验（ADR-036）。

安全约束：
- 本模块只依赖标准库、cryptography 与下层 gateway/workflow 纯存储模块，不导入 web/runtime/llm。
- 会话凭据 `v2m_` 只在签发时返回一次，磁盘只存 SHA-256 摘要（模式 0600，文件锁 + 原子替换）。
- 平台短期断言（Scoped Assertion）严格核验 `iss`、`aud == home_instance_id`、`exp`（≤ 120 秒）、
  密码学签名与一次性 `jti`（防跨家与重放攻击）。
- 高敏审批写操作沿用 `mobile_signing.py` 的 Secure Enclave 硬件 P-256 签名与防重放 nonce。
"""
from __future__ import annotations

import base64
import binascii
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
import time
from typing import Any, Callable, Dict, Iterator, Literal, Optional, Tuple

from src.gateway import mobile_signing as signing
from src.utils.state_dir import state_dir
from src.workflow.home_identity import ensure_home_identity

TOKEN_PREFIX = "v2m_"
SESSION_TTL_DAYS = 30
MAX_SESSIONS_PER_PRINCIPAL = 10
MAX_ASSERTION_LIFETIME = 120
ASSERTION_CLOCK_SKEW = 30
MAX_ASSERTION_JTIS = 4096
MAX_DEVICE_NAME = 64

_LOCK = threading.RLock()
_TOKEN_RE = re.compile(r"^v2m_[A-Za-z0-9_-]{32,96}$")
_JTI_RE = re.compile(r"^[A-Za-z0-9_.:-]{16,128}$")
_PUSH_TOKEN_RE = re.compile(r"^[A-Fa-f0-9]{32,512}$")

Role = Literal["owner", "member"]


class MobileV2StoreError(RuntimeError):
    """会话存储损坏或不可读写。"""


class MobileV2AuthError(PermissionError):
    """移动会话无效、已过期或已撤销。"""


class AssertionRejected(ValueError):
    """统一登录平台短期断言无效、过期、跨家或已使用。"""


@dataclass(frozen=True)
class VerifiedAssertion:
    issuer: str
    subject: str
    home_id: str
    jti: str
    expires_at: int
    email: str = ""
    name: str = ""
    email_verified: bool = False


def _now_ts(clock: Callable[[], float] = time.time) -> float:
    return float(clock())


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def _parse_iso(raw: Any) -> float:
    if not isinstance(raw, str) or not raw:
        return 0.0
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def _clean_device_name(name: Any) -> str:
    text = str(name or "").strip()
    if not text:
        return "iPhone"
    text = "".join(ch for ch in text if ord(ch) >= 32 and ord(ch) != 127).strip()
    return (text or "iPhone")[:MAX_DEVICE_NAME]


def _b64url_decode(segment: str) -> bytes:
    if not isinstance(segment, str) or not segment or len(segment) > 16384:
        raise AssertionRejected("断言段编码无效")
    padded = segment + "=" * (-len(segment) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except (binascii.Error, UnicodeEncodeError, ValueError) as error:
        raise AssertionRejected("断言段解码失败") from error


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def mint_hs256_assertion(
    *,
    secret: str,
    issuer: str,
    subject: str,
    home_id: str,
    ttl: int = 60,
    jti: Optional[str] = None,
    email: str = "",
    name: str = "",
    email_verified: bool = False,
    now: Optional[float] = None,
) -> str:
    """构造 HS256 平台短期断言（供测试及对称密钥部署使用）。"""
    issued = int(now if now is not None else time.time())
    header = {"alg": "HS256", "typ": "vortoone-mobile-assertion"}
    payload: Dict[str, Any] = {
        "iss": issuer.strip().rstrip("/"),
        "sub": subject.strip(),
        "aud": home_id.strip(),
        "iat": issued,
        "exp": issued + int(ttl),
        "jti": jti or f"jti_{secrets.token_urlsafe(18)}",
    }
    if email:
        payload["email"] = email.strip()
    if name:
        payload["name"] = name.strip()
    if email_verified:
        payload["email_verified"] = True
    signing_input = f"{_b64url_encode(json.dumps(header, separators=(',', ':')).encode())}.{_b64url_encode(json.dumps(payload, separators=(',', ':')).encode())}"
    sig = hmac.new(secret.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()
    return f"{signing_input}.{_b64url_encode(sig)}"


def verify_platform_assertion(
    token: str,
    *,
    expected_home_id: str,
    expected_issuer: Optional[str] = None,
    hs256_secret: Optional[str] = None,
    public_key_pem: Optional[str] = None,
    now: Optional[float] = None,
) -> VerifiedAssertion:
    """严格核验统一登录平台签发的短期一次性断言（EdDSA / ES256 / HS256）。"""
    if not isinstance(token, str) or token.count(".") != 2 or len(token) > 8192:
        raise AssertionRejected("平台断言格式无效")
    header_b64, payload_b64, sig_b64 = token.split(".")
    try:
        header = json.loads(_b64url_decode(header_b64))
        payload = json.loads(_b64url_decode(payload_b64))
    except ValueError as error:
        raise AssertionRejected("平台断言 JSON 无效") from error
    if not isinstance(header, dict) or not isinstance(payload, dict):
        raise AssertionRejected("平台断言载荷无效")

    alg = str(header.get("alg") or "")
    typ = str(header.get("typ") or "JWT")
    if typ not in {"vortoone-mobile-assertion", "JWT"}:
        raise AssertionRejected("平台断言类型不受支持")

    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    sig_bytes = _b64url_decode(sig_b64)

    issuer_cfg = (
        expected_issuer
        if expected_issuer is not None
        else (os.getenv("VORTOONE_PLATFORM_ISSUER") or os.getenv("VORTOONE_ACCOUNT_URL") or "")
    ).strip().rstrip("/")
    secret_cfg = (
        hs256_secret
        if hs256_secret is not None
        else os.getenv("VORTOONE_PLATFORM_ASSERTION_SECRET", "")
    ).strip()
    pem_cfg = (
        public_key_pem
        if public_key_pem is not None
        else os.getenv("VORTOONE_PLATFORM_PUBLIC_KEY", "")
    ).strip()

    if alg == "HS256":
        if not secret_cfg:
            raise AssertionRejected("未配置平台断言校验密钥")
        expected_sig = hmac.new(secret_cfg.encode("utf-8"), signing_input, hashlib.sha256).digest()
        if not hmac.compare_digest(sig_bytes, expected_sig):
            raise AssertionRejected("平台断言签名校验失败")
    elif alg in {"EdDSA", "ES256"}:
        if not pem_cfg:
            raise AssertionRejected("未配置平台断言公钥")
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec, ed25519
        from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

        try:
            key = serialization.load_pem_public_key(pem_cfg.encode("utf-8"))
        except ValueError as error:
            raise AssertionRejected("平台断言公钥格式无效") from error
        try:
            if alg == "EdDSA" and isinstance(key, ed25519.Ed25519PublicKey):
                key.verify(sig_bytes, signing_input)
            elif alg == "ES256" and isinstance(key, ec.EllipticCurvePublicKey):
                if len(sig_bytes) == 64:
                    r = int.from_bytes(sig_bytes[:32], "big")
                    s = int.from_bytes(sig_bytes[32:], "big")
                    key.verify(encode_dss_signature(r, s), signing_input, ec.ECDSA(hashes.SHA256()))
                else:
                    key.verify(sig_bytes, signing_input, ec.ECDSA(hashes.SHA256()))
            else:
                raise AssertionRejected("平台断言公钥类型与算法不匹配")
        except InvalidSignature as error:
            raise AssertionRejected("平台断言签名校验失败") from error
    else:
        raise AssertionRejected("平台断言签名算法不受支持")

    iss = str(payload.get("iss") or "").strip().rstrip("/")
    sub = str(payload.get("sub") or "").strip()
    aud = str(payload.get("aud") or "").strip()
    jti = str(payload.get("jti") or "").strip()
    iat = payload.get("iat")
    exp = payload.get("exp")

    if not iss or (issuer_cfg and iss != issuer_cfg):
        raise AssertionRejected("平台断言签发方不匹配")
    if not sub or len(sub) > 256:
        raise AssertionRejected("平台断言主体标识无效")
    if not aud or aud != expected_home_id:
        raise AssertionRejected("平台断言不适用于当前空间")
    if not _JTI_RE.fullmatch(jti):
        raise AssertionRejected("平台断言防重放编号无效")
    if type(iat) is not int or type(exp) is not int:
        raise AssertionRejected("平台断言时间字段无效")

    ts = _now_ts() if now is None else float(now)
    if exp < ts - ASSERTION_CLOCK_SKEW:
        raise AssertionRejected("平台断言已过期")
    if iat > ts + ASSERTION_CLOCK_SKEW:
        raise AssertionRejected("平台断言签发时间异常")
    if exp - iat > MAX_ASSERTION_LIFETIME or exp <= iat:
        raise AssertionRejected("平台断言有效期超出安全上限")

    return VerifiedAssertion(
        issuer=iss,
        subject=sub,
        home_id=aud,
        jti=jti,
        expires_at=exp,
        email=str(payload.get("email") or "").strip(),
        name=str(payload.get("name") or "").strip(),
        email_verified=bool(payload.get("email_verified") is True),
    )


class MobileV2Sessions:
    """持久化管理 Mobile Gateway v2 移动设备会话（支持所有者与成员统一令牌模型）。"""

    def __init__(self, root: str, *, clock: Callable[[], float] = time.time):
        self.root = str(Path(root).resolve())
        self._clock = clock
        self._dir = state_dir(self.root) / "mobile-v2"
        self._path = self._dir / "sessions.json"
        self._lock_path = self._dir / ".sessions.lock"

    def _home_id(self) -> str:
        return str(ensure_home_identity(self.root)["home_instance_id"])

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self._dir, 0o700)
        except OSError:
            pass
        with _LOCK:
            with open(self._lock_path, "a+", encoding="utf-8") as handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _load(self) -> Dict[str, Any]:
        if not self._path.exists():
            return {"schema_version": 1, "sessions": [], "used_assertions": {}}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise MobileV2StoreError("移动 v2 会话存储损坏") from error
        if not isinstance(raw, dict) or not isinstance(raw.get("sessions"), list):
            raise MobileV2StoreError("移动 v2 会话存储格式无效")
        used = raw.get("used_assertions")
        if not isinstance(used, dict):
            used = {}
        return {"schema_version": 1, "sessions": list(raw["sessions"]), "used_assertions": dict(used)}

    def _save(self, data: Dict[str, Any]) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(data, ensure_ascii=False, indent=2)
        fd, tmp = tempfile.mkstemp(prefix=".sessions.", suffix=".tmp", dir=str(self._dir))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, self._path)
        except OSError as error:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise MobileV2StoreError("移动 v2 会话写入失败") from error

    @staticmethod
    def _public_device(row: Dict[str, Any], *, current_device_id: Optional[str] = None) -> Dict[str, Any]:
        raw_keys = row.get("keys")
        keys: Dict[str, Any] = raw_keys if isinstance(raw_keys, dict) else {}
        raw_push = row.get("push")
        push: Dict[str, Any] = raw_push if isinstance(raw_push, dict) else {}
        return {
            "deviceId": str(row.get("device_id") or ""),
            "name": str(row.get("device_name") or "iPhone"),
            "platform": str(row.get("platform") or "ios"),
            "role": str(row.get("role") or "member"),
            "createdAt": str(row.get("created_at") or ""),
            "lastSeenAt": str(row.get("last_seen_at") or ""),
            "expiresAt": str(row.get("expires_at") or ""),
            "hasDeviceKey": bool(keys.get("device")),
            "hasApprovalKey": bool(keys.get("approval")),
            "pushRegistered": bool(push.get("token")),
            "current": bool(current_device_id and row.get("device_id") == current_device_id),
        }

    def _prune_assertions(self, data: Dict[str, Any], now: float) -> None:
        used = data["used_assertions"]
        cutoff = now - ASSERTION_CLOCK_SKEW
        for jti in [k for k, exp in used.items() if not isinstance(exp, (int, float)) or exp < cutoff]:
            del used[jti]
        if len(used) > MAX_ASSERTION_JTIS:
            ordered = sorted(used.items(), key=lambda pair: pair[1])
            for jti, _ in ordered[: len(used) - MAX_ASSERTION_JTIS]:
                del used[jti]

    def consume_assertion_jti(self, jti: str, expires_at: int) -> None:
        """一次性消费断言 jti，防止跨请求重放。"""
        with self._locked():
            data = self._load()
            now = _now_ts(self._clock)
            self._prune_assertions(data, now)
            if jti in data["used_assertions"]:
                raise AssertionRejected("平台断言已被使用")
            data["used_assertions"][jti] = int(expires_at)
            self._save(data)

    def issue(
        self,
        *,
        role: Role,
        device_name: str,
        member_id: Optional[str] = None,
        account_id: Optional[str] = None,
        external_identity: Optional[Dict[str, str]] = None,
        platform: str = "ios",
    ) -> Tuple[str, Dict[str, Any]]:
        if role not in ("owner", "member"):
            raise ValueError("无效的角色类型")
        if role == "member" and not (member_id or "").strip():
            raise ValueError("成员移动会话必须绑定成员编号")
        now = _now_ts(self._clock)
        home_id = self._home_id()
        token = f"{TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
        device_id = f"mv2_{secrets.token_hex(8)}"
        expires = now + SESSION_TTL_DAYS * 86400
        row: Dict[str, Any] = {
            "device_id": device_id,
            "token_hash": _digest(token),
            "home_id": home_id,
            "role": role,
            "member_id": str(member_id).strip() if role == "member" else None,
            "account_id": str(account_id).strip() if account_id else None,
            "external_identity": (
                {"issuer": str(external_identity["issuer"]), "subject": str(external_identity["subject"])}
                if isinstance(external_identity, dict)
                and external_identity.get("issuer")
                and external_identity.get("subject")
                else None
            ),
            "device_name": _clean_device_name(device_name),
            "platform": str(platform or "ios").strip()[:24] or "ios",
            "created_at": _iso(now),
            "last_seen_at": _iso(now),
            "expires_at": _iso(expires),
            "revoked_at": None,
            "keys": {},
            "push": None,
            "used_nonces": {},
        }
        with self._locked():
            data = self._load()
            active = [
                item
                for item in data["sessions"]
                if item.get("revoked_at") is None and _parse_iso(item.get("expires_at")) > now
            ]
            same_principal = [
                item
                for item in active
                if item.get("role") == role and item.get("member_id") == row["member_id"]
            ]
            if len(same_principal) >= MAX_SESSIONS_PER_PRINCIPAL:
                # 淘汰最早最久未活跃的一台旧设备，保持活跃设备数有界
                same_principal.sort(key=lambda item: _parse_iso(item.get("last_seen_at")))
                victim_id = same_principal[0].get("device_id")
                for item in data["sessions"]:
                    if item.get("device_id") == victim_id:
                        item["revoked_at"] = _iso(now)
            data["sessions"].append(row)
            self._save(data)
        return token, self._public_device(row, current_device_id=device_id)

    def authenticate(self, token: str) -> Dict[str, Any]:
        """校验 `v2m_` 凭据，返回完整活动会话记录。无效/过期/撤销/跨家一律抛 MobileV2AuthError。"""
        if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
            raise MobileV2AuthError("移动会话凭据无效")
        digest = _digest(token)
        now = _now_ts(self._clock)
        home_id = self._home_id()
        with self._locked():
            data = self._load()
            matched: Optional[Dict[str, Any]] = None
            for item in data["sessions"]:
                stored = str(item.get("token_hash") or "")
                if stored and hmac.compare_digest(stored, digest):
                    matched = item
                    break
            if matched is None:
                raise MobileV2AuthError("移动会话不存在")
            if matched.get("revoked_at") is not None:
                raise MobileV2AuthError("移动会话已撤销")
            if matched.get("home_id") != home_id:
                raise MobileV2AuthError("移动会话不属于当前空间")
            if _parse_iso(matched.get("expires_at")) <= now:
                raise MobileV2AuthError("移动会话已过期")
            # 滑动续期（每 1 小时以上活跃再写盘，避免高频写 IO）
            if now - _parse_iso(matched.get("last_seen_at")) >= 3600:
                matched["last_seen_at"] = _iso(now)
                matched["expires_at"] = _iso(now + SESSION_TTL_DAYS * 86400)
                self._save(data)
            return dict(matched)

    def bind_keys(
        self,
        device_id: str,
        *,
        device_key: Optional[str] = None,
        approval_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not device_key and not approval_key:
            raise signing.SignatureRejected("请至少提供一把有效的 P-256 公钥")
        norm_device = signing.normalize_public_key(device_key) if device_key else None
        norm_approval = signing.normalize_public_key(approval_key) if approval_key else None
        with self._locked():
            data = self._load()
            for item in data["sessions"]:
                if item.get("device_id") == device_id and item.get("revoked_at") is None:
                    keys = dict(item.get("keys") or {})
                    if norm_device:
                        keys["device"] = norm_device
                    if norm_approval:
                        keys["approval"] = norm_approval
                    item["keys"] = keys
                    self._save(data)
                    return self._public_device(item, current_device_id=device_id)
        raise MobileV2AuthError("设备不存在或已撤销")

    def verify_signed_request(
        self,
        device_id: str,
        *,
        key_kind: Literal["device", "approval"],
        method: str,
        path: str,
        body: bytes,
        timestamp: Any,
        nonce: Any,
        signature: Any,
    ) -> None:
        now = _now_ts(self._clock)
        stamp, clean_nonce = signing.check_freshness(timestamp, nonce, now)
        with self._locked():
            data = self._load()
            target = next(
                (
                    item
                    for item in data["sessions"]
                    if item.get("device_id") == device_id and item.get("revoked_at") is None
                ),
                None,
            )
            if target is None:
                raise signing.SignatureRejected("设备已撤销")
            keys = target.get("keys") if isinstance(target.get("keys"), dict) else {}
            pub = keys.get(key_kind)
            if not pub:
                raise signing.SignatureRejected("设备尚未绑定对应签名钥匙")
            payload = signing.message(
                method=method,
                path=path,
                body=body,
                timestamp=str(stamp),
                nonce=clean_nonce,
                device_id=device_id,
            )
            signing.verify(pub, payload, signature)
            used = dict(target.get("used_nonces") or {})
            cutoff = now - signing.MAX_SKEW * 2
            used = {k: v for k, v in used.items() if isinstance(v, (int, float)) and v >= cutoff}
            if clean_nonce in used:
                raise signing.SignatureRejected("检测到重复请求 nonce")
            used[clean_nonce] = now
            target["used_nonces"] = used
            self._save(data)

    def register_push(self, device_id: str, *, token: str, public_key: Optional[str] = None) -> Dict[str, Any]:
        clean_token = str(token or "").strip()
        if not _PUSH_TOKEN_RE.fullmatch(clean_token):
            raise ValueError("推送令牌格式无效")
        norm_pub = signing.normalize_public_key(public_key) if public_key else None
        now = _now_ts(self._clock)
        with self._locked():
            data = self._load()
            # 同一推送令牌只挂在一台活跃会话上，避免同手机切换身份串收通知
            for item in data["sessions"]:
                push = item.get("push")
                if item.get("device_id") != device_id and isinstance(push, dict) and push.get("token") == clean_token:
                    item["push"] = None
            for item in data["sessions"]:
                if item.get("device_id") == device_id and item.get("revoked_at") is None:
                    item["push"] = {
                        "token": clean_token,
                        "public_key": norm_pub,
                        "registered_at": _iso(now),
                    }
                    self._save(data)
                    return self._public_device(item, current_device_id=device_id)
        raise MobileV2AuthError("设备不存在或已撤销")

    def list_devices(
        self,
        *,
        role: Role,
        member_id: Optional[str] = None,
        current_device_id: Optional[str] = None,
    ) -> list[Dict[str, Any]]:
        now = _now_ts(self._clock)
        with self._locked():
            data = self._load()
            rows = [
                self._public_device(item, current_device_id=current_device_id)
                for item in data["sessions"]
                if item.get("revoked_at") is None
                and _parse_iso(item.get("expires_at")) > now
                and item.get("role") == role
                and (role == "owner" or item.get("member_id") == member_id)
            ]
        rows.sort(key=lambda item: item["lastSeenAt"], reverse=True)
        return rows

    def revoke(self, device_id: str, *, role: Optional[Role] = None, member_id: Optional[str] = None) -> bool:
        now = _now_ts(self._clock)
        with self._locked():
            data = self._load()
            changed = False
            for item in data["sessions"]:
                if item.get("device_id") != device_id or item.get("revoked_at") is not None:
                    continue
                if role is not None and item.get("role") != role:
                    continue
                if role == "member" and item.get("member_id") != member_id:
                    continue
                item["revoked_at"] = _iso(now)
                item["push"] = None
                changed = True
            if changed:
                self._save(data)
            return changed

    def revoke_member(self, member_id: str) -> int:
        """成员被移出或停用时，立即撤销其全部 Mobile Gateway v2 移动会话。"""
        target = str(member_id or "").strip()
        if not target:
            return 0
        now = _now_ts(self._clock)
        with self._locked():
            data = self._load()
            count = 0
            for item in data["sessions"]:
                if item.get("role") == "member" and item.get("member_id") == target and item.get("revoked_at") is None:
                    item["revoked_at"] = _iso(now)
                    item["push"] = None
                    count += 1
            if count:
                self._save(data)
            return count


def sign_bridge_principal(
    *,
    relay_token: str,
    role: Role,
    member_id: Optional[str],
    device_id: str,
    timestamp: int,
) -> str:
    """用共享回环中继密钥对调用人声明签名，防止内部桥被伪造调用人头。"""
    subject = f"{role}:{member_id or ''}:{device_id}:{timestamp}"
    mac = hmac.new(relay_token.encode("utf-8"), subject.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{timestamp}.{mac}"


def verify_bridge_principal(
    *,
    relay_token: str,
    role: str,
    member_id: Optional[str],
    device_id: str,
    proof: str,
    now: Optional[float] = None,
    max_skew: int = 60,
) -> bool:
    if not relay_token or not proof or "." not in proof:
        return False
    ts_str, _, mac = proof.partition(".")
    if not ts_str.isdigit():
        return False
    ts = int(ts_str)
    cur = time.time() if now is None else float(now)
    if abs(cur - ts) > max_skew:
        return False
    expected = sign_bridge_principal(
        relay_token=relay_token,
        role="owner" if role == "owner" else "member",
        member_id=member_id,
        device_id=device_id,
        timestamp=ts,
    )
    return hmac.compare_digest(expected, proof)
