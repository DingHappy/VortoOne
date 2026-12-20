"""Mobile Gateway v2：统一登录会话、白名单协作代理与实时 WebSocket（ADR-036）。

安全设计：
- 仅注册精确静态 HTTP 路径（全部显式登记在 `MOBILE_SELF_AUTHENTICATED`，无前缀豁免）。
- 模块顶层不导入 `src.web.server`、`src.web.runtime`、`src.gateway.runtime` 或 `src.llm.client`，
  确保独立手机网关进程（`mobile_server.py`）始终保持无执行隔离。
- 所有者审批写操作强制校验 Secure Enclave `approval` 钥匙硬件签名与防重放 nonce，
  并拒绝 `requiresLocalOwner` 高危动作。
- 成员会话每次请求重新核验在册状态，在主服务侧经 `MemberAPIRouter` fail-closed 鉴权。
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import os
import re
import time
import uuid
from typing import Any, Dict, Literal, Optional
from urllib.parse import quote, urlencode

from fastapi import APIRouter, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
import httpx
from pydantic import BaseModel, ConfigDict, Field

from src.gateway import mobile_signing as signing
from src.gateway.account_registration import AccountRegistration
from src.gateway.mobile_devices import MobileStoreError
from src.gateway.mobile_v2_sessions import (
    AssertionRejected,
    MobileV2AuthError,
    MobileV2Sessions,
    MobileV2StoreError,
    sign_bridge_principal,
    verify_platform_assertion,
)
from src.web.mobile_v2_bridge import (
    DEVICE_HEADER,
    MEMBER_HEADER,
    PROOF_HEADER,
    RELAY_HEADER,
    ROLE_HEADER,
)
from src.workflow.home_identity import ensure_home_identity
from src.workflow.members.accounts import EXTERNAL_ONLY, Damaged, Locked, MemberAccounts, WrongCredentials
from src.workflow.members.owner_account import OwnerAccount
from src.workflow.members.registry import MemberRegistry

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/mobile/v2", tags=["mobile-v2"])

_PRIVATE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
_RELAY_URL_ENV = "VORTOONE_APP_RELAY_URL"
_RELAY_TOKEN_ENV = "VORTOONE_APP_RELAY_TOKEN"
_APP_ORG_NAMESPACE = uuid.UUID("6f1d2a57-6f0e-4f0b-9c7e-0a7e5c0f1a11")


def _reply(payload: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers=_PRIVATE)


def _error(status: int, code: str, message: str) -> JSONResponse:
    return _reply({"error": {"code": code, "message": message}, "detail": message}, status=status)


def _home_id(root: str) -> str:
    return str(ensure_home_identity(root)["home_instance_id"])


def _org_id(root: str) -> str:
    return str(uuid.uuid5(_APP_ORG_NAMESPACE, f"home:{os.path.realpath(root)}"))


def _extract_bearer(headers) -> str:
    raw = str(headers.get("authorization", "")).strip()
    if not raw.startswith("Bearer "):
        return ""
    return raw[7:].strip()


def _verify_active_member(root: str, member_id: str, account_id: Optional[str]) -> bool:
    try:
        record = MemberRegistry(root).snapshot()["members"].get(member_id)
    except (ValueError, OSError):
        return False
    if record is None:
        return False
    if account_id and record.get("account") and record.get("account") != account_id:
        return False
    # Check handover codes and existing devices as well as newly exchanged assertions.
    linked_id = record.get("account") or account_id
    if linked_id:
        try:
            account = MemberAccounts(root).get(linked_id)
        except (Damaged, OSError, ValueError):
            return False
        if account and account.get("auth_mode") == EXTERNAL_ONLY:
            return False
    return True


def _authenticate(request: Request) -> Dict[str, Any]:
    root = os.getcwd()
    token = _extract_bearer(request.headers)
    if not token:
        raise HTTPException(status_code=401, detail="缺少移动会话凭据")
    try:
        session = MobileV2Sessions(root).authenticate(token)
    except MobileV2AuthError as error:
        raise HTTPException(status_code=401, detail=str(error)) from None
    except MobileV2StoreError as error:
        raise HTTPException(status_code=503, detail=str(error)) from None
    if session.get("role") == "member":
        if not _verify_active_member(root, str(session.get("member_id") or ""), session.get("account_id")):
            MobileV2Sessions(root).revoke(str(session.get("device_id") or ""))
            raise HTTPException(status_code=401, detail="成员资格已失效，请重新登录")
    return session


def _bridge_target(request: Request) -> tuple[Optional[str], Optional[Any], str]:
    """返回 (relay_base_url, asgi_app, shared_secret)。"""
    inprocess = str(getattr(getattr(request.app, "state", None), "mobile_v2_inprocess_token", "") or "").strip()
    if inprocess:
        return None, request.app, inprocess
    relay_url = os.getenv(_RELAY_URL_ENV, "").strip().rstrip("/")
    relay_token = os.getenv(_RELAY_TOKEN_ENV, "").strip()
    if relay_url and relay_token:
        return relay_url, None, relay_token
    raise HTTPException(status_code=503, detail="当前手机网关尚未连接到常驻主服务")


def _bridge_headers(session: Dict[str, Any], secret: str) -> Dict[str, str]:
    role: Literal["owner", "member"] = "owner" if session.get("role") == "owner" else "member"
    member_id = str(session.get("member_id") or "") if role == "member" else ""
    device_id = str(session.get("device_id") or "")
    ts = int(time.time())
    proof = sign_bridge_principal(
        relay_token=secret,
        role=role,
        member_id=member_id or None,
        device_id=device_id,
        timestamp=ts,
    )
    headers = {
        RELAY_HEADER: secret,
        ROLE_HEADER: role,
        DEVICE_HEADER: device_id,
        PROOF_HEADER: proof,
        "Origin": "http://127.0.0.1",
        "Accept": "application/json",
    }
    if member_id:
        headers[MEMBER_HEADER] = member_id
    return headers


async def _proxy_app(
    request: Request,
    session: Dict[str, Any],
    method: str,
    app_path: str,
    *,
    params: Optional[Dict[str, Any]] = None,
    json_body: Optional[Dict[str, Any]] = None,
    timeout: float = 20.0,
) -> tuple[int, Any]:
    relay_url, asgi_app, secret = _bridge_target(request)
    headers = _bridge_headers(session, secret)
    clean_params = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
    try:
        if asgi_app is not None:
            transport = httpx.ASGITransport(app=asgi_app, client=("127.0.0.1", 0))
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1", timeout=timeout) as client:
                resp = await client.request(method, app_path, params=clean_params, json=json_body, headers=headers)
        else:
            async with httpx.AsyncClient(base_url=str(relay_url), timeout=timeout) as client:
                resp = await client.request(method, app_path, params=clean_params, json=json_body, headers=headers)
    except httpx.HTTPError:
        raise HTTPException(status_code=503, detail="常驻主服务暂时不可达") from None

    if resp.status_code == 204 or not resp.content:
        return resp.status_code, None
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, {"detail": resp.text[:400]}


async def _proxy_app_raw(
    request: Request,
    session: Dict[str, Any],
    method: str,
    app_path: str,
    *,
    params: Optional[Dict[str, Any]] = None,
    files: Optional[Dict[str, Any]] = None,
    data: Optional[Dict[str, Any]] = None,
) -> httpx.Response:
    relay_url, asgi_app, secret = _bridge_target(request)
    headers = _bridge_headers(session, secret)
    headers["Accept"] = "*/*"
    clean_params = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
    try:
        if asgi_app is not None:
            transport = httpx.ASGITransport(app=asgi_app, client=("127.0.0.1", 0))
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1", timeout=30.0) as client:
                return await client.request(method, app_path, params=clean_params, files=files, data=data, headers=headers)
        async with httpx.AsyncClient(base_url=str(relay_url), timeout=30.0) as client:
            return await client.request(method, app_path, params=clean_params, files=files, data=data, headers=headers)
    except httpx.HTTPError:
        raise HTTPException(status_code=503, detail="常驻主服务暂时不可达") from None


def _forward_response(status: int, payload: Any) -> JSONResponse:
    if status == 204 or payload is None:
        return _reply({"ok": True}, status=200 if status == 204 else status)
    return _reply(payload, status=status)


def _home_org_prefix(root: str) -> str:
    return f"/api/app/organizations/{quote(_org_id(root), safe='')}"


# ── 发现与统一会话登录 ────────────────────────────────────────────────────────


@router.get("/discovery")
async def discovery():
    root = os.getcwd()
    home_id = _home_id(root)
    issuer = (os.getenv("VORTOONE_PLATFORM_ISSUER") or os.getenv("VORTOONE_ACCOUNT_URL") or "").strip().rstrip("/")
    assertion_on = bool(
        os.getenv("VORTOONE_PLATFORM_ASSERTION_SECRET", "").strip()
        or os.getenv("VORTOONE_PLATFORM_PUBLIC_KEY", "").strip()
    )
    email_on = os.getenv("VORTOONE_MOBILE_V2_EMAIL_LOGIN", "1").strip() != "0"
    home_name = os.getenv("VORTOONE_HOME_NAME", "").strip() or "VortoOne"
    try:
        reg = AccountRegistration(root).read().get("registration")
        if isinstance(reg, dict) and reg.get("name"):
            home_name = str(reg["name"])
    except (MobileStoreError, ValueError, OSError):
        pass
    return _reply(
        {
            "homeId": home_id,
            "name": home_name,
            "apiVersion": 2,
            "platformIssuer": issuer or None,
            "platformAssertionEnabled": assertion_on,
            "emailLoginEnabled": email_on,
            "ownerOAuthPath": "/api/mobile/native/authorize",
        }
    )


class _AssertionExchangeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assertion: str = Field(min_length=16, max_length=8192)
    inviteToken: Optional[str] = Field(default=None, max_length=256)
    displayName: Optional[str] = Field(default=None, max_length=64)
    deviceName: str = Field(default="iPhone", max_length=64)
    platform: str = Field(default="ios", max_length=24)


@router.post("/session/exchange")
async def exchange_platform_assertion(body: _AssertionExchangeBody):
    """用统一登录平台签发的短期一次性断言换取本家的 `v2m_` 移动设备会话（所有者、已绑定成员，或凭邀请令牌自动绑定加入）。"""
    import secrets
    from src.workflow.members.registry import Missing as RegistryMissing, Refused as RegistryRefused

    root = os.getcwd()
    home_id = _home_id(root)
    try:
        verified = verify_platform_assertion(body.assertion, expected_home_id=home_id)
    except AssertionRejected as error:
        return _error(401, "assertion_rejected", str(error))

    role: Optional[Literal["owner", "member"]] = None
    member_id: Optional[str] = None
    account_id: Optional[str] = None

    try:
        reg = AccountRegistration(root).read().get("registration")
    except (MobileStoreError, ValueError, OSError):
        reg = None
    if isinstance(reg, dict):
        owner = reg.get("owner") or {}
        if (
            str(owner.get("issuer") or "").strip().rstrip("/") == verified.issuer
            and str(owner.get("subject") or "").strip() == verified.subject
        ):
            role = "owner"

    if role is None:
        try:
            found = MemberAccounts(root).find_by_external_identity(
                verified.issuer, verified.subject, include_reserved=True
            )
        except (Damaged, OSError, ValueError):
            found = None
        if found and found.get("auth_mode") == EXTERNAL_ONLY:
            return _error(403, "not_member", "当前平台账号尚未加入或绑定到此工作空间")
        if found and _verify_active_member(root, str(found["member"]), str(found["id"])):
            role = "member"
            member_id = str(found["member"])
            account_id = str(found["id"])

    store = MobileV2Sessions(root)
    consumed_jti = False

    # 安全自动关联（P0 #4）：若本空间已有尚未绑定平台身份的所有者或成员，且平台断言携带已验证的精确匹配邮箱，
    # 首次统一平台登录即可无缝关联（若已绑定其他 subject 则始终 fail-closed 绝不覆盖）。
    verified_email_auto = str(verified.email or "").strip().lower()
    if role is None and verified.email_verified and verified_email_auto:
        if reg is None:
            owner_profile = OwnerAccount(root).profile()
            owner_email = str((owner_profile or {}).get("email") or "").strip().lower()
            if owner_email and owner_email == verified_email_auto:
                from src.gateway.account_access import AccountIdentity
                from src.gateway.account_registration import AccountOwnerMismatch
                from src.gateway.account_service import AccountSession

                try:
                    identity = AccountIdentity(verified.issuer, verified.subject)
                except ValueError:
                    identity = None
                if identity is not None:
                    try:
                        store.consume_assertion_jti(verified.jti, verified.expires_at)
                        consumed_jti = True
                    except AssertionRejected as error:
                        return _error(401, "assertion_replayed", str(error))
                    except MobileV2StoreError as error:
                        return _error(503, "store_unavailable", str(error))
                    try:
                        reg_info = AccountRegistration(root).read()
                        home_name = (
                            os.getenv("VORTOONE_HOME_NAME", "").strip()
                            or str((owner_profile or {}).get("name") or "").strip()
                            or "VortoOne"
                        )[:80]
                        AccountRegistration(root).register(
                            AccountSession(identity, device_id=1),
                            home_name,
                            int(reg_info.get("revision") or 0),
                        )
                        role = "owner"
                    except (AccountOwnerMismatch, MobileStoreError, ValueError, OSError):
                        pass

        if role is None:
            accounts_auto = MemberAccounts(root)
            try:
                existing_id = accounts_auto.account_with_email(verified_email_auto)
                existing = accounts_auto.get(existing_id) if existing_id else None
            except (Damaged, OSError, ValueError):
                existing_id, existing = None, None
            if (
                existing_id
                and existing
                and existing.get("member")
                and existing.get("auth_mode") != EXTERNAL_ONLY
                and existing.get("external_identity") is None
                and _verify_active_member(root, str(existing["member"]), existing_id)
            ):
                try:
                    if not consumed_jti:
                        store.consume_assertion_jti(verified.jti, verified.expires_at)
                        consumed_jti = True
                except AssertionRejected as error:
                    return _error(401, "assertion_replayed", str(error))
                except MobileV2StoreError as error:
                    return _error(503, "store_unavailable", str(error))
                try:
                    accounts_auto.bind_external_identity(
                        str(existing["member"]), verified.issuer, verified.subject
                    )
                    role = "member"
                    member_id = str(existing["member"])
                    account_id = existing_id
                    from src.gateway.platform_client import PlatformClientError, directory_client_from_root

                    plat_client = directory_client_from_root(root)
                    if plat_client is not None:
                        try:
                            await plat_client.sync_member(home_id, subject=verified.subject, role="member")
                        except PlatformClientError as error:
                            logger.warning("自动关联成员后同步平台目录失败（下次心跳将对账）：%s", error)
                except (Damaged, OSError, ValueError, LookupError):
                    pass

    if role is None and body.inviteToken and body.inviteToken.strip():
        invite_token = body.inviteToken.strip()
        registry = MemberRegistry(root)
        accounts = MemberAccounts(root)
        try:
            preview = registry.invitation(invite_token)
        except (OSError, ValueError):
            preview = None
        if preview is None:
            return _error(403, "invalid_invite", "邀请链接无效或已过期")

        verified_email = str(verified.email or "").strip().lower()
        invited_email = str(preview.get("email") or "").strip().lower()
        if invited_email and verified_email and invited_email != verified_email:
            return _error(403, "invite_email_mismatch", "该邀请仅限受邀邮箱本人使用")
        if invited_email and not verified_email:
            return _error(403, "invite_email_mismatch", "平台断言缺少邮箱信息，无法核对受邀邮箱")
        effective_email = verified_email or invited_email
        if not effective_email:
            return _error(400, "missing_email", "平台断言缺少邮箱信息，无法自动激活邀请")

        display_name = (
            str(verified.name or "").strip()
            or str(body.displayName or "").strip()
            or effective_email.split("@", 1)[0]
            or "成员"
        )[:64]

        try:
            store.consume_assertion_jti(verified.jti, verified.expires_at)
            consumed_jti = True
        except AssertionRejected as error:
            return _error(401, "assertion_replayed", str(error))
        except MobileV2StoreError as error:
            return _error(503, "store_unavailable", str(error))

        try:
            existing_acct_id = accounts.account_with_email(effective_email)
            if existing_acct_id is not None:
                existing_acct = accounts.get(existing_acct_id)
                if existing_acct and existing_acct.get("auth_mode") == EXTERNAL_ONLY:
                    return _error(403, "not_member", "当前平台账号尚未加入或绑定到此工作空间")
                if existing_acct and existing_acct.get("member") and _verify_active_member(
                    root, str(existing_acct["member"]), existing_acct_id
                ):
                    return _error(409, "email_already_member", "该邮箱已经是本空间成员，请先在设置中绑定平台账号")
                acct_id = existing_acct_id
            else:
                acct_id = accounts.create(effective_email, display_name, secrets.token_urlsafe(24))

            mine = next(
                (
                    mid
                    for mid, rec in registry.snapshot()["members"].items()
                    if rec.get("account") == acct_id
                ),
                None,
            )
            if mine is None:
                mine = registry.accept_invitation(
                    invite_token,
                    display_name,
                    email=effective_email,
                    account=acct_id,
                )
            accounts.bind_member(acct_id, mine)
            accounts.bind_external_identity(mine, verified.issuer, verified.subject)
        except (RegistryMissing, RegistryRefused) as error:
            return _error(403, "invalid_invite", str(error))
        except (Damaged, OSError, ValueError, LookupError) as error:
            return _error(400, "invite_bind_failed", str(error))

        # 两阶段邀请确认（P0 #2）：仅在本家成功接纳成员并完成绑定后，才通知瘦登录平台核销邀请并写入成员目录
        from src.gateway.platform_client import PlatformClientError, directory_client_from_root

        plat_client = directory_client_from_root(root)
        if plat_client is not None:
            try:
                await plat_client.confirm_invite(
                    home_id,
                    home_invite_token=invite_token,
                    subject=verified.subject,
                    role="member",
                )
            except PlatformClientError as error:
                logger.warning("通知瘦登录平台确认邀请失败（本家已接纳成员，下次心跳对账将补齐）：%s", error)

        role = "member"
        member_id = mine
        account_id = acct_id

    if role is None:
        return _error(403, "not_member", "当前平台账号尚未加入或绑定到此工作空间")

    try:
        if not consumed_jti:
            store.consume_assertion_jti(verified.jti, verified.expires_at)
        token, device = store.issue(
            role=role,
            device_name=body.deviceName,
            member_id=member_id,
            account_id=account_id,
            external_identity={"issuer": verified.issuer, "subject": verified.subject},
            platform=body.platform,
        )
    except AssertionRejected as error:
        return _error(401, "assertion_replayed", str(error))
    except MobileV2StoreError as error:
        return _error(503, "store_unavailable", str(error))

    return _reply({"token": token, "homeId": home_id, "role": role, "memberId": member_id, "device": device})


class _EmailSignInBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)
    deviceName: str = Field(default="iPhone", max_length=64)
    platform: str = Field(default="ios", max_length=24)


@router.post("/session/email")
async def sign_in_email(body: _EmailSignInBody):
    """自建服务器高级入口 / 阶段 1 直连：用本空间邮箱与密码换取 `v2m_` 移动会话。"""
    if os.getenv("VORTOONE_MOBILE_V2_EMAIL_LOGIN", "1").strip() == "0":
        return _error(403, "email_login_disabled", "该空间已关闭邮箱密码直连，请使用统一平台登录")
    root = os.getcwd()
    home_id = _home_id(root)
    role: Optional[Literal["owner", "member"]] = None
    member_id: Optional[str] = None
    account_id: Optional[str] = None

    try:
        owner_ok = OwnerAccount(root).sign_in(body.email, body.password)
    except Locked as error:
        return _error(429, "locked", str(error))
    except WrongCredentials:
        return _error(401, "wrong_credentials", "邮箱或密码不对")
    except (Damaged, OSError, ValueError):
        owner_ok = False

    if owner_ok:
        role = "owner"
    else:
        try:
            acct_id, _web_token = MemberAccounts(root).sign_in(body.email, body.password)
            acct = MemberAccounts(root).get(acct_id)
        except Locked as error:
            return _error(429, "locked", str(error))
        except WrongCredentials:
            return _error(401, "wrong_credentials", "邮箱或密码不对")
        except (Damaged, OSError, ValueError) as error:
            return _error(503, "accounts_unavailable", str(error))
        if not acct or not acct.get("member") or not _verify_active_member(root, str(acct["member"]), acct_id):
            return _error(403, "not_member", "该账号尚未加入此工作空间")
        role = "member"
        member_id = str(acct["member"])
        account_id = acct_id

    try:
        token, device = MobileV2Sessions(root).issue(
            role=role,
            device_name=body.deviceName,
            member_id=member_id,
            account_id=account_id,
            platform=body.platform,
        )
    except MobileV2StoreError as error:
        return _error(503, "store_unavailable", str(error))
    return _reply({"token": token, "homeId": home_id, "role": role, "memberId": member_id, "device": device})


class _OwnerTokenExchangeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    oneTimeToken: Optional[str] = Field(default=None, max_length=256)
    nativeSessionToken: Optional[str] = Field(default=None, max_length=256)
    deviceName: str = Field(default="iPhone", max_length=64)
    platform: str = Field(default="ios", max_length=24)


@router.post("/session/owner-token")
async def exchange_owner_or_handover_token(body: _OwnerTokenExchangeBody, request: Request):
    """兼容桌面端一次性手机登录码（phone-sign-in）或既有原生 OAuth 会话换发 `v2m_` 移动会话。"""
    root = os.getcwd()
    home_id = _home_id(root)
    role: Optional[Literal["owner", "member"]] = None
    member_id: Optional[str] = None
    account_id: Optional[str] = None

    if body.oneTimeToken:
        from src.workflow.members.one_time import PENDING

        target = PENDING.redeem(body.oneTimeToken.strip())
        if target == "owner":
            role = "owner"
        elif isinstance(target, str) and target.startswith("account:"):
            acct_id = target.removeprefix("account:")
            acct = MemberAccounts(root).get(acct_id)
            if acct and acct.get("member") and _verify_active_member(root, str(acct["member"]), acct_id):
                role = "member"
                member_id = str(acct["member"])
                account_id = acct_id
    elif body.nativeSessionToken:
        from src.web.routers.mobile_browser import manager as native_manager

        try:
            sess = native_manager(request).find_native(body.nativeSessionToken.strip())
            if sess is not None and sess.config.root == root:
                role = "owner"
        except Exception:
            role = None

    if role is None:
        return _error(401, "invalid_token", "登录凭据无效或已过期")

    token, device = MobileV2Sessions(root).issue(
        role=role,
        device_name=body.deviceName,
        member_id=member_id,
        account_id=account_id,
        platform=body.platform,
    )
    return _reply({"token": token, "homeId": home_id, "role": role, "memberId": member_id, "device": device})


@router.post("/session/logout")
async def logout(request: Request):
    session = _authenticate(request)
    MobileV2Sessions(os.getcwd()).revoke(str(session["device_id"]))
    return _reply({"ok": True})


class _BindPlatformBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assertion: str = Field(min_length=16, max_length=8192)
    platformAccessToken: Optional[str] = Field(default=None, min_length=16, max_length=1024)
    publicEndpoint: Optional[str] = Field(default=None, max_length=512)
    homeName: Optional[str] = Field(default=None, max_length=80)


@router.post("/account/bind-platform")
async def bind_platform_account(body: _BindPlatformBody, request: Request):
    """将当前已登录的本空间账号（所有者或成员）显式绑定到统一登录平台身份，实现跨设备工作空间目录自动发现。"""
    session = _authenticate(request)
    root = os.getcwd()
    home_id = _home_id(root)

    try:
        verified = verify_platform_assertion(body.assertion, expected_home_id=home_id)
    except AssertionRejected as error:
        return _error(401, "assertion_rejected", str(error))

    store = MobileV2Sessions(root)
    try:
        store.consume_assertion_jti(verified.jti, verified.expires_at)
    except AssertionRejected as error:
        return _error(401, "assertion_replayed", str(error))
    except MobileV2StoreError as error:
        return _error(503, "store_unavailable", str(error))

    from src.gateway.platform_client import (
        PlatformBindingStore,
        PlatformClientError,
        directory_client_from_root,
        register_home_with_platform,
        sync_platform_heartbeat_once,
    )
    from src.gateway.remote_access import directory_sync_enabled

    role = str(session.get("role") or "")
    home_registered = False
    platform_synced = False

    if role == "owner":
        from src.gateway.account_access import AccountIdentity, account_origin
        from src.gateway.account_registration import AccountOwnerMismatch
        from src.gateway.account_service import AccountSession

        reg_store = AccountRegistration(root)
        try:
            reg_info = reg_store.read()
        except (MobileStoreError, ValueError, OSError) as error:
            return _error(503, "store_unavailable", str(error))
        current_reg = reg_info.get("registration")
        if isinstance(current_reg, dict):
            current_owner = current_reg.get("owner") or {}
            if (
                str(current_owner.get("issuer") or "").strip().rstrip("/") != verified.issuer
                or str(current_owner.get("subject") or "").strip() != verified.subject
            ):
                return _error(409, "owner_already_bound", "本空间已绑定到另一个平台所有者账号，请先解绑")

        home_name = (
            str(body.homeName or "").strip()
            or str((current_reg or {}).get("name") or "").strip()
            or os.getenv("VORTOONE_HOME_NAME", "").strip()
            or "VortoOne"
        )[:80]
        try:
            identity = AccountIdentity(verified.issuer, verified.subject)
            reg_store.register(
                AccountSession(identity, device_id=1),
                home_name,
                int(reg_info.get("revision") or 0),
            )
        except AccountOwnerMismatch as error:
            return _error(409, "owner_already_bound", str(error))
        except (MobileStoreError, OSError) as error:
            return _error(503, "store_unavailable", str(error))
        except ValueError as error:
            return _error(400, "invalid_identity", str(error))

        endpoint_raw = (
            str(body.publicEndpoint or "").strip()
            or os.getenv("VORTOONE_MOBILE_PUBLIC_ORIGIN", "").strip()
            or os.getenv("VORTOONE_PUBLIC_URL", "").strip()
        ).rstrip("/")
        sync_directory = directory_sync_enabled(root)
        if sync_directory and body.platformAccessToken and endpoint_raw:
            try:
                valid_endpoint = account_origin(endpoint_raw)
                platform_base = account_origin(verified.issuer)
                reg_resp = await register_home_with_platform(
                    platform_url=platform_base,
                    access_token=body.platformAccessToken.strip(),
                    home_id=home_id,
                    name=home_name,
                    endpoint=valid_endpoint,
                )
                PlatformBindingStore(root).save(
                    base_url=platform_base,
                    home_id=home_id,
                    home_token=str(reg_resp["homeToken"]),
                    endpoint=valid_endpoint,
                    name=home_name,
                )
                home_registered = True
                platform_synced = await sync_platform_heartbeat_once(root)
            except (PlatformClientError, ValueError, OSError) as error:
                logger.warning("所有者绑定平台时注册 Home 失败（本地归属已写入）：%s", error)
        elif sync_directory:
            platform_synced = await sync_platform_heartbeat_once(root)
    else:
        member_id = str(session.get("member_id") or "")
        if not member_id:
            return _error(403, "not_member", "当前会话缺少成员身份")
        try:
            MemberAccounts(root).bind_external_identity(member_id, verified.issuer, verified.subject)
        except LookupError as error:
            return _error(404, "not_found", str(error))
        except ValueError as error:
            return _error(409, "identity_conflict", str(error))
        except (Damaged, OSError) as error:
            return _error(503, "store_unavailable", str(error))

        plat_client = directory_client_from_root(root)
        if plat_client is not None:
            try:
                await plat_client.sync_member(home_id, subject=verified.subject, role="member")
                platform_synced = True
            except PlatformClientError as error:
                logger.warning("成员绑定平台后同步目录失败（本地已绑定，下次心跳对账将补齐）：%s", error)

    return _reply(
        {
            "ok": True,
            "homeId": home_id,
            "role": role,
            "issuer": verified.issuer,
            "subject": verified.subject,
            "homeRegistered": home_registered,
            "platformSynced": platform_synced,
        }
    )


# ── 核心协作聚合与会话 ────────────────────────────────────────────────────────


@router.get("/bootstrap")
async def bootstrap(request: Request):
    session = _authenticate(request)
    root = os.getcwd()
    org = _home_org_prefix(root)

    (me_status, me_data), (notif_status, notif_data), (app_status, app_data) = await asyncio.gather(
        _proxy_app(request, session, "GET", "/api/app/me"),
        _proxy_app(request, session, "GET", f"{org}/notifications/count"),
        _proxy_app(request, session, "GET", f"{org}/approvals", params={"status": "pending"}),
    )
    if me_status >= 400:
        return _forward_response(me_status, me_data)

    user = (me_data or {}).get("user") or {}
    orgs = (me_data or {}).get("organizations") or []
    home_obj = orgs[0] if orgs else {"id": _home_id(root), "name": "VortoOne", "role": session["role"]}
    approvals_list = (app_data or {}).get("approvals", []) if app_status == 200 and isinstance(app_data, dict) else []
    unread_count = (notif_data or {}).get("unread", 0) if notif_status == 200 and isinstance(notif_data, dict) else 0
    waiting_count = (notif_data or {}).get("waiting", 0) if notif_status == 200 and isinstance(notif_data, dict) else 0
    device_view = MobileV2Sessions._public_device(session, current_device_id=session["device_id"])

    return _reply(
        {
            "home": {
                "id": str(home_obj.get("id") or _org_id(root)),
                "homeInstanceId": _home_id(root),
                "name": str(home_obj.get("name") or "VortoOne"),
                "logo": home_obj.get("logo"),
                "role": str(home_obj.get("role") or session["role"]),
                "permissions": list(home_obj.get("permissions") or []),
            },
            "me": {
                "id": str(user.get("id") or ""),
                "name": str(user.get("name") or ""),
                "email": str(user.get("email") or ""),
                "image": user.get("image"),
                "role": session["role"],
                "memberId": session.get("member_id"),
            },
            "device": device_view,
            "unread": {
                "notifications": int(unread_count or 0),
                "waiting": int(waiting_count or 0),
                "approvals": len(approvals_list),
            },
        }
    )


@router.get("/conversations")
async def conversations(request: Request):
    """一次聚合返回频道、私聊（真人 + 私人助理 + 专员）、成员名录与 AI 角色状态。"""
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())

    results = await asyncio.gather(
        _proxy_app(request, session, "GET", f"{org}/dms"),
        _proxy_app(request, session, "GET", f"{org}/channels"),
        _proxy_app(request, session, "GET", f"{org}/members"),
        _proxy_app(request, session, "GET", f"{org}/agents"),
        _proxy_app(request, session, "GET", f"{org}/agent-status"),
    )
    (dms_s, dms_d), (ch_s, ch_d), (mem_s, mem_d), (ag_s, ag_d), (st_s, st_d) = results
    if dms_s >= 400 and ch_s >= 400:
        return _forward_response(dms_s, dms_d)

    members_list = (mem_d or {}).get("members", []) if mem_s == 200 and isinstance(mem_d, dict) else []
    member_count = max(1, len(members_list))

    return _reply(
        {
            "dms": (dms_d or {}).get("dms", []) if dms_s == 200 and isinstance(dms_d, dict) else [],
            "channels": (ch_d or {}).get("channels", []) if ch_s == 200 and isinstance(ch_d, dict) else [],
            "members": members_list,
            "agents": (ag_d or {}).get("agents", []) if ag_s == 200 and isinstance(ag_d, dict) else [],
            "agentStatus": (st_d or {}).get("agents", []) if st_s == 200 and isinstance(st_d, dict) else [],
            "teamMode": {
                "memberCount": member_count,
                "isPersonal": member_count <= 1,
            },
        }
    )


class _OpenDmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    userId: str = ""
    agentId: str = ""


@router.post("/dms/open")
async def open_dm(body: _OpenDmBody, request: Request):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    status, data = await _proxy_app(
        request,
        session,
        "POST",
        f"{org}/dms",
        json_body={"userId": body.userId, "agentId": body.agentId},
    )
    return _forward_response(status, data)


class _CreateChannelBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    topic: str = Field(default="", max_length=300)
    visibility: Literal["public", "private"] = "public"
    userIds: list[str] = Field(default_factory=list, max_length=200)
    agentIds: list[str] = Field(default_factory=list, max_length=100)


@router.post("/channels/create")
async def create_channel(body: _CreateChannelBody, request: Request):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    status, data = await _proxy_app(request, session, "POST", f"{org}/channels", json_body=body.model_dump())
    return _forward_response(status, data)


class _ChannelIdBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channelId: str = Field(min_length=1, max_length=128)


@router.post("/channels/join")
async def join_channel(body: _ChannelIdBody, request: Request):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    cid = quote(body.channelId, safe="")
    status, data = await _proxy_app(request, session, "POST", f"{org}/channels/{cid}/join")
    return _forward_response(status, data)


@router.post("/channels/read")
async def mark_channel_read(body: _ChannelIdBody, request: Request):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    cid = quote(body.channelId, safe="")
    status, data = await _proxy_app(request, session, "POST", f"{org}/channels/{cid}/read")
    return _forward_response(status, data)


class _ChannelMuteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channelId: str = Field(min_length=1, max_length=128)
    muted: bool


@router.post("/channels/mute")
async def set_channel_mute(body: _ChannelMuteBody, request: Request):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    cid = quote(body.channelId, safe="")
    method = "PUT" if body.muted else "DELETE"
    status, data = await _proxy_app(request, session, method, f"{org}/channels/{cid}/mute")
    return _forward_response(status, data)


# ── 消息、线程与表情回应 ──────────────────────────────────────────────────────


@router.get("/messages")
async def list_messages(
    request: Request,
    channelId: str = Query(min_length=1, max_length=128),  # noqa: N803
    before: str = Query(default="", max_length=128),
    limit: int = Query(default=60, ge=1, le=100),
    threadId: str = Query(default="", max_length=128),  # noqa: N803
    anchor: str = Query(default="", max_length=128),
):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    cid = quote(channelId, safe="")
    status, data = await _proxy_app(
        request,
        session,
        "GET",
        f"{org}/channels/{cid}/messages",
        params={"before": before, "limit": limit, "threadId": threadId, "anchor": anchor},
    )
    return _forward_response(status, data)


class _MessageAttachmentRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=200)
    mimeType: Optional[str] = Field(default=None, max_length=120)
    size: Optional[int] = Field(default=None, ge=0, le=50_000_000)


class _SendMessageBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channelId: str = Field(min_length=1, max_length=128)
    body: str = Field(default="", max_length=20000)
    clientId: Optional[str] = Field(default=None, max_length=120)
    threadId: Optional[str] = Field(default=None, max_length=128)
    replyTo: Optional[str] = Field(default=None, max_length=128)
    openThread: bool = False
    attachments: list[_MessageAttachmentRef] = Field(default_factory=list, max_length=6)


@router.post("/messages/send")
async def send_message(body: _SendMessageBody, request: Request):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    cid = quote(body.channelId, safe="")
    text = body.body.strip()
    if body.attachments:
        refs = []
        for item in body.attachments:
            safe_label = item.name.replace("[", "(").replace("]", ")").replace("\n", " ").strip() or item.id
            safe_id = quote(item.id.strip(), safe="_-.")
            refs.append(f"[📎 {safe_label}](vorto-artifact://{safe_id})")
        suffix = "\n".join(refs)
        text = f"{text}\n\n{suffix}" if text else suffix
    if not text:
        return _error(400, "empty_message", "消息内容或附件不能同时为空")
    payload: Dict[str, Any] = {"body": text, "openThread": body.openThread}
    if body.clientId:
        payload["clientId"] = body.clientId
    if body.threadId:
        payload["threadId"] = body.threadId
    if body.replyTo:
        payload["replyTo"] = body.replyTo
    status, data = await _proxy_app(request, session, "POST", f"{org}/channels/{cid}/messages", json_body=payload)
    return _forward_response(status, data)


@router.get("/thread")
async def get_thread(request: Request, threadId: str = Query(min_length=1, max_length=128)):  # noqa: N803
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    tid = quote(threadId, safe="")
    status, data = await _proxy_app(request, session, "GET", f"{org}/threads/{tid}")
    return _forward_response(status, data)


class _ReactionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    messageId: str = Field(min_length=1, max_length=128)
    reaction: str = Field(min_length=1, max_length=32)
    enabled: bool = True


@router.post("/messages/reaction")
async def toggle_reaction(body: _ReactionBody, request: Request):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    mid = quote(body.messageId, safe="")
    if body.enabled:
        status, data = await _proxy_app(
            request, session, "POST", f"{org}/messages/{mid}/reactions", json_body={"reaction": body.reaction}
        )
    else:
        status, data = await _proxy_app(
            request, session, "DELETE", f"{org}/messages/{mid}/reactions", params={"reaction": body.reaction}
        )
    return _forward_response(status, data)


# ── 动态收件箱与审批 ──────────────────────────────────────────────────────────


@router.get("/notifications")
async def list_notifications(
    request: Request,
    filter: Literal["all", "unread", "waiting", "mentions", "done"] = "all",
    cursor: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    status, data = await _proxy_app(
        request,
        session,
        "GET",
        f"{org}/notifications",
        params={"filter": filter, "cursor": cursor, "limit": limit},
    )
    return _forward_response(status, data)


class _ReadNotificationBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    noticeId: Optional[str] = Field(default=None, max_length=128)
    read: bool = True
    readAll: bool = False
    filter: Literal["all", "unread", "waiting", "mentions"] = "all"


@router.post("/notifications/read")
async def read_notifications(body: _ReadNotificationBody, request: Request):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    if body.readAll:
        status, data = await _proxy_app(
            request, session, "POST", f"{org}/notifications/read-all", json_body={"filter": body.filter}
        )
        return _forward_response(status, data)
    if not body.noticeId:
        return _error(400, "missing_notice_id", "请提供通知编号或指定全部已读")
    nid = quote(body.noticeId, safe="")
    status, data = await _proxy_app(
        request, session, "POST", f"{org}/notifications/{nid}/read", json_body={"read": body.read}
    )
    return _forward_response(status, data)


@router.get("/approvals")
async def list_approvals(request: Request, status: str = "pending"):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    code, data = await _proxy_app(request, session, "GET", f"{org}/approvals", params={"status": status})
    return _forward_response(code, data)


# ── 管理员只读（ADR-039 第 4 步）：用量与团队审计。主服务按权限项判断，手机上只读；改上限等写操作不经手机 ──


@router.get("/usage")
async def usage(request: Request, view: Literal["report", "weekly", "plans", "people", "limits"] = "report",
                since: str = Query("", max_length=40), week: str = Query("", max_length=10),
                month: str = Query("", max_length=10)):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    params = {"report": {"since": since}, "weekly": {"week": week}, "people": {"month": month}}.get(view, {})
    code, data = await _proxy_app(request, session, "GET", f"{org}/usage/{view}", params=params)
    return _forward_response(code, data)


@router.get("/usage/person")
async def usage_person(request: Request, userId: str = Query(pattern=r"^[A-Za-z0-9_.:-]{1,128}$"),  # noqa: N803
                       month: str = Query("", max_length=10)):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    code, data = await _proxy_app(request, session, "GET", f"{org}/usage/people/{quote(userId, safe='')}",
                                  params={"month": month})
    return _forward_response(code, data)


@router.get("/audit")
async def team_audit(request: Request, actorType: str = Query("", max_length=40),  # noqa: N803 —— 与主服务同名
                     actorId: str = Query("", max_length=128), via: str = Query("", max_length=40),  # noqa: N803
                     outcome: str = Query("", max_length=40), kind: str = Query("", max_length=40),
                     before: str = Query("", max_length=64), limit: Optional[int] = Query(None, ge=1, le=200)):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    code, data = await _proxy_app(request, session, "GET", f"{org}/audit", params={
        "actorType": actorType, "actorId": actorId, "via": via, "outcome": outcome, "kind": kind,
        "before": before, "limit": limit})
    return _forward_response(code, data)


class _DecideApprovalBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approvalId: str = Field(min_length=1, max_length=256)
    decision: Literal["approve", "refuse"]
    reason: Optional[str] = Field(default=None, max_length=500)


@router.post("/approvals/decide")
async def decide_approval(request: Request):
    """决断审批动作：所有者强制校验 Secure Enclave `approval` 钥匙硬件签名，并拒绝需本机批准的高危动作。"""
    session = _authenticate(request)
    root = os.getcwd()
    raw_body = await request.body()
    if len(raw_body) > 16 * 1024:
        return _error(413, "payload_too_large", "请求体过大")
    try:
        parsed = _DecideApprovalBody.model_validate_json(raw_body)
    except Exception:
        return _error(422, "invalid_payload", "审批请求参数无效")

    if session.get("role") == "owner":
        try:
            MobileV2Sessions(root).verify_signed_request(
                str(session["device_id"]),
                key_kind="approval",
                method=request.method,
                path=request.url.path,
                body=raw_body,
                timestamp=request.headers.get("x-vc-timestamp"),
                nonce=request.headers.get("x-vc-nonce"),
                signature=request.headers.get("x-vc-signature"),
            )
        except signing.SignatureRejected as error:
            return _error(401, "approval_signature_required", str(error))

    org = _home_org_prefix(root)
    aid = quote(parsed.approvalId, safe="")

    # 决断前先核验是否为仅限本机电脑批准的高危项，绝不在手机端放行
    check_status, check_data = await _proxy_app(request, session, "GET", f"{org}/approvals/{aid}")
    if check_status == 200 and isinstance(check_data, dict):
        if check_data.get("requiresLocalOwner") or check_data.get("canDecide") is False:
            return _error(403, "local_owner_required", "该高风险操作需要在电脑端 VortoOne 批准")

    action_path = "approve" if parsed.decision == "approve" else "refuse"
    payload: Dict[str, Any] = {"always": False}
    if parsed.reason:
        payload["reason"] = parsed.reason
    code, data = await _proxy_app(request, session, "POST", f"{org}/approvals/{aid}/{action_path}", json_body=payload)
    return _forward_response(code, data)


# ── 结构化研讨（ADR-038 第 6 步）：手机上看研讨卡、拍板卡并拍板 ─────────────────────
# 只读一次研讨和拍板 / 退回 / 停止；发起在 Desktop。拍板人（所有者、发起的成员）由主服务核对，
# 不要求批准钥匙签名：拍板只决定请产品 agent 写哪个选项的规格书，规格书仍要所有者批准。

_DISCUSSION_ID = r"^dsc_[a-f0-9]{32}$"
_CHANNEL_ID = r"^[A-Za-z0-9_.:-]{1,128}$"


def _discussion_path(org: str, channel_id: str, discussion_id: str, action: str = "") -> str:
    path = f"{org}/channels/{quote(channel_id, safe='')}/discussions/{quote(discussion_id, safe='')}"
    return f"{path}/{action}" if action else path


@router.get("/discussion")
async def get_discussion(
    request: Request,
    channelId: str = Query(pattern=_CHANNEL_ID),  # noqa: N803
    id: str = Query(pattern=_DISCUSSION_ID),  # noqa: A002
):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    status, data = await _proxy_app(request, session, "GET", _discussion_path(org, channelId, id))
    return _forward_response(status, data)


class _DiscussionRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channelId: str = Field(pattern=_CHANNEL_ID)
    id: str = Field(pattern=_DISCUSSION_ID)


class _DiscussionDecideBody(_DiscussionRef):
    option: int = Field(ge=1, le=5)
    note: str = Field(default="", max_length=1000)


class _DiscussionSendBackBody(_DiscussionRef):
    note: str = Field(min_length=1, max_length=1000)


@router.post("/discussions/decide")
async def decide_discussion(body: _DiscussionDecideBody, request: Request):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    status, data = await _proxy_app(
        request, session, "POST", _discussion_path(org, body.channelId, body.id, "decide"),
        json_body={"option": body.option, "note": body.note}, timeout=60.0,
    )
    return _forward_response(status, data)


@router.post("/discussions/send-back")
async def send_back_discussion(body: _DiscussionSendBackBody, request: Request):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    status, data = await _proxy_app(
        request, session, "POST", _discussion_path(org, body.channelId, body.id, "send-back"),
        json_body={"note": body.note}, timeout=60.0,
    )
    return _forward_response(status, data)


@router.post("/discussions/stop")
async def stop_discussion(body: _DiscussionRef, request: Request):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    status, data = await _proxy_app(request, session, "POST", _discussion_path(org, body.channelId, body.id, "stop"))
    return _forward_response(status, data)


# ── 话题目标（ADR-038 第 7 步）：手机上看进度、开始 / 暂停 / 继续 / 停止、拍板、验收 ─────────
# 设目标在 Desktop。拍板人（所有者、设目标的人、被点名的「决定」成员）由主服务核对；这些动作只让
# agent 在话题里接着推进或收尾，和在 Desktop 上点一样，不要求批准钥匙签名。

_GOAL_ID = r"^[A-Za-z0-9_-]{1,80}$"
_THREAD_ID = r"^[A-Za-z0-9_.:-]{1,128}$"


def _goal_path(org: str, mission_id: str, action: str = "") -> str:
    path = f"{org}/missions/{quote(mission_id, safe='')}"
    return f"{path}/{action}" if action else path


async def _goal_view(request: Request, session: Dict[str, Any], org: str, mission_id: str) -> JSONResponse:
    """话题目标连同拍板卡、交付卡一起取：手机一次拿全，卡片和话题头共用。"""
    (m_s, m_d), (c_s, c_d), (d_s, d_d) = await asyncio.gather(
        _proxy_app(request, session, "GET", _goal_path(org, mission_id)),
        _proxy_app(request, session, "GET", _goal_path(org, mission_id, "decisions")),
        _proxy_app(request, session, "GET", _goal_path(org, mission_id, "deliveries")),
    )
    if m_s >= 400 or not isinstance(m_d, dict):
        return _forward_response(m_s, m_d)
    decisions = (c_d or {}).get("decisions", []) if c_s == 200 and isinstance(c_d, dict) else []
    deliveries = (d_d or {}).get("deliveries", []) if d_s == 200 and isinstance(d_d, dict) else []
    return _reply({"mission": m_d, "decisions": decisions, "deliveries": deliveries})


@router.get("/goal")
async def get_goal(
    request: Request,
    id: Optional[str] = Query(default=None, pattern=_GOAL_ID),  # noqa: A002
    threadId: Optional[str] = Query(default=None, pattern=_THREAD_ID),  # noqa: N803
):
    """按目标编号或话题取；话题还没设目标时返回 `{"mission": null}`。"""
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    if (id is None) == (threadId is None):
        return _error(400, "goal.ref_required", "给目标编号或话题编号其中一个")
    mission_id = id
    if threadId is not None:
        status, data = await _proxy_app(request, session, "GET", f"{org}/threads/{quote(threadId, safe='')}/mission")
        if status == 404:
            return _reply({"mission": None, "decisions": [], "deliveries": []})
        if status >= 400 or not isinstance(data, dict) or not isinstance(data.get("id"), str):
            return _forward_response(status, data)
        mission_id = data["id"]
    return await _goal_view(request, session, org, str(mission_id))


class _GoalRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=_GOAL_ID)


class _GoalControlBody(_GoalRef):
    action: Literal["start", "pause", "resume", "stop", "approve-provisional"]


class _GoalDecideBody(_GoalRef):
    decisionId: str = Field(pattern=_GOAL_ID)
    option: str = Field(min_length=1, max_length=120)


class _GoalDeliveryBody(_GoalRef):
    deliveryId: str = Field(pattern=_GOAL_ID)
    action: Literal["accept", "changes"]
    note: str = Field(default="", max_length=2000)


async def _goal_act(request: Request, session: Dict[str, Any], org: str, mission_id: str, path: str,
                    body: Optional[Dict[str, Any]] = None) -> JSONResponse:
    status, data = await _proxy_app(request, session, "POST", path, json_body=body, timeout=60.0)
    if status >= 300:
        return _forward_response(status, data)
    return await _goal_view(request, session, org, mission_id)


@router.post("/goals/control")
async def control_goal(body: _GoalControlBody, request: Request):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    action = "decisions/approve-provisional" if body.action == "approve-provisional" else body.action
    return await _goal_act(request, session, org, body.id, _goal_path(org, body.id, action))


@router.post("/goals/decide")
async def decide_goal(body: _GoalDecideBody, request: Request):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    path = _goal_path(org, body.id, f"decisions/{quote(body.decisionId, safe='')}/choose")
    return await _goal_act(request, session, org, body.id, path, {"option": body.option})


@router.post("/goals/deliveries")
async def conclude_goal_delivery(body: _GoalDeliveryBody, request: Request):
    """验收通过（话题目标完成）或提出修改（agent 带着意见接着做）。"""
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    note = body.note.strip()
    if body.action == "changes" and not note:
        return _error(400, "goal.delivery_note_required", "请写下要改什么")
    path = _goal_path(org, body.id, f"deliveries/{quote(body.deliveryId, safe='')}/{body.action}")
    payload: Dict[str, Any] = {"note": note} if body.action == "changes" else ({"note": note} if note else {})
    return await _goal_act(request, session, org, body.id, path, payload)


# ── 设备钥匙、推送、偏好与邀请 ────────────────────────────────────────────────


class _BindKeysBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    deviceKey: Optional[str] = Field(default=None, max_length=160)
    approvalKey: Optional[str] = Field(default=None, max_length=160)


@router.post("/keys")
async def bind_keys(body: _BindKeysBody, request: Request):
    session = _authenticate(request)
    try:
        updated = MobileV2Sessions(os.getcwd()).bind_keys(
            str(session["device_id"]),
            device_key=body.deviceKey,
            approval_key=body.approvalKey,
        )
    except signing.SignatureRejected as error:
        return _error(400, "invalid_key", str(error))
    except MobileV2AuthError as error:
        return _error(401, "unauthorized", str(error))
    return _reply({"device": updated})


class _RegisterPushBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=32, max_length=512)
    publicKey: Optional[str] = Field(default=None, max_length=160)


@router.post("/push")
async def register_push(body: _RegisterPushBody, request: Request):
    session = _authenticate(request)
    try:
        updated = MobileV2Sessions(os.getcwd()).register_push(
            str(session["device_id"]),
            token=body.token,
            public_key=body.publicKey,
        )
    except (ValueError, signing.SignatureRejected) as error:
        return _error(400, "invalid_push", str(error))
    except MobileV2AuthError as error:
        return _error(401, "unauthorized", str(error))
    return _reply({"device": updated})


@router.get("/devices")
async def list_devices(request: Request):
    session = _authenticate(request)
    role: Literal["owner", "member"] = "owner" if session["role"] == "owner" else "member"
    devices = MobileV2Sessions(os.getcwd()).list_devices(
        role=role,
        member_id=session.get("member_id"),
        current_device_id=session["device_id"],
    )
    return _reply({"devices": devices})


class _RevokeDeviceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    deviceId: str = Field(min_length=4, max_length=64)


@router.post("/devices/revoke")
async def revoke_device(body: _RevokeDeviceBody, request: Request):
    session = _authenticate(request)
    role: Literal["owner", "member"] = "owner" if session["role"] == "owner" else "member"
    ok = MobileV2Sessions(os.getcwd()).revoke(
        body.deviceId,
        role=role,
        member_id=session.get("member_id"),
    )
    if not ok:
        return _error(404, "not_found", "未找到该设备或已撤销")
    return _reply({"ok": True})


@router.get("/notification-prefs")
async def get_notification_prefs(request: Request):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    code, data = await _proxy_app(request, session, "GET", f"{org}/notification-prefs")
    return _forward_response(code, data)


@router.post("/notification-prefs")
async def update_notification_prefs(request: Request):
    session = _authenticate(request)
    try:
        body = await request.json()
    except ValueError:
        return _error(400, "invalid_json", "需要 JSON 对象")
    if not isinstance(body, dict):
        return _error(422, "invalid_json", "需要 JSON 对象")
    org = _home_org_prefix(os.getcwd())
    code, data = await _proxy_app(request, session, "PUT", f"{org}/notification-prefs", json_body=body)
    return _forward_response(code, data)


class _CreateInvitationBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: Optional[str] = Field(default=None, max_length=254)
    roleIds: list[str] = Field(default_factory=list, max_length=32)


@router.post("/invitations/create")
async def create_invitation(body: _CreateInvitationBody, request: Request):
    session = _authenticate(request)
    root = os.getcwd()
    org = _home_org_prefix(root)
    payload = {k: v for k, v in body.model_dump().items() if v is not None}
    code, data = await _proxy_app(request, session, "POST", f"{org}/invitations", json_body=payload)
    if code < 400 and isinstance(data, dict):
        from src.gateway.platform_client import enrich_invitation_with_platform

        data = await enrich_invitation_with_platform(root, data, email=str(body.email or ""))
    return _forward_response(code, data)


class _MobileMainHarnessBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    harnessId: str = Field(default="", max_length=64)


@router.get("/harnesses")
async def list_mobile_harnesses(request: Request):
    """Owner 手机端读取外部 Harness 列表与主助理当前运行引擎。"""
    session = _authenticate(request)
    if session.get("role") != "owner":
        return _error(403, "forbidden", "只有空间所有者可以查看或切换外部 Harness")
    org = _home_org_prefix(os.getcwd())
    code, data = await _proxy_app(request, session, "GET", f"{org}/harnesses")
    return _forward_response(code, data)


@router.get("/harnesses/quotas")
async def get_mobile_harness_quotas(request: Request, refresh: int = 0):
    """Owner 手机端查看名下已关联各平台 Harness 的订阅额度与刷新倒计时（仅 Owner 可见）。"""
    session = _authenticate(request)
    if session.get("role") != "owner":
        return _error(403, "forbidden", "只有空间所有者可以查看个人关联平台的订阅额度")
    org = _home_org_prefix(os.getcwd())
    params = {"refresh": "1"} if refresh else None
    code, data = await _proxy_app(request, session, "GET", f"{org}/harnesses/quotas", params=params)
    return _forward_response(code, data)


@router.put("/main-harness")
async def switch_mobile_main_harness(body: _MobileMainHarnessBody, request: Request):
    """Owner 手机端远程切换主助理运行引擎（VortoOne 原生或任意已就绪外部 Harness）。"""
    session = _authenticate(request)
    if session.get("role") != "owner":
        return _error(403, "forbidden", "只有空间所有者可以切换主助理引擎")
    org = _home_org_prefix(os.getcwd())
    code, data = await _proxy_app(
        request,
        session,
        "PUT",
        f"{org}/main-harness",
        json_body={"harnessId": body.harnessId},
    )
    return _forward_response(code, data)


@router.post("/main-harness/reset")
async def reset_mobile_main_harness_session(body: _MobileMainHarnessBody, request: Request):
    """Owner 手机端重置主助理持久原生会话（不传 harnessId 则重置全部）。"""
    session = _authenticate(request)
    if session.get("role") != "owner":
        return _error(403, "forbidden", "只有空间所有者可以重置主助理会话")
    org = _home_org_prefix(os.getcwd())
    code, data = await _proxy_app(
        request,
        session,
        "POST",
        f"{org}/main-harness/reset",
        json_body={"harnessId": body.harnessId},
    )
    return _forward_response(code, data)


class _MobileCrossReviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    branch: str = Field(min_length=1, max_length=200)
    reviewerHarnessId: str = Field(min_length=1, max_length=64)
    base: str = Field(default="", max_length=200)
    focus: str = Field(default="", max_length=400)


class _MobileMergeBranchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    branch: str = Field(min_length=1, max_length=200)


@router.get("/projects/{project_name}/branches")
async def mobile_project_branches(project_name: str, request: Request):
    """Owner 手机端读取已登记 Git 项目的交付分支列表。"""
    session = _authenticate(request)
    if session.get("role") != "owner":
        return _error(403, "forbidden", "只有空间所有者可以查看项目交付分支")
    org = _home_org_prefix(os.getcwd())
    code, data = await _proxy_app(request, session, "GET", f"{org}/projects/{quote(project_name, safe='')}/branches")
    return _forward_response(code, data)


@router.get("/projects/{project_name}/diff")
async def mobile_project_diff(project_name: str, request: Request, branch: str = "", base: str = ""):
    """Owner 手机端查看交付分支 Diff 预览。"""
    session = _authenticate(request)
    if session.get("role") != "owner":
        return _error(403, "forbidden", "只有空间所有者可以查看分支差异")
    org = _home_org_prefix(os.getcwd())
    params: Dict[str, str] = {"branch": branch}
    if base:
        params["base"] = base
    code, data = await _proxy_app(
        request,
        session,
        "GET",
        f"{org}/projects/{quote(project_name, safe='')}/diff",
        params=params,
    )
    return _forward_response(code, data)


@router.post("/projects/{project_name}/cross-review")
async def mobile_project_cross_review(project_name: str, body: _MobileCrossReviewBody, request: Request):
    """Owner 手机端一键发起跨 Harness 交叉 Code Review。"""
    session = _authenticate(request)
    if session.get("role") != "owner":
        return _error(403, "forbidden", "只有空间所有者可以发起交叉 Code Review")
    org = _home_org_prefix(os.getcwd())
    code, data = await _proxy_app(
        request,
        session,
        "POST",
        f"{org}/projects/{quote(project_name, safe='')}/cross-review",
        json_body=body.model_dump(),
        timeout=180.0,
    )
    return _forward_response(code, data)


@router.post("/projects/{project_name}/merge")
async def mobile_project_merge(project_name: str, body: _MobileMergeBranchBody, request: Request):
    """Owner 手机端交付已审查的分支：有远端就推送并开 PR，没有远端才本地合入（不合进默认分支）。"""
    session = _authenticate(request)
    if session.get("role") != "owner":
        return _error(403, "forbidden", "只有空间所有者可以合入交付分支")
    org = _home_org_prefix(os.getcwd())
    code, data = await _proxy_app(
        request,
        session,
        "POST",
        f"{org}/projects/{quote(project_name, safe='')}/merge",
        json_body={"branch": body.branch},
    )
    return _forward_response(code, data)


# ── 工作台、交付物阅读与附件上传 ──────────────────────────────────────────────

_MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024
_SAFE_FILENAME_RE = re.compile(r"[^\w.\- ()\u4e00-\u9fff]+")


def _sanitize_upload_filename(raw: str) -> str:
    base = os.path.basename(raw.strip().replace("\\", "/"))
    cleaned = _SAFE_FILENAME_RE.sub("_", base).strip(" .")
    if not cleaned or cleaned in {".", ".."}:
        return "attachment.bin"
    return cleaned[:160]


@router.get("/workbench")
async def workbench(request: Request):
    """对齐桌面端工作台：一次聚合进行中任务、Mission、待采纳提议、例行工作、最近交付物与团队知识。"""
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())

    results = await asyncio.gather(
        _proxy_app(request, session, "GET", f"{org}/active-runs"),
        _proxy_app(request, session, "GET", f"{org}/missions", params={"status": "open", "limit": 20}),
        _proxy_app(request, session, "GET", f"{org}/proposals"),
        _proxy_app(request, session, "GET", f"{org}/routines"),
        _proxy_app(request, session, "GET", f"{org}/artifacts"),
        _proxy_app(request, session, "GET", f"{org}/wiki/pages"),
        _proxy_app(request, session, "GET", f"{org}/members"),
        _proxy_app(request, session, "GET", f"{org}/team"),
    )
    (
        (runs_s, runs_d),
        (mis_s, mis_d),
        (prop_s, prop_d),
        (rout_s, rout_d),
        (art_s, art_d),
        (wiki_s, wiki_d),
        (mem_s, mem_d),
        (team_s, team_d),
    ) = results

    runs_list = (runs_d or {}).get("runs", []) if runs_s == 200 and isinstance(runs_d, dict) else []
    missions_list = (mis_d or {}).get("missions", []) if mis_s == 200 and isinstance(mis_d, dict) else []
    mission_counts = (mis_d or {}).get("counts", {}) if mis_s == 200 and isinstance(mis_d, dict) else {}
    proposals_raw = (prop_d or {}).get("proposals", []) if prop_s == 200 and isinstance(prop_d, dict) else []
    proposals_list = [
        item for item in proposals_raw
        if isinstance(item, dict) and str(item.get("status") or "pending") in {"pending", "open", "asked"}
    ]
    routines_list = (rout_d or {}).get("routines", []) if rout_s == 200 and isinstance(rout_d, dict) else []
    artifacts_list = (art_d or {}).get("artifacts", []) if art_s == 200 and isinstance(art_d, dict) else []
    wiki_raw = wiki_d if wiki_s == 200 else []
    if isinstance(wiki_raw, dict):
        wiki_pages = wiki_raw.get("pages", [])
    elif isinstance(wiki_raw, list):
        wiki_pages = wiki_raw
    else:
        wiki_pages = []
    members_list = (mem_d or {}).get("members", []) if mem_s == 200 and isinstance(mem_d, dict) else []
    member_count = max(1, len(members_list))
    team_dir = team_d if team_s == 200 and isinstance(team_d, dict) else None

    return _reply(
        {
            "teamMode": {
                "memberCount": member_count,
                "isPersonal": member_count <= 1,
            },
            "workingRuns": runs_list[:20],
            "missions": missions_list[:20],
            "missionCounts": {
                "active": int(mission_counts.get("active") or 0),
                "waitingYou": int(mission_counts.get("waitingYou") or 0),
                "closed": int(mission_counts.get("closed") or 0),
            },
            "proposals": proposals_list[:20],
            "routines": routines_list[:20],
            "artifacts": artifacts_list[:20],
            "wikiPages": wiki_pages[:20],
            "teamDirectory": team_dir,
        }
    )


@router.get("/document")
async def get_document(
    request: Request,
    kind: Literal["artifact", "wiki", "mission"] = Query(...),
    id: str = Query(min_length=1, max_length=200),
):
    """移动原生阅读器统一读取接口：支持 AI 交付物/上传文件、团队 Wiki 与话题目标详情。"""
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    clean_id = id.strip()
    if not clean_id or ".." in clean_id or "/" in clean_id or "\\" in clean_id:
        return _error(400, "invalid_id", "文档编号无效")
    encoded_id = quote(clean_id, safe="")

    if kind == "wiki":
        status, data = await _proxy_app(request, session, "GET", f"{org}/wiki/pages/{encoded_id}")
        if status >= 400 or not isinstance(data, dict):
            return _forward_response(status, data)
        raw_page = data.get("page")
        page: Dict[str, Any] = raw_page if isinstance(raw_page, dict) else data
        return _reply(
            {
                "id": str(page.get("slug") or clean_id),
                "kind": "wiki",
                "title": str(page.get("title") or clean_id),
                "subtitle": str(page.get("folder") or "团队知识库"),
                "mimeType": "text/markdown",
                "markdown": str(page.get("body") or page.get("content") or ""),
                "updatedAt": page.get("updatedAt") or page.get("updated"),
                "authorName": page.get("updatedByName") or page.get("authorName"),
                "imagePreviewable": False,
                "downloadable": False,
            }
        )

    if kind == "mission":
        (m_s, m_d), (d_s, d_d) = await asyncio.gather(
            _proxy_app(request, session, "GET", f"{org}/missions/{encoded_id}"),
            _proxy_app(request, session, "GET", f"{org}/missions/{encoded_id}/deliveries"),
        )
        if m_s >= 400 or not isinstance(m_d, dict):
            return _forward_response(m_s, m_d)
        deliveries = (d_d or {}).get("deliveries", []) if d_s == 200 and isinstance(d_d, dict) else []
        raw_plan = m_d.get("plan")
        plan: Dict[str, Any] = raw_plan if isinstance(raw_plan, dict) else {}
        lines = [f"## 目标\n\n{m_d.get('goal') or ''}"]
        items = plan.get("items") or []
        if items:
            lines.append("\n## 执行计划\n")
            for step in items:
                mark = "x" if step.get("status") == "done" else " "
                lines.append(f"- [{mark}] {step.get('title') or ''}")
        if deliveries:
            lines.append("\n## 交付记录\n")
            for item in deliveries:
                title = item.get("title") or item.get("summary") or item.get("id") or "交付项"
                body_text = item.get("body") or item.get("note") or ""
                lines.append(f"### {title}\n\n{body_text}".strip())
        return _reply(
            {
                "id": str(m_d.get("id") or clean_id),
                "kind": "mission",
                "title": str(m_d.get("title") or "话题目标"),
                "subtitle": str(m_d.get("status") or "active"),
                "mimeType": "text/markdown",
                "markdown": "\n".join(lines).strip(),
                "updatedAt": m_d.get("startedAt") or m_d.get("createdAt"),
                "mission": m_d,
                "deliveries": deliveries,
                "imagePreviewable": False,
                "downloadable": False,
            }
        )

    # kind == "artifact"（支持 chatt_* 团队频道共享附件与 art_* 所有者私有制品）
    from src.workflow.members.channel_attachments import ChannelAttachments, is_channel_attachment_id

    if is_channel_attachment_id(clean_id):
        root = os.getcwd()
        loaded = await asyncio.to_thread(ChannelAttachments(root).read_bytes, clean_id)
        if loaded is None:
            return _error(404, "not_found", "未找到该频道附件")
        meta, raw_data = loaded
        cid = quote(str(meta["channel_id"]), safe="")
        chk_status, _ = await _proxy_app(request, session, "GET", f"{org}/channels/{cid}/messages", params={"limit": 1})
        if chk_status >= 400:
            return _error(403, "channel_forbidden", "你无权查看该频道附件")
        mime_type = str(meta.get("mime_type") or "application/octet-stream").lower()
        is_image = mime_type in {"image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif"}
        text_preview: Optional[str] = None
        if mime_type.startswith("text/") or mime_type in {"application/json", "application/markdown"}:
            if len(raw_data) <= 256 * 1024:
                try:
                    text_preview = raw_data.decode("utf-8")
                except UnicodeDecodeError:
                    text_preview = None
        return _reply(
            {
                "id": clean_id,
                "kind": "artifact",
                "artifactKind": "file",
                "title": str(meta.get("title") or meta.get("filename") or clean_id),
                "subtitle": str(meta.get("filename") or "频道共享附件"),
                "mimeType": mime_type,
                "size": meta.get("size"),
                "markdown": text_preview,
                "html": None,
                "tableColumns": None,
                "tableRows": None,
                "updatedAt": meta.get("created_at"),
                "imagePreviewable": is_image,
                "downloadable": True,
            }
        )

    status, data = await _proxy_app(request, session, "GET", f"{org}/artifacts/{encoded_id}")
    if status >= 400 or not isinstance(data, dict):
        return _forward_response(status, data)
    raw_content = data.get("content")
    content: Dict[str, Any] = raw_content if isinstance(raw_content, dict) else {}
    content_kind = str(content.get("kind") or data.get("kind") or "document")
    mime_type = str(content.get("contentType") or ("text/html" if content_kind == "html" else "text/markdown"))
    markdown: Optional[str] = None
    html: Optional[str] = None
    table_columns: Optional[list[str]] = None
    table_rows: Optional[list[list[str]]] = None

    if content_kind == "document":
        markdown = str(content.get("markdown") or "")
    elif content_kind == "table":
        table_columns = [str(c) for c in (content.get("columns") or [])]
        table_rows = [[str(cell) for cell in row] for row in (content.get("rows") or []) if isinstance(row, list)]
        header = "| " + " | ".join(table_columns) + " |" if table_columns else ""
        sep = "| " + " | ".join("---" for _ in table_columns) + " |" if table_columns else ""
        body_rows = ["| " + " | ".join(row) + " |" for row in table_rows[:100]]
        markdown = "\n".join(part for part in [header, sep, *body_rows] if part)
    elif content_kind == "file":
        if isinstance(content.get("text"), str):
            markdown = content["text"]
    elif content_kind == "html":
        html = str(content.get("html") or "")

    is_image = mime_type.lower() in {"image/png", "image/jpeg", "image/jpg"}
    return _reply(
        {
            "id": str(data.get("id") or clean_id),
            "kind": "artifact",
            "artifactKind": content_kind,
            "title": str(data.get("title") or content.get("name") or clean_id),
            "subtitle": str(content.get("name") or data.get("kind") or "交付物"),
            "mimeType": mime_type,
            "size": content.get("size"),
            "markdown": markdown,
            "html": html,
            "tableColumns": table_columns,
            "tableRows": table_rows,
            "updatedAt": data.get("updatedAt") or data.get("createdAt"),
            "imagePreviewable": is_image,
            "downloadable": content_kind in {"file", "document", "table", "html"},
        }
    )


@router.get("/document/file")
async def get_document_file(request: Request, id: str = Query(min_length=1, max_length=200)):
    """安全代理已上传制品或频道共享附件的原始字节（供 iOS 图片预览与文件分享）。"""
    session = _authenticate(request)
    root = os.getcwd()
    org = _home_org_prefix(root)
    clean_id = id.strip()
    if not clean_id or ".." in clean_id or "/" in clean_id or "\\" in clean_id:
        return _error(400, "invalid_id", "文件编号无效")

    from src.workflow.members.channel_attachments import ChannelAttachments, is_channel_attachment_id

    if is_channel_attachment_id(clean_id):
        loaded = await asyncio.to_thread(ChannelAttachments(root).read_bytes, clean_id)
        if loaded is None:
            return _error(404, "not_found", "未找到该频道附件")
        meta, raw_data = loaded
        cid = quote(str(meta["channel_id"]), safe="")
        chk_status, _ = await _proxy_app(request, session, "GET", f"{org}/channels/{cid}/messages", params={"limit": 1})
        if chk_status >= 400:
            return _error(403, "channel_forbidden", "你无权读取该频道附件")
        safe_disp = _sanitize_upload_filename(str(meta.get("filename") or "attachment.bin"))
        headers = {
            **_PRIVATE,
            "Content-Security-Policy": "sandbox; default-src 'none'",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f'inline; filename="{safe_disp}"',
        }
        return Response(
            content=raw_data,
            status_code=200,
            media_type=str(meta.get("mime_type") or "application/octet-stream"),
            headers=headers,
        )

    encoded_id = quote(clean_id, safe="")
    resp = await _proxy_app_raw(request, session, "GET", f"{org}/artifacts/{encoded_id}/file")
    if resp.status_code >= 400:
        try:
            payload = resp.json()
        except ValueError:
            payload = {"detail": resp.text[:300] or "无法读取文件"}
        return _reply(payload, status=resp.status_code)
    headers = {
        **_PRIVATE,
        "Content-Security-Policy": "sandbox; default-src 'none'",
        "X-Content-Type-Options": "nosniff",
    }
    if "content-disposition" in resp.headers:
        headers["Content-Disposition"] = resp.headers["content-disposition"]
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        media_type=resp.headers.get("content-type", "application/octet-stream"),
        headers=headers,
    )


class _UploadAttachmentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: str = Field(min_length=1, max_length=200)
    mimeType: str = Field(default="application/octet-stream", min_length=1, max_length=120)
    dataBase64: str = Field(min_length=1, max_length=12_000_000)
    title: Optional[str] = Field(default=None, max_length=200)
    channelId: Optional[str] = Field(default=None, max_length=128)


@router.post("/attachments/upload")
async def upload_attachment(body: _UploadAttachmentBody, request: Request):
    """上传照片或文件：携带 channelId 时交给主服务的频道附件接口（能在那里发言、持有「上传文件」才行，和电脑同一道门）；
    否则写进上传者自己的云盘（主服务按人分流，手机桥上成员的云盘不开）。"""
    session = _authenticate(request)
    root = os.getcwd()
    org = _home_org_prefix(root)
    try:
        raw_bytes = base64.b64decode(body.dataBase64, validate=True)
    except (binascii.Error, ValueError):
        return _error(400, "invalid_base64", "附件编码无效")
    if not raw_bytes:
        return _error(400, "empty_file", "附件内容不能为空")
    if len(raw_bytes) > _MAX_ATTACHMENT_BYTES:
        return _error(413, "file_too_large", "单个附件不能超过 8 MB")

    safe_name = _sanitize_upload_filename(body.filename)
    safe_mime = body.mimeType.strip().lower() or "application/octet-stream"
    title = (body.title or safe_name).strip()[:180] or safe_name

    clean_channel = str(body.channelId or "").strip()
    if clean_channel:
        if ".." in clean_channel or "/" in clean_channel or "\\" in clean_channel:
            return _error(400, "invalid_channel", "频道编号无效")
        cid = quote(clean_channel, safe="")
        from src.workflow.members.channels import is_team_channel
        from src.workflow.members.direct_messages import is_person_dm
        if is_team_channel(clean_channel) or is_person_dm(clean_channel):
            # 团队频道和成员私信：和电脑同一道门（能在那里发言、持有「上传文件」）
            status, data = await _proxy_app(
                request, session, "POST", f"{org}/channels/{cid}/attachments",
                json_body={"filename": safe_name, "mimeType": safe_mime, "title": title,
                           "dataBase64": body.dataBase64},
                timeout=60.0)
            return _forward_response(status, data)
        # 和 agent 的私聊照旧：读得到这个对话就能传（只有本人和这个 agent 在里面）
        chk_status, _ = await _proxy_app(request, session, "GET", f"{org}/channels/{cid}/messages", params={"limit": 1})
        if chk_status >= 400:
            return _error(403, "channel_forbidden", "你无权向该频道上传附件")
        from src.workflow.members.channel_attachments import ChannelAttachmentQuotaError, ChannelAttachments

        uploader = "owner" if session.get("role") == "owner" else str(session.get("member_id") or "member")
        try:
            saved = await asyncio.to_thread(
                ChannelAttachments(root).save,
                channel_id=clean_channel,
                uploader_id=uploader,
                filename=safe_name,
                title=title,
                mime_type=safe_mime,
                data=raw_bytes,
            )
        except ChannelAttachmentQuotaError as error:
            return _error(413, "quota_exceeded", str(error))
        except ValueError as error:
            return _error(400, "invalid_attachment", str(error))
        except OSError:
            return _error(503, "storage_unavailable", "暂时无法保存频道附件")
        return _reply(
            {
                "id": saved["id"],
                "title": saved["title"],
                "filename": saved["filename"],
                "mimeType": saved["mime_type"],
                "size": saved["size"],
                "kind": "file",
            },
            status=201,
        )

    resp = await _proxy_app_raw(
        request,
        session,
        "POST",
        f"{org}/artifacts/files",
        files={"file": (safe_name, raw_bytes, safe_mime)},
        data={"title": title},
    )
    if resp.status_code >= 400:
        try:
            err_payload = resp.json()
        except ValueError:
            err_payload = {"detail": resp.text[:300] or "上传失败"}
        return _reply(err_payload, status=resp.status_code)

    created = resp.json() if resp.content else {}
    artifact_id = str(created.get("id") or "")
    return _reply(
        {
            "id": artifact_id,
            "title": str(created.get("title") or title),
            "filename": safe_name,
            "mimeType": safe_mime,
            "size": len(raw_bytes),
            "kind": str(created.get("kind") or "file"),
        },
        status=201,
    )


# ── 实时 WebSocket 代理（/api/mobile/v2/ws）────────────────────────────────────


@router.websocket("/ws")
async def mobile_v2_websocket(websocket: WebSocket):
    """移动 v2 实时流：通过 Authorization: Bearer v2m_... 鉴权，复用 /api/ws 帧协议。"""
    root = os.getcwd()
    token = _extract_bearer(websocket.headers)
    if not token:
        await websocket.close(code=1008)
        return
    try:
        session = MobileV2Sessions(root).authenticate(token)
    except (MobileV2AuthError, MobileV2StoreError):
        await websocket.close(code=1008)
        return
    if session.get("role") == "member":
        if not _verify_active_member(root, str(session.get("member_id") or ""), session.get("account_id")):
            await websocket.close(code=1008)
            return

    org_id = _org_id(root)
    inprocess = str(getattr(getattr(websocket.app, "state", None), "mobile_v2_inprocess_token", "") or "").strip()

    if inprocess:
        # 同进程运行（主服务模式）：构造验证通过的新 WebSocket Scope，直接复用现有实时服务
        from src.web.routers.app_api.realtime import app_socket

        bridge_headers = _bridge_headers(session, inprocess)
        raw_headers = list(websocket.scope.get("headers") or [])
        for key, value in bridge_headers.items():
            raw_headers.append((key.lower().encode("latin-1"), value.encode("latin-1")))
        delegated_scope = dict(websocket.scope)
        delegated_scope["headers"] = raw_headers
        delegated_scope["path"] = "/api/ws"
        delegated_scope["query_string"] = urlencode({"orgId": org_id}).encode("ascii")
        delegated = WebSocket(delegated_scope, receive=websocket._receive, send=websocket._send)
        await app_socket(delegated)
        return

    # 独立无执行手机网关模式：通过回环中继转发到常驻主服务 /api/ws
    relay_url = os.getenv(_RELAY_URL_ENV, "").strip().rstrip("/")
    relay_token = os.getenv(_RELAY_TOKEN_ENV, "").strip()
    if not relay_url or not relay_token:
        await websocket.close(code=1011)
        return

    ws_base = relay_url.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
    upstream_url = f"{ws_base}/api/ws?{urlencode({'orgId': org_id})}"
    headers = _bridge_headers(session, relay_token)

    try:
        import websockets
    except ImportError:
        await websocket.close(code=1011)
        return

    await websocket.accept()
    try:
        from src.gateway import app_protocol as F

        async with websockets.connect(upstream_url, additional_headers=headers) as upstream:
            async def client_to_upstream():
                while True:
                    text = await websocket.receive_text()
                    await upstream.send(text)

            async def upstream_to_client():
                async for message in upstream:
                    if isinstance(message, str):
                        try:
                            payload = json.loads(message)
                        except ValueError:
                            continue
                        if isinstance(payload, dict) and isinstance(payload.get("type"), str):
                            kind = payload.pop("type")
                            try:
                                await websocket.send_json(F.make_app_frame(kind, **payload))
                            except Exception:
                                continue
                    else:
                        await websocket.send_bytes(message)

            t1 = asyncio.create_task(client_to_upstream())
            t2 = asyncio.create_task(upstream_to_client())
            done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                exc = task.exception()
                if exc and not isinstance(exc, (WebSocketDisconnect, asyncio.CancelledError)):
                    raise exc
    except WebSocketDisconnect:
        return
    except Exception:
        try:
            await websocket.close(code=1011)
        except Exception:
            pass
