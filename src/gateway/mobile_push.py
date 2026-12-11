"""给主人的手机 App 推送（APNs），正文端到端加密（ADR-011 防线 4 / 审查 R10）。

正文不明文交给苹果：每条推送只带固定的占位文字和一段密文 ``enc``。App 的通知扩展（Notification Service
Extension）用 Secure Enclave 里的推送钥匙解密后替换显示——苹果和中间链路看不到内容，锁屏上照样能看到。

加密格式与 iOS ``SecKeyCreateDecryptedData(key, .eciesEncryptionStandardX963SHA256AESGCM, data)`` 一致：
临时 P-256 公钥（65 字节未压缩点）‖ AES-GCM 密文 ‖ 16 字节标签；共享密钥经 ANSI X9.63 KDF（SHA-256，
sharedInfo = 临时公钥）派生 16 字节密钥；Standard 变体的 IV 是 16 个零字节（每条推送的临时钥匙都不同，
所以同一 (key, IV) 不会重复）。

APNs 配置只从环境变量读（不在仓库、不进日志）：``VORTOONE_APNS_KEY_FILE``（.p8 私钥路径）、
``VORTOONE_APNS_KEY_ID``、``VORTOONE_APNS_TEAM_ID``、``VORTOONE_APNS_TOPIC``（App 的 bundle id）。
没配齐就不推，返回 False，不影响 IM 那一路。
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from src.gateway.mobile_devices import PushCategory

logger = logging.getLogger(__name__)

PLACEHOLDER = "有一条新消息，打开 VortoOne 查看"
_TOKEN = re.compile(r"[0-9a-f]{64,200}")
_HOSTS = {"production": "https://api.push.apple.com", "sandbox": "https://api.sandbox.push.apple.com"}
_JWT_TTL = 30 * 60                     # APNs 要求 1 小时内换新、不早于 20 分钟；取中间
_jwt_cache: dict[str, Any] = {}


def normalize_registration(apns_token: Any, push_key: Any, environment: Any) -> dict:
    from src.gateway.mobile_signing import normalize_public_key

    if not isinstance(apns_token, str) or not _TOKEN.fullmatch(apns_token.lower()):
        raise ValueError("APNs 设备令牌无效")
    if environment not in _HOSTS:
        raise ValueError("推送环境只能是 production 或 sandbox")
    return {"token": apns_token.lower(), "key": normalize_public_key(push_key), "environment": environment}


def encrypt(push_key_b64: str, text: str) -> str:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.x963kdf import X963KDF

    receiver = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), base64.b64decode(push_key_b64))
    ephemeral = ec.generate_private_key(ec.SECP256R1())
    ephemeral_raw = ephemeral.public_key().public_bytes(serialization.Encoding.X962,
                                                        serialization.PublicFormat.UncompressedPoint)
    shared = ephemeral.exchange(ec.ECDH(), receiver)
    key = X963KDF(algorithm=hashes.SHA256(), length=16, sharedinfo=ephemeral_raw).derive(shared)
    sealed = AESGCM(key).encrypt(b"\x00" * 16, text.encode("utf-8"), None)
    return base64.b64encode(ephemeral_raw + sealed).decode("ascii")


def configured() -> bool:
    return all(os.getenv(name, "").strip() for name in
               ("VORTOONE_APNS_KEY_FILE", "VORTOONE_APNS_KEY_ID", "VORTOONE_APNS_TEAM_ID", "VORTOONE_APNS_TOPIC"))


def _jwt(now: float) -> str:
    """APNs 的提供方令牌（ES256）。私钥每次从文件读、不缓存；令牌本身缓存 30 分钟。"""
    cached = _jwt_cache.get("token")
    if cached and now - _jwt_cache.get("issued", 0) < _JWT_TTL:
        return str(cached)
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

    with open(os.environ["VORTOONE_APNS_KEY_FILE"], "rb") as handle:
        private = serialization.load_pem_private_key(handle.read(), password=None)
    if not isinstance(private, ec.EllipticCurvePrivateKey):
        raise ValueError("APNs 私钥不是 EC 钥匙")

    def part(data: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(data, separators=(",", ":")).encode()).rstrip(b"=").decode()

    head = part({"alg": "ES256", "kid": os.environ["VORTOONE_APNS_KEY_ID"].strip()})
    body = part({"iss": os.environ["VORTOONE_APNS_TEAM_ID"].strip(), "iat": int(now)})
    r, s = decode_dss_signature(private.sign(f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256())))
    signature = base64.urlsafe_b64encode(r.to_bytes(32, "big") + s.to_bytes(32, "big")).rstrip(b"=").decode()
    token = f"{head}.{body}.{signature}"
    _jwt_cache.update(token=token, issued=now)
    return token


def payload(registration: dict, text: str) -> dict:
    return {"aps": {"alert": {"title": "VortoOne", "body": PLACEHOLDER}, "mutable-content": 1, "sound": "default"},
            "enc": encrypt(registration["key"], text[:2000])}


async def send(registration: dict, text: str, *, client: Any = None) -> str:
    """推一条；返回 ``ok`` / ``gone``（令牌已失效，调用方该清掉）/ ``failed``。不重试。"""
    import httpx

    url = f"{_HOSTS[registration['environment']]}/3/device/{registration['token']}"
    headers = {"authorization": f"bearer {_jwt(time.time())}", "apns-topic": os.environ["VORTOONE_APNS_TOPIC"].strip(),
               "apns-push-type": "alert", "apns-priority": "10"}
    own = client is None
    client = client or httpx.AsyncClient(http2=True, timeout=10)
    try:
        response = await client.post(url, headers=headers, json=payload(registration, text))
    except httpx.HTTPError as error:
        logger.warning("APNs 推送失败：%s", type(error).__name__)
        return "failed"
    finally:
        if own:
            await client.aclose()
    if response.status_code == 200:
        return "ok"
    reason = ""
    try:
        reason = str(response.json().get("reason") or "")
    except ValueError:
        pass
    if reason == "DeviceTokenNotForTopic":
        # 令牌本身没坏，是服务端的 topic 和 App 的 bundle id 对不上（例如 App 换了 bundle id 而
        # VORTOONE_APNS_TOPIC 还没改）。清掉登记会让改好 topic 后也推不到，所以只记日志。
        logger.warning("APNs 拒绝推送：VORTOONE_APNS_TOPIC 与这台手机上 App 的 bundle id 不符")
        return "failed"
    if response.status_code == 410 or reason in {"BadDeviceToken", "Unregistered"}:
        return "gone"
    if response.status_code == 403:
        _jwt_cache.clear()                # 令牌过期或被拒：下次重新签
    logger.warning("APNs 拒绝推送：%s %s", response.status_code, reason[:60])
    return "failed"


async def _push_via_platform(
    root: str,
    *,
    subject: str,
    text: str,
    route_hint: dict[str, Any] | None = None,
) -> bool:
    """通过瘦登录平台密文推送中继（P1 #6）投递 ECIES 加密通知；自建 VPS 无需持有苹果 .p8 证书。"""
    from src.gateway.platform_client import PlatformClientError, platform_client_from_root
    from src.workflow.home_identity import ensure_home_identity

    clean_sub = str(subject or "").strip()
    if not clean_sub:
        return False
    client = platform_client_from_root(root)
    if client is None:
        return False
    home_id = str(ensure_home_identity(root)["home_instance_id"])
    try:
        targets = await client.fetch_push_targets(home_id, subject=clean_sub)
    except PlatformClientError as error:
        logger.warning("拉取平台推送目标失败：%s", error)
        return False
    if not targets:
        return False

    envelopes: list[dict[str, Any]] = []
    snippet = text[:2000]
    for target in targets[:32]:
        if not isinstance(target, dict):
            continue
        dev_id = target.get("deviceId")
        pub_key = str(target.get("publicKey") or "").strip()
        if not dev_id or not pub_key:
            continue
        try:
            sealed = encrypt(pub_key, snippet)
        except Exception as error:  # noqa: BLE001 —— 单台设备公钥损坏不影响其它设备
            logger.warning("平台推送本地 ECIES 加密失败：%s", type(error).__name__)
            continue
        envelopes.append({"deviceId": dev_id, "ciphertext": sealed})
    if not envelopes:
        return False

    safe_hint = dict(route_hint) if isinstance(route_hint, dict) else {"kind": "notice"}
    try:
        res = await client.deliver_encrypted_push(
            home_id,
            subject=clean_sub,
            route_hint=safe_hint,
            envelopes=envelopes,
        )
        return int(res.get("delivered") or 0) > 0
    except (PlatformClientError, ValueError) as error:
        logger.warning("平台密文推送中继失败：%s", error)
        return False


