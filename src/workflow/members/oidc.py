"""企业通用 OIDC（OpenID Connect）单点登录引擎（ADR-043 Phase 3 / D4）。

核心安全与工程约束：
- 全量配置与一次性 PKCE 登录态落在 ``<state_dir(root)>/members/oidc.sqlite3``（SQLite WAL，0o600）；
  ``client_secret`` 在配置了主密钥时经 AES-256-GCM 密文落盘，且绝不出现在公开或管理接口响应中。
- 仅接受标准非对称签名算法（``RS256/RS384/RS512``、``ES256/ES384``、``EdDSA``），显式拒绝
  ``alg=none`` 与对称 ``HS*`` 算法，防止算法混淆攻击。
- 每次登录强制生成 PKCE S256 ``code_verifier``、随机 ``state``（原子单次消费防重放）与 ``nonce``。
- 账号绑定统一对接 ``MemberAccounts.external_identity``；仅可登录为成员会话，绝不可获取所有者身份。
"""

from __future__ import annotations

import asyncio
import base64
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import ssl
import threading
import time
from typing import Any, Awaitable, Callable, Iterator, Mapping, Optional, Sequence
from urllib.parse import urlencode, urlparse
import uuid

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa, utils
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import httpcore
import httpx

from src.agents.principal import MEMBER, Principal
from src.utils import secret_box
from src.utils.state_dir import state_dir
from src.workflow.members.accounts import MemberAccounts, OidcIdentityScope
from src.workflow.members.registry import MemberRegistry, login_name
from src.workflow.members.sqlite_index import MemberDirectoryIndex

STATE_TTL_SECONDS = 600
JWKS_CACHE_TTL_SECONDS = 300
_JWKS_CACHE_MAX_ENTRIES = 64
_ALLOWED_ALGS = frozenset({"RS256", "RS384", "RS512", "ES256", "ES384", "EdDSA"})
_SEAL_PREFIX = "vosec_oidc_v1:"

OIDC_PROVIDER_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "feishu",
        "labelZh": "飞书 (Feishu)",
        "labelEn": "Feishu",
        "defaultName": "飞书企业登录",
        "issuerPlaceholder": "https://open.feishu.cn",
        "suggestedIssuer": "https://open.feishu.cn",
        "scopes": "openid profile email",
        "discover": True,
        "userinfoEndpoint": "https://open.feishu.cn/open-apis/authen/v1/user_info",
        "hintZh": "在飞书开放平台「安全设置」粘贴上方回调地址，并开通「获取用户邮箱」权限；登录时自动通过 UserInfo 补全企业邮箱。",
        "hintEn": "Add the Redirect URI above in Feishu Open Platform Security Settings and grant user email scope; UserInfo fallback populates email automatically.",
    },
    {
        "id": "lark",
        "labelZh": "Lark (国际版飞书)",
        "labelEn": "Lark",
        "defaultName": "Lark SSO",
        "issuerPlaceholder": "https://open.larksuite.com",
        "suggestedIssuer": "https://open.larksuite.com",
        "scopes": "openid profile email",
        "discover": True,
        "userinfoEndpoint": "https://open.larksuite.com/open-apis/authen/v1/user_info",
        "hintZh": "适用于国际版 Lark 企业组织，同样在开放平台配置回调白名单与邮箱权限。",
        "hintEn": "For global Lark workspaces; whitelist the Redirect URI and enable email permission in Lark Developer Console.",
    },
    {
        "id": "dingtalk",
        "labelZh": "钉钉 (DingTalk OIDC)",
        "labelEn": "DingTalk OIDC",
        "defaultName": "钉钉企业登录",
        "issuerPlaceholder": "https://oapi.dingtalk.com",
        "suggestedIssuer": "",
        "scopes": "openid profile email",
        "discover": False,
        "userinfoEndpoint": "",
        "hintZh": "填写企业钉钉应用或 IDaaS/OIDC 网关的授权、令牌与 JWKS 端点，并将上方回调地址加入白名单。",
        "hintEn": "Enter your DingTalk / enterprise IDaaS OIDC endpoints and add the Redirect URI above to the app allowlist.",
    },
    {
        "id": "wecom",
        "labelZh": "企业微信 (OIDC 网关)",
        "labelEn": "WeCom (OIDC Gateway)",
        "defaultName": "企业微信登录",
        "issuerPlaceholder": "https://sso.your-company.com/oidc",
        "suggestedIssuer": "",
        "scopes": "openid profile email",
        "discover": True,
        "userinfoEndpoint": "",
        "hintZh": "通过企业微信对接 Authing / Casdoor / Keycloak 等标准 OIDC 网关后，填入网关的 Issuer URL 即可一键启用。",
        "hintEn": "Connect WeCom through a standard OIDC broker (Authing, Casdoor, Keycloak, Dex) and paste its Issuer URL.",
    },
    {
        "id": "okta",
        "labelZh": "Okta",
        "labelEn": "Okta",
        "defaultName": "Okta SSO",
        "issuerPlaceholder": "https://your-org.okta.com/oauth2/default",
        "suggestedIssuer": "",
        "scopes": "openid profile email",
        "discover": True,
        "userinfoEndpoint": "",
        "hintZh": "在 Okta 创建 OIDC Web Application（启用 Authorization Code + PKCE），粘贴回调地址并开启自动发现。",
        "hintEn": "Create an OIDC Web App in Okta (Authorization Code + PKCE), paste the Redirect URI, and keep auto-discovery enabled.",
    },
    {
        "id": "entra",
        "labelZh": "Microsoft Entra ID (Azure AD)",
        "labelEn": "Microsoft Entra ID",
        "defaultName": "Microsoft Entra ID",
        "issuerPlaceholder": "https://login.microsoftonline.com/<tenant-id>/v2.0",
        "suggestedIssuer": "",
        "scopes": "openid profile email",
        "discover": True,
        "userinfoEndpoint": "",
        "hintZh": "在 Azure App Registration 添加 Web 回调地址，将 <tenant-id> 替换为企业租户 ID，并在 Token 配置中开启 email 声明。",
        "hintEn": "Register a Web redirect URI in Entra ID, replace <tenant-id> with your tenant ID, and include the email claim.",
    },
    {
        "id": "google",
        "labelZh": "Google Workspace",
        "labelEn": "Google Workspace",
        "defaultName": "Google Workspace",
        "issuerPlaceholder": "https://accounts.google.com",
        "suggestedIssuer": "https://accounts.google.com",
        "scopes": "openid profile email",
        "discover": True,
        "userinfoEndpoint": "",
        "hintZh": "强烈建议配合下方「允许登录的邮箱域名」限制仅本企业域名员工可登录。",
        "hintEn": "Pair with Allowed Email Domains below so only employees on your corporate Google Workspace domain can sign in.",
    },
    {
        "id": "authing",
        "labelZh": "Authing / Casdoor",
        "labelEn": "Authing / Casdoor",
        "defaultName": "企业身份中心",
        "issuerPlaceholder": "https://your-app.authing.cn/oidc",
        "suggestedIssuer": "",
        "scopes": "openid profile email",
        "discover": True,
        "userinfoEndpoint": "",
        "hintZh": "国产统一身份平台（Authing / Casdoor / Keycloak），原生支持 OIDC Discovery 与 PKCE，可聚合企微/飞书/钉钉目录。",
        "hintEn": "Standard OIDC identity hub (Authing / Casdoor / Keycloak) with native Discovery + PKCE support.",
    },
)


