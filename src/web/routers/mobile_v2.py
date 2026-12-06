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
import json
import logging
import os
import time
import uuid
from typing import Any, Dict, Literal, Optional
from urllib.parse import quote, urlencode

from fastapi import APIRouter, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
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
from src.workflow.members.accounts import Damaged, Locked, MemberAccounts, WrongCredentials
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
) -> tuple[int, Any]:
    relay_url, asgi_app, secret = _bridge_target(request)
    headers = _bridge_headers(session, secret)
    clean_params = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
    try:
        if asgi_app is not None:
            transport = httpx.ASGITransport(app=asgi_app, client=("127.0.0.1", 0))
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1", timeout=20.0) as client:
                resp = await client.request(method, app_path, params=clean_params, json=json_body, headers=headers)
        else:
            async with httpx.AsyncClient(base_url=str(relay_url), timeout=20.0) as client:
                resp = await client.request(method, app_path, params=clean_params, json=json_body, headers=headers)
    except httpx.HTTPError:
        raise HTTPException(status_code=503, detail="常驻主服务暂时不可达") from None

    if resp.status_code == 204 or not resp.content:
        return resp.status_code, None
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, {"detail": resp.text[:400]}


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
            found = MemberAccounts(root).find_by_external_identity(verified.issuer, verified.subject)
        except (Damaged, OSError, ValueError):
            found = None
        if found and _verify_active_member(root, str(found["member"]), str(found["id"])):
            role = "member"
            member_id = str(found["member"])
            account_id = str(found["id"])

    store = MobileV2Sessions(root)
    consumed_jti = False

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

    return _reply(
        {
            "dms": (dms_d or {}).get("dms", []) if dms_s == 200 and isinstance(dms_d, dict) else [],
            "channels": (ch_d or {}).get("channels", []) if ch_s == 200 and isinstance(ch_d, dict) else [],
            "members": (mem_d or {}).get("members", []) if mem_s == 200 and isinstance(mem_d, dict) else [],
            "agents": (ag_d or {}).get("agents", []) if ag_s == 200 and isinstance(ag_d, dict) else [],
            "agentStatus": (st_d or {}).get("agents", []) if st_s == 200 and isinstance(st_d, dict) else [],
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
):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    cid = quote(channelId, safe="")
    status, data = await _proxy_app(
        request,
        session,
        "GET",
        f"{org}/channels/{cid}/messages",
        params={"before": before, "limit": limit, "threadId": threadId},
    )
    return _forward_response(status, data)


class _SendMessageBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channelId: str = Field(min_length=1, max_length=128)
    body: str = Field(min_length=1, max_length=20000)
    clientId: Optional[str] = Field(default=None, max_length=120)
    threadId: Optional[str] = Field(default=None, max_length=128)
    replyTo: Optional[str] = Field(default=None, max_length=128)
    openThread: bool = False


@router.post("/messages/send")
async def send_message(body: _SendMessageBody, request: Request):
    session = _authenticate(request)
    org = _home_org_prefix(os.getcwd())
    cid = quote(body.channelId, safe="")
    payload: Dict[str, Any] = {"body": body.body, "openThread": body.openThread}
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
        url = str(data.get("url") or "")
        if "/invite/" in url:
            from src.gateway.platform_client import PlatformClientError, platform_client_from_env

            client = platform_client_from_env()
            if client is not None:
                home_invite_token = url.rsplit("/invite/", 1)[-1].strip()
                try:
                    plat = await client.create_invite(
                        _home_id(root),
                        home_invite_token=home_invite_token,
                        email=str(body.email or ""),
                    )
                    data = {
                        **data,
                        "platformCode": plat.get("code"),
                        "platformJoinUrl": plat.get("joinUrl"),
                        "platformDeepLink": plat.get("deepLink"),
                    }
                except PlatformClientError as error:
                    logger.warning("同步统一邀请码到瘦登录平台失败（本地邀请仍可用）：%s", error)
    return _forward_response(code, data)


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