def _member_subject(root: str, member_id: str, issuer: str) -> str | None:
    from src.workflow.members.accounts import Damaged, MemberAccounts

    try:
        accounts = MemberAccounts(root)
        account_id = accounts.account_of(member_id)
        account = accounts.get(account_id) if account_id else None
    except (Damaged, OSError, ValueError):
        return None
    external = (account or {}).get("external_identity")
    if isinstance(external, dict) and str(external.get("issuer") or "").strip().rstrip("/") == issuer:
        return str(external.get("subject") or "").strip() or None
    return None


async def has_push_targets(root: str, member_id: str | None) -> bool | None:
    """Check the same direct and relay registrations used by push_member and push_owner.

    Return None for unavailable registration data so patrol does not reset its baseline.
    """
    from src.gateway.member_devices import MemberDevices
    from src.gateway.mobile_devices import MobileDevices, MobileStoreError
    from src.gateway.platform_client import PlatformClientError, owner_external_subject, platform_client_from_root
    from src.workflow.home_identity import ensure_home_identity

    direct_unavailable = False
    if configured():
        try:
            store = MobileDevices(root) if member_id is None else MemberDevices(root, member_id)
            if store.push_targets():
                return True
        except (MobileStoreError, OSError, ValueError):
            direct_unavailable = True
    client = platform_client_from_root(root)
    if client is not None:
        subject = (owner_external_subject(root, client.base_url) if member_id is None
                   else _member_subject(root, member_id, client.base_url))
        if subject:
            try:
                home_id = str(ensure_home_identity(root)["home_instance_id"])
                if await client.fetch_push_targets(home_id, subject=subject):
                    return True
            except PlatformClientError:
                return None
    return None if direct_unavailable else False