def list_oidc_presets() -> list[dict[str, Any]]:
    return [dict(item) for item in OIDC_PROVIDER_PRESETS]

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS oidc_providers (
    id                      TEXT PRIMARY KEY,
    name                    TEXT NOT NULL,
    issuer                  TEXT NOT NULL UNIQUE,
    client_id               TEXT NOT NULL,
    client_secret_sealed    TEXT NOT NULL DEFAULT '',
    authorization_endpoint  TEXT NOT NULL,
    token_endpoint          TEXT NOT NULL,
    jwks_uri                TEXT NOT NULL,
    userinfo_endpoint       TEXT NOT NULL DEFAULT '',
    scopes                  TEXT NOT NULL DEFAULT 'openid profile email',
    allowed_domains_json    TEXT NOT NULL DEFAULT '[]',
    auto_provision          INTEGER NOT NULL DEFAULT 0,
    enabled                 INTEGER NOT NULL DEFAULT 1,
    updated_at              REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS oidc_states (
    state_hash      TEXT PRIMARY KEY,
    provider_id     TEXT NOT NULL REFERENCES oidc_providers(id) ON DELETE CASCADE,
    code_verifier   TEXT NOT NULL,
    nonce           TEXT NOT NULL,
    redirect_uri    TEXT NOT NULL,
    return_to       TEXT NOT NULL DEFAULT '/workbench',
    expires_at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_oidc_states_exp ON oidc_states(expires_at);

CREATE TABLE IF NOT EXISTS oidc_desktop_requests (
    id                    TEXT PRIMARY KEY,
    challenge             TEXT NOT NULL UNIQUE,
    code                  TEXT NOT NULL,
    state_hash            TEXT UNIQUE,
    browser_session_hash  TEXT,
    approved              INTEGER NOT NULL DEFAULT 0,
    expires_at            REAL NOT NULL
);
"""


class OidcError(ValueError):
    """OIDC 配置或协议参数不合法。"""


class OidcAuthError(PermissionError):
    """OIDC 登录校验失败（签名、nonce、域名白名单或未绑定成员）。"""


class OidcNotFound(LookupError):
    """OIDC 提供方或登录态不存在。"""


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(raw: str) -> bytes:
    pad = "=" * ((4 - len(raw) % 4) % 4)
    return base64.urlsafe_b64decode((raw + pad).encode("ascii"))


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def pkce_s256_challenge(code_verifier: str) -> str:
    return _b64url_encode(hashlib.sha256(code_verifier.encode("ascii")).digest())


def _is_blocked_ip(ip_str: str) -> bool:
    """判断 IP 是否属于禁止外连的私网、回环、云元数据或保留地址（含 IPv4 映射 IPv6）。"""
    try:
        ip: ipaddress.IPv4Address | ipaddress.IPv6Address = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _resolve_and_verify_host(
    host: str,
    port: int,
    *,
    allow_insecure_loopback: bool = False,
    resolver: Callable[..., list[Any]] = socket.getaddrinfo,
) -> str:
    """解析目标主机并校验全部 A/AAAA 记录均为公网安全 IP，返回可直接建连的字面 IP 防 DNS 重绑定。"""
    clean_host = (host or "").strip().lower()
    if not clean_host:
        raise OidcError("OIDC 目标主机不能为空")
    if allow_insecure_loopback and clean_host in ("127.0.0.1", "localhost", "::1"):
        return clean_host
    if clean_host in ("localhost", "localhost.localdomain") or clean_host.endswith(".localhost"):
        raise OidcError("OIDC 目标主机不能指向本机回环地址")
    try:
        ipaddress.ip_address(clean_host)
    except ValueError:
        pass
    else:
        if _is_blocked_ip(clean_host):
            raise OidcError("OIDC 目标 IP 不能指向内网、回环或云元数据保留地址")
        return clean_host

    try:
        infos = resolver(clean_host, port, 0, socket.SOCK_STREAM)
    except OSError as err:
        raise OidcError(f"无法解析 OIDC 目标域名 {clean_host!r}：{err}") from err
    resolved_ips: list[str] = []
    for entry in infos:
        sockaddr = entry[4]
        if isinstance(sockaddr, tuple) and sockaddr:
            addr = str(sockaddr[0])
            if addr not in resolved_ips:
                resolved_ips.append(addr)
    if not resolved_ips:
        raise OidcError(f"OIDC 目标域名 {clean_host!r} 未返回任何可用 IP")
    for addr in resolved_ips:
        if _is_blocked_ip(addr):
            raise OidcError(f"OIDC 目标域名 {clean_host!r} 解析到禁止的内网、回环或云元数据 IP")
    return resolved_ips[0]


class _SafeNetworkBackend(httpcore.AnyIOBackend):
    """在真正 TCP 建连瞬间执行 DNS 解析 + 公网 IP 校验并直连已校验 IP（消除 DNS 重绑定窗口）。

    TLS SNI 与证书主机名校验仍由 httpcore 使用原始域名完成。
    """

    def __init__(
        self,
        *,
        allow_insecure_loopback: bool = False,
        resolver: Callable[..., list[Any]] = socket.getaddrinfo,
    ) -> None:
        super().__init__()
        self._allow_insecure_loopback = allow_insecure_loopback
        self._resolver = resolver

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        verified_ip = await asyncio.to_thread(
            _resolve_and_verify_host,
            host,
            port,
            allow_insecure_loopback=self._allow_insecure_loopback,
            resolver=self._resolver,
        )
        return await super().connect_tcp(
            host=verified_ip,
            port=port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )


def _build_safe_http_client(
    *,
    timeout: float = 10.0,
    allow_insecure_loopback: bool = False,
    resolver: Callable[..., list[Any]] = socket.getaddrinfo,
) -> httpx.AsyncClient:
    """构造带 DNS 重绑定防护、禁用自动重定向、独立 TLS 校验的 OIDC 外发客户端。"""
    transport = httpx.AsyncHTTPTransport(verify=True, trust_env=False)
    ssl_ctx = ssl.create_default_context()
    transport._pool = httpcore.AsyncConnectionPool(
        ssl_context=ssl_ctx,
        network_backend=_SafeNetworkBackend(
            allow_insecure_loopback=allow_insecure_loopback,
            resolver=resolver,
        ),
    )
    return httpx.AsyncClient(
        transport=transport,
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
    )


class _JwksCache:
    """线程安全的 JWKS 短期内存缓存（默认 TTL 300s，支持密钥轮换强制失效）。"""

    def __init__(self, ttl_seconds: float = JWKS_CACHE_TTL_SECONDS) -> None:
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[float, dict[str, Any]]] = {}

    def get(self, uri: str, *, now: Optional[float] = None) -> Optional[dict[str, Any]]:
        current = now if now is not None else time.time()
        with self._lock:
            entry = self._entries.get(uri)
            if entry is None:
                return None
            expires_at, data = entry
            if expires_at <= current:
                self._entries.pop(uri, None)
                return None
            return data

    def put(self, uri: str, jwks: Mapping[str, Any], *, now: Optional[float] = None) -> None:
        current = now if now is not None else time.time()
        with self._lock:
            if len(self._entries) >= _JWKS_CACHE_MAX_ENTRIES and uri not in self._entries:
                oldest = min(self._entries.items(), key=lambda kv: kv[1][0])[0]
                self._entries.pop(oldest, None)
            self._entries[uri] = (current + self._ttl, dict(jwks))

    def invalidate(self, uri: str) -> None:
        with self._lock:
            self._entries.pop(uri, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


_JWKS_CACHE = _JwksCache()


def clear_jwks_cache() -> None:
    """清空模块级 JWKS 缓存（供运维强制刷新或测试隔离使用）。"""
    _JWKS_CACHE.clear()


def _peek_jwt_kid(id_token: str) -> Optional[str]:
    parts = str(id_token or "").split(".")
    if len(parts) != 3:
        return None
    try:
        header = json.loads(_b64url_decode(parts[0]).decode("utf-8"))
    except Exception:
        return None
    if isinstance(header, dict) and isinstance(header.get("kid"), str) and header["kid"].strip():
        return str(header["kid"])
    return None


def _jwks_contains_kid(jwks: Mapping[str, Any], kid: Optional[str]) -> bool:
    keys = jwks.get("keys")
    if not isinstance(keys, list) or not keys:
        return False
    if kid is None:
        return True
    return any(isinstance(k, Mapping) and k.get("kid") == kid for k in keys)


def _validate_url(url: str, label: str, *, allow_insecure_loopback: bool = False) -> str:
    cleaned = str(url or "").strip().rstrip("/")
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise OidcError(f"{label} 必须是有效的 https:// 地址")
    if allow_insecure_loopback and parsed.scheme == "http" and host in ("127.0.0.1", "localhost", "::1"):
        return cleaned
    if parsed.scheme != "https":
        raise OidcError(f"{label} 必须是有效的 https:// 地址")
    if not allow_insecure_loopback:
        if host in ("localhost", "localhost.localdomain") or host.endswith(".localhost"):
            raise OidcError(f"{label} 不能指向本机回环地址")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            if _is_blocked_ip(host):
                raise OidcError(f"{label} 不能指向内网、回环或云元数据保留 IP 地址")
    return cleaned


def _validate_return_to(raw: str) -> str:
    cleaned = str(raw or "").strip() or "/workbench"
    if not cleaned.startswith("/") or cleaned.startswith("//") or "\r" in cleaned or "\n" in cleaned:
        return "/workbench"
    return cleaned


def _seal_secret(plaintext: str) -> str:
    if not plaintext:
        return ""
    key = secret_box.load_key()
    if key is None:
        return plaintext
    nonce = secrets.token_bytes(12)
    ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), b"oidc_client_secret")
    return _SEAL_PREFIX + _b64url_encode(nonce + ct)


def _unseal_secret(stored: str) -> str:
    if not stored:
        return ""
    if not stored.startswith(_SEAL_PREFIX):
        return stored
    key = secret_box.load_key()
    if key is None:
        raise OidcError("OIDC 客户端密钥已加密但当前未加载主密钥")
    blob = _b64url_decode(stored[len(_SEAL_PREFIX) :])
    nonce, ct = blob[:12], blob[12:]
    return AESGCM(key).decrypt(nonce, ct, b"oidc_client_secret").decode("utf-8")


def _jwk_to_public_key(jwk: Mapping[str, Any]) -> Any:
    kty = str(jwk.get("kty") or "")
    if kty == "RSA":
        n = int.from_bytes(_b64url_decode(str(jwk["n"])), "big")
        e = int.from_bytes(_b64url_decode(str(jwk["e"])), "big")
        return rsa.RSAPublicNumbers(e, n).public_key()
    if kty == "EC":
        crv_name = str(jwk.get("crv") or "")
        curve: ec.EllipticCurve
        if crv_name == "P-256":
            curve = ec.SECP256R1()
        elif crv_name == "P-384":
            curve = ec.SECP384R1()
        else:
            raise OidcAuthError(f"不支持的 EC 曲线：{crv_name!r}")
        x = int.from_bytes(_b64url_decode(str(jwk["x"])), "big")
        y = int.from_bytes(_b64url_decode(str(jwk["y"])), "big")
        return ec.EllipticCurvePublicNumbers(x, y, curve).public_key()
    if kty == "OKP" and str(jwk.get("crv") or "") == "Ed25519":
        return ed25519.Ed25519PublicKey.from_public_bytes(_b64url_decode(str(jwk["x"])))
    raise OidcAuthError(f"不支持的 JWK 密钥类型：{kty!r}")


def _verify_jws_signature(alg: str, signing_input: bytes, sig: bytes, jwk: Mapping[str, Any]) -> None:
    pub = _jwk_to_public_key(jwk)
    try:
        if alg == "RS256" and isinstance(pub, rsa.RSAPublicKey):
            pub.verify(sig, signing_input, padding.PKCS1v15(), hashes.SHA256())
            return
        if alg == "RS384" and isinstance(pub, rsa.RSAPublicKey):
            pub.verify(sig, signing_input, padding.PKCS1v15(), hashes.SHA384())
            return
        if alg == "RS512" and isinstance(pub, rsa.RSAPublicKey):
            pub.verify(sig, signing_input, padding.PKCS1v15(), hashes.SHA512())
            return
        if alg in ("ES256", "ES384") and isinstance(pub, ec.EllipticCurvePublicKey):
            coord_size = 32 if alg == "ES256" else 48
            if len(sig) != coord_size * 2:
                raise OidcAuthError("ECDSA 签名长度无效")
            r = int.from_bytes(sig[:coord_size], "big")
            s = int.from_bytes(sig[coord_size:], "big")
            der_sig = utils.encode_dss_signature(r, s)
            hash_alg: hashes.HashAlgorithm = hashes.SHA256() if alg == "ES256" else hashes.SHA384()
            pub.verify(der_sig, signing_input, ec.ECDSA(hash_alg))
            return
        if alg == "EdDSA" and isinstance(pub, ed25519.Ed25519PublicKey):
            pub.verify(sig, signing_input)
            return
    except InvalidSignature as err:
        raise OidcAuthError("OIDC id_token 签名验证失败") from err
    raise OidcAuthError(f"JWK 与签名算法不匹配：{alg}")


def verify_id_token(
    id_token: str,
    *,
    issuer: str,
    client_id: str,
    expected_nonce: str,
    jwks: Mapping[str, Any],
    now: Optional[float] = None,
) -> dict[str, Any]:
    """严格校验 OIDC id_token（非对称签名 + iss/aud/nonce/exp/sub 全部核验）。"""
    parts = str(id_token or "").split(".")
    if len(parts) != 3:
        raise OidcAuthError("id_token 格式无效")
    try:
        header = json.loads(_b64url_decode(parts[0]).decode("utf-8"))
        claims = json.loads(_b64url_decode(parts[1]).decode("utf-8"))
        signature = _b64url_decode(parts[2])
    except Exception as err:
        raise OidcAuthError("无法解码 id_token") from err

    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise OidcAuthError("id_token 载荷必须为对象")

    alg = str(header.get("alg") or "")
    if alg not in _ALLOWED_ALGS:
        raise OidcAuthError(f"拒绝不安全的 id_token 算法：{alg!r}")

    keys = jwks.get("keys")
    if not isinstance(keys, list) or not keys:
        raise OidcAuthError("JWKS 缺少有效公钥")

    kid = header.get("kid")
    candidates = [k for k in keys if isinstance(k, Mapping) and (kid is None or k.get("kid") == kid)]
    if not candidates:
        raise OidcAuthError("未在 JWKS 中找到匹配的签名公钥")

    signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    verified = False
    for key in candidates:
        try:
            _verify_jws_signature(alg, signing_input, signature, key)
            verified = True
            break
        except OidcAuthError:
            continue
    if not verified:
        raise OidcAuthError("id_token 签名未通过 JWKS 校验")

    # 标准 OIDC 核心声明校验
    current = now if now is not None else time.time()
    token_iss = str(claims.get("iss") or "").rstrip("/")
    if token_iss != issuer.rstrip("/"):
        raise OidcAuthError("id_token 签发者（iss）不匹配")

    aud = claims.get("aud")
    aud_list = [aud] if isinstance(aud, str) else (list(aud) if isinstance(aud, list) else [])
    if client_id not in aud_list:
        raise OidcAuthError("id_token 受众（aud）不包含当前 client_id")
    # OIDC Core 3.1.3.7: 多受众时必须存在 azp 且等于 client_id；存在 azp 时也必须匹配 client_id
    azp = claims.get("azp")
    if len(aud_list) > 1 and azp != client_id:
        raise OidcAuthError("id_token 多受众缺少匹配的授权方（azp）")
    if azp is not None and azp != client_id:
        raise OidcAuthError("id_token 授权方（azp）与 client_id 不匹配")

    token_nonce = str(claims.get("nonce") or "")
    if not expected_nonce or not secrets.compare_digest(token_nonce, expected_nonce):
        raise OidcAuthError("id_token nonce 校验失败")

    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or float(exp) <= current - 60:
        raise OidcAuthError("id_token 已过期")

    iat = claims.get("iat")
    if isinstance(iat, (int, float)) and float(iat) > current + 300:
        raise OidcAuthError("id_token 签发时间晚于当前时间")

    sub = str(claims.get("sub") or "").strip()
    if not sub:
        raise OidcAuthError("id_token 缺少 sub 主体标识")

    return claims


async def discover_oidc_provider(
    issuer: str, *, allow_insecure_loopback: bool = False, timeout: float = 8.0
) -> dict[str, str]:
    """拉取标准 ``/.well-known/openid-configuration`` 发现文档。"""
    clean_issuer = _validate_url(issuer, "Issuer URL", allow_insecure_loopback=allow_insecure_loopback)
    discovery_url = f"{clean_issuer}/.well-known/openid-configuration"
    async with _build_safe_http_client(
        timeout=timeout, allow_insecure_loopback=allow_insecure_loopback
    ) as client:
        resp = await client.get(discovery_url)
    if resp.status_code != 200:
        raise OidcError(f"无法读取 OIDC 发现文档（HTTP {resp.status_code}）")
    doc = resp.json()
    if not isinstance(doc, Mapping):
        raise OidcError("OIDC 发现文档格式无效")
    return {
        "issuer": _validate_url(
            str(doc.get("issuer") or clean_issuer),
            "issuer",
            allow_insecure_loopback=allow_insecure_loopback,
        ),
        "authorization_endpoint": _validate_url(
            str(doc.get("authorization_endpoint") or ""),
            "authorization_endpoint",
            allow_insecure_loopback=allow_insecure_loopback,
        ),
        "token_endpoint": _validate_url(
            str(doc.get("token_endpoint") or ""),
            "token_endpoint",
            allow_insecure_loopback=allow_insecure_loopback,
        ),
        "jwks_uri": _validate_url(
            str(doc.get("jwks_uri") or ""),
            "jwks_uri",
            allow_insecure_loopback=allow_insecure_loopback,
        ),
        "userinfo_endpoint": (
            _validate_url(
                str(doc.get("userinfo_endpoint") or ""),
                "userinfo_endpoint",
                allow_insecure_loopback=allow_insecure_loopback,
            )
            if str(doc.get("userinfo_endpoint") or "").strip()
            else ""
        ),
    }


@dataclass(frozen=True)
class OidcProviderRecord:
    id: str
    name: str
    issuer: str
    client_id: str
    has_client_secret: bool
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    userinfo_endpoint: str
    scopes: str
    allowed_domains: tuple[str, ...]
    auto_provision: bool
    enabled: bool
    updated_at: float

    def to_public_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "issuer": self.issuer}

    def to_admin_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "issuer": self.issuer,
            "clientId": self.client_id,
            "hasClientSecret": self.has_client_secret,
            "authorizationEndpoint": self.authorization_endpoint,
            "tokenEndpoint": self.token_endpoint,
            "jwksUri": self.jwks_uri,
            "userinfoEndpoint": self.userinfo_endpoint,
            "scopes": self.scopes,
            "allowedDomains": list(self.allowed_domains),
            "autoProvision": self.auto_provision,
            "enabled": self.enabled,
            "updatedAt": self.updated_at,
        }


class OidcService:
    """通用 OIDC 提供方配置、PKCE 状态机与成员账号绑定服务。"""

    def __init__(self, root: str | Path) -> None:
        self.root = str(Path(root).resolve())
        self.db_path = state_dir(self.root) / "members" / "oidc.sqlite3"
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            else:
                conn.execute("COMMIT")

    def _init_db(self) -> None:
        with closing(self._connect()) as conn:
            conn.executescript(_SCHEMA_SQL)
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    @staticmethod
    def _row_to_provider(row: sqlite3.Row) -> OidcProviderRecord:
        domains = json.loads(row["allowed_domains_json"] or "[]")
        return OidcProviderRecord(
            id=str(row["id"]),
            name=str(row["name"]),
            issuer=str(row["issuer"]),
            client_id=str(row["client_id"]),
            has_client_secret=bool(row["client_secret_sealed"]),
            authorization_endpoint=str(row["authorization_endpoint"]),
            token_endpoint=str(row["token_endpoint"]),
            jwks_uri=str(row["jwks_uri"]),
            userinfo_endpoint=str(row["userinfo_endpoint"] or ""),
            scopes=str(row["scopes"] or "openid profile email"),
            allowed_domains=tuple(str(d).lower() for d in domains if isinstance(d, str) and d.strip()),
            auto_provision=bool(row["auto_provision"]),
            enabled=bool(row["enabled"]),
            updated_at=float(row["updated_at"]),
        )

    def list_public_providers(self) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM oidc_providers WHERE enabled = 1 ORDER BY name ASC"
            ).fetchall()
            return [self._row_to_provider(r).to_public_dict() for r in rows]

    def list_admin_providers(self) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM oidc_providers ORDER BY updated_at DESC").fetchall()
            return [self._row_to_provider(r).to_admin_dict() for r in rows]

    def upsert_provider(
        self,
        *,
        provider_id: Optional[str] = None,
        name: str,
        issuer: str,
        client_id: str,
        client_secret: Optional[str] = None,
        authorization_endpoint: str,
        token_endpoint: str,
        jwks_uri: str,
        userinfo_endpoint: str = "",
        scopes: str = "openid profile email",
        allowed_domains: Sequence[str] = (),
        auto_provision: bool = False,
        enabled: bool = True,
        allow_insecure_loopback: bool = False,
    ) -> OidcProviderRecord:
        clean_name = str(name or "").strip()
        if not clean_name or len(clean_name) > 80:
            raise OidcError("OIDC 提供方名称长度须为 1–80 字符")
        clean_issuer = _validate_url(issuer, "issuer", allow_insecure_loopback=allow_insecure_loopback)
        clean_cid = str(client_id or "").strip()
        if not clean_cid or len(clean_cid) > 256:
            raise OidcError("client_id 不能为空")
        auth_ep = _validate_url(
            authorization_endpoint, "authorization_endpoint", allow_insecure_loopback=allow_insecure_loopback
        )
        tok_ep = _validate_url(
            token_endpoint, "token_endpoint", allow_insecure_loopback=allow_insecure_loopback
        )
        jwks = _validate_url(jwks_uri, "jwks_uri", allow_insecure_loopback=allow_insecure_loopback)
        clean_userinfo = (
            _validate_url(
                userinfo_endpoint, "userinfo_endpoint", allow_insecure_loopback=allow_insecure_loopback
            )
            if str(userinfo_endpoint or "").strip()
            else ""
        )
        domains = sorted({str(d).strip().lower().lstrip("@") for d in allowed_domains if str(d).strip()})
        pid = (provider_id or "").strip() or f"oidc_{uuid.uuid4().hex[:16]}"
        now = time.time()

        with self._tx() as conn:
            existing = conn.execute(
                "SELECT client_secret_sealed FROM oidc_providers WHERE id = ?", (pid,)
            ).fetchone()
            if client_secret is not None:
                sealed = _seal_secret(client_secret.strip())
            elif existing is not None:
                sealed = str(existing["client_secret_sealed"])
            else:
                sealed = ""

            conn.execute(
                """
                INSERT INTO oidc_providers (
                    id, name, issuer, client_id, client_secret_sealed,
                    authorization_endpoint, token_endpoint, jwks_uri, userinfo_endpoint,
                    scopes, allowed_domains_json, auto_provision, enabled, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    issuer = excluded.issuer,
                    client_id = excluded.client_id,
                    client_secret_sealed = excluded.client_secret_sealed,
                    authorization_endpoint = excluded.authorization_endpoint,
                    token_endpoint = excluded.token_endpoint,
                    jwks_uri = excluded.jwks_uri,
                    userinfo_endpoint = excluded.userinfo_endpoint,
                    scopes = excluded.scopes,
                    allowed_domains_json = excluded.allowed_domains_json,
                    auto_provision = excluded.auto_provision,
                    enabled = excluded.enabled,
                    updated_at = excluded.updated_at
                """,
                (
                    pid,
                    clean_name,
                    clean_issuer,
                    clean_cid,
                    sealed,
                    auth_ep,
                    tok_ep,
                    jwks,
                    clean_userinfo,
                    scopes.strip() or "openid profile email",
                    json.dumps(domains, ensure_ascii=False),
                    1 if auto_provision else 0,
                    1 if enabled else 0,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM oidc_providers WHERE id = ?", (pid,)).fetchone()
            assert row is not None
            return self._row_to_provider(row)

    def delete_provider(self, provider_id: str) -> None:
        with self._tx() as conn:
            cur = conn.execute("DELETE FROM oidc_providers WHERE id = ?", (provider_id,))
            if cur.rowcount == 0:
                raise OidcNotFound(f"OIDC 提供方不存在：{provider_id}")

    def open_desktop(self, challenge: str) -> dict[str, str]:
        """The window keeps the verifier. Browser-visible request IDs cannot redeem a session."""
        request_id, code = secrets.token_urlsafe(32), f"{secrets.randbelow(1_000_000):06d}"
        now = time.time()
        with self._tx() as conn:
            conn.execute("DELETE FROM oidc_desktop_requests WHERE expires_at <= ?", (now,))
            if conn.execute("SELECT COUNT(*) FROM oidc_desktop_requests").fetchone()[0] >= 4096:
                raise OidcError("等待确认的登录请求过多，请稍后重试")
            inserted = conn.execute(
                "INSERT OR IGNORE INTO oidc_desktop_requests (id,challenge,code,expires_at) "
                "VALUES (?,?,?,?)",
                (request_id, challenge, code, now + STATE_TTL_SECONDS),
            )
            if not inserted.rowcount:
                raise OidcError("请重新发起桌面登录")
        return {"requestId": request_id, "code": code}

    def desktop_code(self, request_id: str, browser_token: str, *, confirm: bool = False) -> str:
        """Only the browser session created by this request's callback can confirm it."""
        with self._tx() as conn:
            row = conn.execute(
                "SELECT code FROM oidc_desktop_requests "
                "WHERE id=? AND browser_session_hash=? AND approved=0 AND expires_at>?",
                (request_id, _sha256_hex(browser_token), time.time()),
            ).fetchone()
            if row is None:
                raise OidcAuthError("请重新发起桌面登录")
            if confirm:
                conn.execute("UPDATE oidc_desktop_requests SET approved=1 WHERE id=?", (request_id,))
            return str(row["code"])

    def redeem_desktop(self, verifier: str) -> Optional[str]:
        """Consume approval at most once, then revalidate the browser session under the account lock."""
        with self._tx() as conn:
            row = conn.execute(
                "SELECT id,browser_session_hash FROM oidc_desktop_requests "
                "WHERE challenge=? AND approved=1 AND expires_at>?",
                (pkce_s256_challenge(verifier), time.time()),
            ).fetchone()
            if row is None:
                return None
            conn.execute("DELETE FROM oidc_desktop_requests WHERE id=?", (row["id"],))
        return MemberAccounts(self.root).redeem_external_handoff(str(row["browser_session_hash"]))

    def _oidc_identity_scope(self) -> OidcIdentityScope:
        from src.gateway.account_access import DEFAULT_ACCOUNT_ORIGIN

        members = MemberRegistry(self.root).snapshot()["members"]
        return OidcIdentityScope(
            provisioned={
                (mid, record.get("account"), marker.removeprefix("oidc:"))
                for mid, record in members.items()
                if (marker := str(record.get("invited_by") or "")).startswith("oidc:")
            },
            providers={p["issuer"].rstrip("/") for p in self.list_admin_providers()},
            platforms={
                DEFAULT_ACCOUNT_ORIGIN,
                os.getenv("VORTOONE_PLATFORM_ISSUER", "").strip().rstrip("/"),
                os.getenv("VORTOONE_ACCOUNT_URL", "").strip().rstrip("/"),
            },
        )

    def list_bound_identities(self) -> list[dict[str, Any]]:
        """列出当前空间中已绑定/已撤销外部 OIDC 身份的成员清单。"""
        return MemberAccounts(self.root).list_external_identities(oidc_scope=self._oidc_identity_scope())

    def unbind_member_identity(self, member_id: str) -> dict[str, Any]:
        """强制解绑指定成员的外部 OIDC 身份并立即作废其全部外部 SSO 会话。"""
        target = str(member_id or "").strip()
        if not target:
            raise OidcError("member_id 不能为空")
        accounts = MemberAccounts(self.root)
        before = accounts.unbind_oidc_identity(target, self._oidc_identity_scope())
        if before is None:
            raise OidcNotFound(f"未找到成员 {target} 的有效外部 OIDC 绑定")
        return {
            "unbound": True,
            "memberId": target,
            "email": before["email"],
            "issuer": before["issuer"],
            "authMode": before["authMode"],
            "revokedSessions": before["activeExternalSessions"],
        }

    def start_login(
        self,
        provider_id: str,
        *,
        redirect_uri: str,
        return_to: str = "/workbench",
        desktop_request_id: Optional[str] = None,
        now: Optional[float] = None,
    ) -> dict[str, str]:
        current = now if now is not None else time.time()
        with self._tx() as conn:
            conn.execute("DELETE FROM oidc_states WHERE expires_at <= ?", (current,))
            row = conn.execute(
                "SELECT * FROM oidc_providers WHERE id = ? AND enabled = 1", (provider_id,)
            ).fetchone()
            if row is None:
                raise OidcNotFound(f"OIDC 提供方未启用或不存在：{provider_id}")
            provider = self._row_to_provider(row)

            state = secrets.token_urlsafe(32)
            nonce = secrets.token_urlsafe(24)
            code_verifier = secrets.token_urlsafe(48)
            safe_return = _validate_return_to(return_to)
            if desktop_request_id:
                linked = conn.execute(
                    "UPDATE oidc_desktop_requests SET state_hash=?,browser_session_hash=NULL "
                    "WHERE id=? AND expires_at>? AND approved=0",
                    (_sha256_hex(state), desktop_request_id, current),
                )
                if not linked.rowcount:
                    raise OidcAuthError("桌面登录已过期")
                safe_return = "/desktop/sign-in?" + urlencode(
                    {"provider": "oidc", "request": desktop_request_id, "done": "1"}
                )

            conn.execute(
                """
                INSERT INTO oidc_states (
                    state_hash, provider_id, code_verifier, nonce, redirect_uri, return_to, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _sha256_hex(state),
                    provider.id,
                    code_verifier,
                    nonce,
                    redirect_uri,
                    safe_return,
                    current + STATE_TTL_SECONDS,
                ),
            )

        query = urlencode(
            {
                "response_type": "code",
                "client_id": provider.client_id,
                "redirect_uri": redirect_uri,
                "scope": provider.scopes,
                "state": state,
                "nonce": nonce,
                "code_challenge": pkce_s256_challenge(code_verifier),
                "code_challenge_method": "S256",
            }
        )
        sep = "&" if "?" in provider.authorization_endpoint else "?"
        return {
            "providerId": provider.id,
            "state": state,
            "authorizationUrl": f"{provider.authorization_endpoint}{sep}{query}",
        }

    async def complete_login(
        self,
        *,
        state: str,
        code: str,
        token_exchanger: Optional[Callable[[dict[str, str], str], Awaitable[dict[str, Any]]]] = None,
        jwks_fetcher: Optional[Callable[[str], Awaitable[dict[str, Any]]]] = None,
        userinfo_fetcher: Optional[Callable[[str, str], Awaitable[dict[str, Any]]]] = None,
        now: Optional[float] = None,
    ) -> dict[str, Any]:
        """消费一次性 state → 用 PKCE code_verifier 换 token → 验 JWKS 签名（带轮换缓存）→ 可选 UserInfo 补全 → 绑定/登录成员账号。"""
        current = now if now is not None else time.time()
        clean_state = str(state or "").strip()
        clean_code = str(code or "").strip()
        if not clean_state or not clean_code:
            raise OidcAuthError("缺少 OIDC state 或授权码")

        with self._tx() as conn:
            st_row = conn.execute(
                "SELECT s.*, d.id AS desktop_id FROM oidc_states s "
                "LEFT JOIN oidc_desktop_requests d ON d.state_hash=s.state_hash WHERE s.state_hash=?",
                (_sha256_hex(clean_state),),
            ).fetchone()
            if st_row is None:
                raise OidcAuthError("OIDC 登录态不存在或已使用")
            # 原子单次消费，彻底阻断重放
            conn.execute("DELETE FROM oidc_states WHERE state_hash = ?", (_sha256_hex(clean_state),))
            if float(st_row["expires_at"]) <= current:
                raise OidcAuthError("OIDC 登录态已过期，请重新登录")
            p_row = conn.execute(
                "SELECT * FROM oidc_providers WHERE id = ? AND enabled = 1",
                (st_row["provider_id"],),
            ).fetchone()
            if p_row is None:
                raise OidcAuthError("OIDC 提供方已停用")
            provider = self._row_to_provider(p_row)
            client_secret = _unseal_secret(str(p_row["client_secret_sealed"] or ""))

        form = {
            "grant_type": "authorization_code",
            "code": clean_code,
            "redirect_uri": str(st_row["redirect_uri"]),
            "client_id": provider.client_id,
            "code_verifier": str(st_row["code_verifier"]),
        }
        if client_secret:
            form["client_secret"] = client_secret

        if token_exchanger is not None:
            token_payload = await token_exchanger(form, provider.token_endpoint)
        else:
            async with _build_safe_http_client(timeout=10.0) as http:
                tok_resp = await http.post(provider.token_endpoint, data=form)
            if tok_resp.status_code != 200:
                raise OidcAuthError(f"OIDC 换取令牌失败（HTTP {tok_resp.status_code}）")
            token_payload = tok_resp.json()

        id_token = str(token_payload.get("id_token") or "")
        if not id_token:
            raise OidcAuthError("OIDC 响应缺少 id_token")

        async def _fetch_fresh_jwks() -> dict[str, Any]:
            if jwks_fetcher is not None:
                fetched = await jwks_fetcher(provider.jwks_uri)
            else:
                async with _build_safe_http_client(timeout=10.0) as http:
                    jwks_resp = await http.get(provider.jwks_uri)
                if jwks_resp.status_code != 200:
                    raise OidcAuthError(f"无法获取 JWKS 公钥集（HTTP {jwks_resp.status_code}）")
                fetched = jwks_resp.json()
            if not isinstance(fetched, Mapping):
                raise OidcAuthError("JWKS 响应格式无效")
            _JWKS_CACHE.put(provider.jwks_uri, fetched, now=current)
            return dict(fetched)

        token_kid = _peek_jwt_kid(id_token)
        cached_jwks = _JWKS_CACHE.get(provider.jwks_uri, now=current)
        used_cache = False
        if cached_jwks is not None and _jwks_contains_kid(cached_jwks, token_kid):
            jwks = cached_jwks
            used_cache = True
        else:
            jwks = await _fetch_fresh_jwks()

        try:
            claims = verify_id_token(
                id_token,
                issuer=provider.issuer,
                client_id=provider.client_id,
                expected_nonce=str(st_row["nonce"]),
                jwks=jwks,
                now=current,
            )
        except OidcAuthError:
            if not used_cache:
                raise
            # 缓存公钥可能已轮换，穿透刷新 JWKS 重试一次（绝不循环）
            _JWKS_CACHE.invalidate(provider.jwks_uri)
            jwks = await _fetch_fresh_jwks()
            claims = verify_id_token(
                id_token,
                issuer=provider.issuer,
                client_id=provider.client_id,
                expected_nonce=str(st_row["nonce"]),
                jwks=jwks,
                now=current,
            )

        # 标准 OIDC Core §5.3：若 id_token 缺少 email 或 name 且配置了 userinfo_endpoint，
        # 用 access_token 兜底补全（适配飞书/钉钉/部分企业 IdP），并严格核对 sub 一致性。
        access_token = str(token_payload.get("access_token") or "").strip()
        if provider.userinfo_endpoint and access_token and (
            not claims.get("email") or not claims.get("name")
        ):
            if userinfo_fetcher is not None:
                userinfo = await userinfo_fetcher(provider.userinfo_endpoint, access_token)
            else:
                async with _build_safe_http_client(timeout=8.0) as http:
                    ui_resp = await http.get(
                        provider.userinfo_endpoint,
                        headers={"Authorization": f"Bearer {access_token}"},
                    )
                if ui_resp.status_code != 200:
                    raise OidcAuthError(f"OIDC UserInfo 请求失败（HTTP {ui_resp.status_code}）")
                userinfo = ui_resp.json()
            if isinstance(userinfo, Mapping):
                ui_sub = str(userinfo.get("sub") or "").strip()
                if not ui_sub or ui_sub != str(claims["sub"]).strip():
                    raise OidcAuthError("OIDC UserInfo 主体（sub）与 id_token 不匹配")
                merged = dict(claims)
                if not merged.get("email") and userinfo.get("email"):
                    merged["email"] = userinfo["email"]
                    if "email_verified" in userinfo:
                        merged["email_verified"] = userinfo["email_verified"]
                if not merged.get("name") and userinfo.get("name"):
                    merged["name"] = userinfo["name"]
                if not merged.get("preferred_username") and userinfo.get("preferred_username"):
                    merged["preferred_username"] = userinfo["preferred_username"]
                claims = merged

        result = self._resolve_member_session(provider, claims, return_to=str(st_row["return_to"]))
        if st_row["desktop_id"]:
            with self._tx() as conn:
                conn.execute(
                    "UPDATE oidc_desktop_requests SET browser_session_hash=? "
                    "WHERE state_hash=? AND approved=0 AND expires_at>?",
                    (_sha256_hex(result["sessionToken"]), st_row["state_hash"], current),
                )
        return result

    @staticmethod
    def _find_external_account(
        accounts: MemberAccounts, issuer: str, subject: str,
    ) -> Optional[dict[str, Any]]:
        # Sessions share accounts.json with bindings. Do not rebuild the whole directory on
        # every sign-in. A miss or a stale hint falls back to the same authoritative scan.
        try:
            index = MemberDirectoryIndex(accounts.root)
            hint = index.find_account_by_external(issuer, subject, candidate_only=True)
            candidate_id = str(hint["account_id"]) if hint else None
        except (OSError, sqlite3.Error, ValueError, KeyError, IndexError):
            return accounts.find_by_external_identity(issuer, subject)

        found = accounts.find_by_external_identity(issuer, subject, candidate_id=candidate_id)
        if (found or {}).get("id") != candidate_id:
            try:
                index.sync_if_stale()
            except (OSError, sqlite3.Error, ValueError):
                pass  # A cache refresh must never block the JSON result.
        return found

    def _resolve_member_session(
        self,
        provider: OidcProviderRecord,
        claims: Mapping[str, Any],
        *,
        return_to: str,
    ) -> dict[str, Any]:
        sub = str(claims["sub"]).strip()
        raw_email = str(claims.get("email") or "").strip()
        email = login_name(raw_email) if raw_email else ""
        email_verified = claims.get("email_verified") is True
        display_name = (
            str(claims.get("name") or claims.get("preferred_username") or "").strip()
            or (email.split("@")[0] if "@" in email else sub[:32])
        )[:64]

        if provider.allowed_domains:
            domain = email.rsplit("@", 1)[-1].lower() if "@" in email else ""
            if not domain or domain not in provider.allowed_domains:
                raise OidcAuthError(f"邮箱域名不在企业允许的白名单内：{domain or '(empty)'}")

        accounts = MemberAccounts(self.root)
        registry = MemberRegistry(self.root)

        # 1. 优先按已绑定的 (issuer, sub) 查找成员账号
        existing = self._find_external_account(accounts, provider.issuer, sub)
        if existing is not None:
            account_id = str(existing["id"])
            member_id = str(existing.get("member") or "")
            if not member_id:
                raise OidcAuthError("该 OIDC 账号尚未关联有效的组织成员")
            token = accounts.open_external_session(account_id, provider.issuer, sub)
            return {
                "accountId": account_id,
                "memberId": member_id,
                "email": existing.get("email") or email,
                "name": existing.get("name") or display_name,
                "sessionToken": token,
                "returnTo": _validate_return_to(return_to),
                "provisioned": False,
            }

        # 2. 尝试按已验证邮箱匹配既有成员并绑定 external_identity
        if email and email_verified:
            matched_aid = accounts.account_with_email(email)
            if matched_aid:
                acc = accounts.get(matched_aid)
                mid = str((acc or {}).get("member") or "")
                if mid:
                    try:
                        accounts.bind_external_identity(mid, provider.issuer, sub, verified_email=email)
                        token = accounts.open_external_session(matched_aid, provider.issuer, sub)
                    except (LookupError, ValueError) as err:
                        raise OidcAuthError("该邮箱对应的成员已有其他绑定或信息已变更，请联系管理员") from err
                    return {
                        "accountId": matched_aid,
                        "memberId": mid,
                        "email": email,
                        "name": (acc or {}).get("name") or display_name,
                        "sessionToken": token,
                        "returnTo": _validate_return_to(return_to),
                        "provisioned": False,
                    }

        # 3. 仅当管理员显式开启 auto_provision 且邮箱已验证时，自动开通 EVERYONE 身份组成员
        if not provider.auto_provision:
            raise OidcAuthError("当前组织未开启 OIDC 自动开通成员，请联系管理员邀请或绑定账号")
        if not email or not email_verified:
            raise OidcAuthError("OIDC 自动开通成员要求提供已验证邮箱（email_verified=true）")

        # The account and roster live in different stores. Compensate only the rows this call
        # created. Once both sides are linked, a session-write failure is safe to retry.
        with ExitStack() as rollback:
            account_id = accounts.create_external_only(email, display_name, provider.issuer, sub, oidc=True)
            rollback.callback(accounts.drop_account, account_id)

            def undo_roster_entry() -> None:
                # The registry can report a failed directory sync after replacing space.json.
                # Look up the newly reserved account even if provisioning never returned its ID.
                for mid, record in registry.snapshot()["members"].items():
                    if record.get("account") == account_id:
                        registry.remove_member(Principal(MEMBER, mid, self.root), mid)
                        break

            rollback.callback(undo_roster_entry)
            try:
                member_id = registry.provision_external_member(
                    name=display_name, email=email, account=account_id, issuer=provider.issuer,
                )
            except ValueError as err:
                raise OidcAuthError(str(err)) from err
            accounts.bind_member(account_id, member_id)
            rollback.pop_all()
        token = accounts.open_external_session(account_id, provider.issuer, sub)
        return {
            "accountId": account_id,
            "memberId": member_id,
            "email": email,
            "name": display_name,
            "sessionToken": token,
            "returnTo": _validate_return_to(return_to),
            "provisioned": True,
        }