async def push_owner(
    root: str,
    text: str,
    *,
    category: PushCategory | None = None,
    route_hint: dict[str, Any] | None = None,
) -> bool:
    """推给这台助理所有已登记推送的 App 设备（支持本地直推 APNs 与瘦登录平台密文中继）。"""
    from src.gateway.mobile_devices import MobileDevices
    from src.gateway.platform_client import owner_external_subject, platform_client_from_root

    store = MobileDevices(root)
    try:
        if category is not None and not store.push_preferences().get(category, False):
            return False
    except Exception as error:  # noqa: BLE001
        logger.warning("读取推送偏好失败：%s", type(error).__name__)
        return False

    delivered = False
    if configured():
        try:
            targets = store.push_targets()
        except Exception as error:  # noqa: BLE001 —— 推送是附加通道，读不到登记不影响 IM
            logger.warning("读取推送登记失败：%s", type(error).__name__)
            targets = []
        for device_id, registration in targets:
            try:
                result = await send(registration, text)
            except Exception as error:  # noqa: BLE001 —— 单台设备失败不拖累其它设备和 IM
                logger.warning("APNs 推送异常：%s", type(error).__name__)
                continue
            if result == "gone":
                store.forget_push(device_id, registration["token"])
            delivered = delivered or result == "ok"

    plat_client = platform_client_from_root(root)
    if plat_client is not None:
        owner_sub = owner_external_subject(root, plat_client.base_url)
        if owner_sub:
            hint = route_hint if route_hint is not None else ({"kind": category} if category else {"kind": "notice"})
            relay_ok = await _push_via_platform(root, subject=owner_sub, text=text, route_hint=hint)
            delivered = delivered or relay_ok
    return delivered


async def push_member(
    root: str,
    member_id: str,
    text: str,
    *,
    route_hint: dict[str, Any] | None = None,
) -> bool:
    """推给这个成员自己登记的手机（支持本地直推 APNs 与瘦登录平台密文中继），绝不碰所有者的。"""
    from src.gateway.member_devices import MemberDevices
    from src.gateway.platform_client import platform_client_from_root

    delivered = False
    if configured():
        try:
            store = MemberDevices(root, member_id)
            targets = store.push_targets()
        except Exception as error:  # noqa: BLE001 —— 读不到登记就不推，不影响别人
            logger.warning("读取成员的推送登记失败：%s", type(error).__name__)
            targets = []
        for device_id, registration in targets:
            try:
                result = await send(registration, text)
            except Exception as error:  # noqa: BLE001 —— 单台设备失败不拖累其它设备
                logger.warning("APNs 推送异常：%s", type(error).__name__)
                continue
            if result == "gone":
                store.forget_push(device_id, registration["token"])
            delivered = delivered or result == "ok"

    plat_client = platform_client_from_root(root)
    if plat_client is not None:
        subject = _member_subject(root, member_id, plat_client.base_url)
        if subject:
            relay_ok = await _push_via_platform(
                root,
                subject=subject,
                text=text,
                route_hint=route_hint or {"kind": "message"},
            )
            delivered = delivered or relay_ok
    return delivered
