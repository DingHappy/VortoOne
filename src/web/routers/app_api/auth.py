"""登录前信息、邮箱登录/注册、外壳交接登录、一次性登录与修改登录邮箱路由。"""
from __future__ import annotations

import asyncio
import json
import re
import logging
import os
import sqlite3
from typing import Literal
from fastapi import Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from src.web import app_views as views
from src.web import app_feedback, app_staff, member_auth
from src.workflow.members.registry import MemberRegistry
from ._common import (
    API_CONTRACT,
    MIN_API,
    _HANDOVERS,
    _NEEDS_OWNER,
    _ORG,
    _configured_invitation_origin,
    _current_profile,
    _error,
    _invitation_origin,
    _join_codes_on,
    _local_setup,
    _manager,
    _no_store,
    _pkg,
    _reauth_code_error,
    _who,
)

router = member_auth.MemberAPIRouter()


# ── 登录前可读 ────────────────────────────────────────────────────────────────

@router.get("/api/instance")
async def instance(request: Request):
    from src.web.auth import get_api_token
    from src.web.routers.ai_apps import server_url      # 设了 VORTOONE_PUBLIC_URL（专用网络里的地址）就报它
    from importlib import metadata
    # Native Desktop supplies its package version to the bundled backend.
    # A server installed separately still reports its Python distribution version.
    bundled = os.getenv("VORTOONE_BUNDLED_DESKTOP_VERSION", "")
    if os.getenv("VORTOONE_BUNDLED_DESKTOP") == "1" and re.fullmatch(
        r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?", bundled
    ):
        version = bundled
    else:
        version = "dev"
        for package in ("vortoone", "vortocode"):  # 包名改名（ADR-018 批次 E）前后都认
            try:
                version = metadata.version(package)
                break
            except metadata.PackageNotFoundError:
                continue
    # 公开信息，不带凭据：Desktop 的首次引导要从它自己的窗口核对一个地址是不是 VortoOne（跨域读取）
    return JSONResponse({"name": "VortoOne", "version": version, "api": API_CONTRACT, "minApi": MIN_API,
                         "url": server_url(request),
                         "signIn": {"email": bool(get_api_token()), "google": False, "github": False, "apple": False},
                         "signup": "invite", "cloud": False, "ownerClaim": _claim_waiting()},
                        headers={"Access-Control-Allow-Origin": "*"})


def _claim_waiting() -> bool:
    """装好后还没人认领：只收认领链接，别的登录和注册都不收（src/workflow/members/owner_account.py）。"""
    from src.workflow.members.owner_account import OwnerAccount
    return OwnerAccount(os.getcwd()).waiting()


@router.get("/api/app/auth-config")
async def auth_config():
    from src.workflow.members.person_mention_proxy import enabled as proxy_enabled
    from src.workflow.members.person_mentions import creation_enabled

    local_feedback = views.owner_connection()
    # Advertise only whether a shareable HTTPS origin is configured, never the host or route.
    try:
        public_invites = bool(await asyncio.to_thread(_configured_invitation_origin))
    except (OSError, ValueError, RuntimeError):
        public_invites = False
    # The durable outbox can replay the owner's normal chat requests by client ID.
    return JSONResponse({
        "socialProviders": {"google": False, "github": False}, "signupOpen": False, "firstRun": False,
        "ownerClaim": _claim_waiting(), "passwordReset": _join_codes_on(),
        "hasPublicInviteOrigin": public_invites,
        "feedback": local_feedback, "feedbackLocal": local_feedback,
        # workspaceBundleImport：agent 导入已删除（2026-12-06）；仍发 False，旧版 Desktop 缺字段会当作打开
        "workspaceS3Storage": False, "workspaceBundleImport": False,
        "messageMaxLength": views.CHAT_MESSAGE_MAX_LENGTH, "chatRequestIdempotency": True,
        "personMentions": creation_enabled(os.getcwd()), "personMentionProxy": proxy_enabled(os.getcwd()),
    }, headers={"Cache-Control": "no-store"})


_FEEDBACK = "/api/app/feedback"


_FEEDBACK_HEADERS = {"Cache-Control": "no-store"}


@router.get(_FEEDBACK, member=member_auth.ALLOW)
async def feedback_inbox(request: Request, orgId: str, cursor: int | None = Query(None, ge=1, le=2**63 - 1),
                         limit: int = Query(50, ge=1, le=100)):
    root = _pkg()._root(orgId)
    if _manager(request, root, "space.edit_settings") is None:
        return _error(403, "owner_proof_required", "查看本地反馈要有「修改空间设置」权限（所有者要已认证的会话）")
    try:
        listing = await asyncio.to_thread(app_feedback.listing, root, cursor, limit)
    except (sqlite3.Error, OSError):
        return _error(503, "feedback.unavailable", "本地反馈暂时不可读")
    return JSONResponse(listing, headers=_FEEDBACK_HEADERS)


@router.post(_FEEDBACK, status_code=204, member=member_auth.ALLOW)
async def submit_feedback(request: Request):
    from src.workflow.members.registry import Damaged, Refused

    root = os.getcwd()
    who = _who(request, root)
    if who is None or (who.is_owner and not app_staff.owner_proof(request)):
        return _error(403, "forbidden", "反馈需要已认证的所有者或在册成员")
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        return _error(415, "feedback.invalid", "本地反馈只接受 JSON 请求")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > app_feedback.MAX_BODY:
            return _error(413, "feedback.too_large", "反馈请求过大")
        raw.extend(chunk)
    try:
        identifier, org_id, feedback = app_feedback.parse_submission(json.loads(raw))
    except (ValueError, RecursionError):
        return _error(400, "feedback.invalid", "反馈只接受有效的工作区编号、请求编号及 1 至 4000 字符的文字")
    _pkg()._root(org_id)

    def save():
        if who.is_owner:
            app_feedback.submit(root, identifier, feedback, who)
            return
        with MemberRegistry(root).while_member_active(who):
            app_feedback.submit(root, identifier, feedback, who)

    try:
        await asyncio.to_thread(save)
    except Refused:
        return _error(403, "forbidden", "只有在册成员能提交反馈")
    except app_feedback.FeedbackConflict as error:
        return _error(409, "feedback.conflict", str(error))
    except (Damaged, sqlite3.Error, OSError):
        return _error(503, "feedback.unavailable", "本地反馈暂时无法保存")
    return Response(status_code=204, headers=_FEEDBACK_HEADERS)


class _SignIn(BaseModel):
    email: str = ""
    password: str = ""


@router.post("/api/app/sign-in-options")
async def sign_in_options(body: _SignIn):
    """单主人服务不按邮箱枚举账号；所有地址都走同一个令牌密码入口。"""
    return {"account": True, "password": True, "providers": [], "canSignUp": False}


@router.post("/api/auth/sign-in/email")
async def sign_in(body: _SignIn, request: Request, response: Response):
    """界面的登录框。密码一栏填的是主人令牌就按所有者登录（邮箱不参与判断，沿用 /api/auth/login）；
    是所有者账号的邮箱就按所有者的密码核对；都不是的话按成员账号的邮箱加密码登录。
    失败都回同一句话，看不出是哪一种没对上。还没人认领时成员登录不收。"""
    from src.web.auth import get_api_token
    from src.web.routers.auth_routes import LoginBody, login
    from src.workflow.members.accounts import Locked, MemberAccounts, WrongCredentials
    from src.workflow.members.owner_account import OwnerAccount
    root = os.getcwd()
    result = await login(LoginBody(token=body.password), request, response)
    if not isinstance(result, JSONResponse):
        return {"redirect": False, "token": None, "user": views.me(root)["user"]}
    wrong = JSONResponse({"code": "INVALID_EMAIL_OR_PASSWORD", "message": "邮箱、密码或令牌不正确"}, status_code=401)
    if not views.owner_connection() or not member_auth.same_origin(request):
        return wrong
    try:
        owner = await asyncio.to_thread(OwnerAccount(root).sign_in, body.email, body.password)
    except Locked as error:
        return JSONResponse({"code": "TOO_MANY_REQUESTS", "message": str(error)}, status_code=429)
    except WrongCredentials:
        return wrong
    if owner:                                           # 所有者的邮箱和密码：给的就是所有者的登录
        await login(LoginBody(token=get_api_token()), request, response)
        return {"redirect": False, "token": None, "user": views.me(root)["user"]}
    if _claim_waiting():
        return wrong
    accounts = MemberAccounts(root)
    try:
        account_id, token = await asyncio.to_thread(accounts.sign_in, body.email, body.password)
    except Locked as error:
        return JSONResponse({"code": "TOO_MANY_REQUESTS", "message": str(error)}, status_code=429)
    except (WrongCredentials, ValueError, OSError):
        return wrong
    account = accounts.get(account_id) or {}
    member_auth.set_cookie(request, response, token)
    return {"redirect": False, "token": None,
            "user": {"id": account.get("member") or account_id, "name": account.get("name"),
                     "email": account.get("email")}}


class _SignUp(BaseModel):
    name: str = ""
    email: str = ""
    password: str = ""


@router.post("/api/auth/sign-up/email")
async def sign_up(body: _SignUp, request: Request, response: Response):
    """凭邀请注册成员账号：必须带一份还有效的邀请令牌，邮箱要和邀请上写的一致。注册不等于加入——
    加入是下一步「接受邀请」。没有开放注册。"""
    from src.workflow.members.accounts import MemberAccounts
    from src.workflow.members.registry import MemberRegistry, login_name
    root = os.getcwd()
    from src.workflow.members.owner_account import OwnerAccount
    closed = JSONResponse({"code": "SIGNUP_CLOSED", "message": "要有一份还有效的邀请才能注册"}, status_code=403)
    if not views.owner_connection() or not member_auth.same_origin(request) or _claim_waiting():
        return closed
    if await asyncio.to_thread(OwnerAccount(root).is_owner_email, body.email):
        return JSONResponse({"code": "INVALID_SIGN_UP", "message": "这个邮箱已经有账号了"}, status_code=422)
    try:
        invitation = MemberRegistry(root).invitation(request.headers.get("x-invitation-token", ""))
        if invitation is None or (invitation.get("email") and invitation["email"] != login_name(body.email)):
            return closed
        accounts = MemberAccounts(root)
        account_id, token = await asyncio.to_thread(
            accounts.create_with_activation_session, body.email, body.name, body.password,
        )
    except ValueError as error:
        return JSONResponse({"code": "INVALID_SIGN_UP", "message": str(error)}, status_code=422)
    except OSError:
        return JSONResponse({"code": "UNAVAILABLE", "message": "账号暂时建不了"}, status_code=409)
    member_auth.set_cookie(request, response, token)
    return {"token": None, "user": {"id": account_id, "name": body.name.strip(), "email": login_name(body.email)}}


class _OwnerClaim(BaseModel):
    token: str = ""
    name: str = ""
    email: str = ""
    password: str = ""


@router.post("/api/auth/owner-claim")
async def owner_claim(body: _OwnerClaim, request: Request, response: Response):
    """装好时的一次性认领链接：第一个凭它填名字、邮箱、密码的人成为所有者，链接随即作废。
    链接不对、过期、用过回 401；已经有所有者回 409。"""
    from src.web.auth import get_api_token
    from src.web.routers.auth_routes import LoginBody, login
    from src.workflow.members.accounts import MemberAccounts
    from src.workflow.members.owner_account import OwnerAccount, Taken, WrongClaim
    root = os.getcwd()
    if not get_api_token() or not member_auth.same_origin(request):
        return JSONResponse({"code": "INVALID_TOKEN", "message": "认领链接不对"}, status_code=401)
    try:
        if await asyncio.to_thread(MemberAccounts(root).has_email, body.email):
            return JSONResponse({"code": "INVALID_CLAIM", "message": "这个邮箱已经是成员的账号"}, status_code=422)
        await asyncio.to_thread(OwnerAccount(root).claim, body.token, body.name, body.email, body.password)
    except WrongClaim as error:
        return JSONResponse({"code": "INVALID_TOKEN", "message": str(error)}, status_code=401)
    except Taken as error:
        return JSONResponse({"code": "ALREADY_CLAIMED", "message": str(error)}, status_code=409)
    except ValueError as error:
        return JSONResponse({"code": "INVALID_CLAIM", "message": str(error)}, status_code=422)
    except (OSError, RuntimeError):
        return JSONResponse({"code": "UNAVAILABLE", "message": "暂时认领不了"}, status_code=409)
    await login(LoginBody(token=get_api_token()), request, response)
    return {"redirect": False, "token": None, "user": views.me(root)["user"]}


class _ResetRequest(BaseModel):
    email: str = ""
    redirectTo: str = ""        # noqa: N815 —— 界面的字段名；不用它拼链接（防跳到别处），只用本服务的地址


@router.post("/api/auth/request-password-reset")
async def request_password_reset(body: _ResetRequest, request: Request):
    """自己找回密码：邮箱有成员账号就发一封重置链接。有没有这个账号都回同一句话。只在配好发信时可用。"""
    from src.workflow.members import join_codes
    from src.workflow.members.accounts import MemberAccounts
    if not views.owner_connection() or not member_auth.same_origin(request):
        return JSONResponse({"code": "FORBIDDEN", "message": "这里现在不能找回密码"}, status_code=403)
    if not join_codes.enabled():
        return JSONResponse({"code": "MAIL_OFF", "message": "这个家没有配好发信：请让所有者在成员资料里给你重置链接"},
                            status_code=409)
    origin = _invitation_origin(request)

    def send():
        accounts = MemberAccounts(os.getcwd())
        account_id = accounts.account_with_email(body.email)
        if account_id is None:
            return
        try:
            token, _expires = accounts.reset_link(account_id)
        except LookupError:
            return  # No local credential, or the account disappeared during the lookup.
        join_codes.CODES.mail(accounts.get(account_id)["email"], "重置你的密码",
                              f"打开这个链接设一个新密码：\n{origin}/reset-password?token={token}\n"
                              "不是你在找回密码的话，忽略这封邮件就好。")

    try:
        await asyncio.to_thread(send)
    except (OSError, join_codes.CodeError):          # smtplib 的错误都是 OSError
        logging.getLogger(__name__).warning("找回密码的邮件没有发出", exc_info=True)
    return {"status": True}


class _Reset(BaseModel):
    token: str = ""
    newPassword: str = ""       # noqa: N815 —— 界面的字段名


@router.post("/api/auth/reset-password")
async def reset_password(body: _Reset, request: Request):
    """凭重置链接里的令牌改密码。改完这个账号在各处的登录全部退出，要用新密码重新登录。"""
    from src.workflow.ai_apps.store import Damaged as AiAppsDamaged
    from src.workflow.members.accounts import Damaged, MemberAccounts
    if not views.owner_connection() or not member_auth.same_origin(request):
        return JSONResponse({"code": "INVALID_TOKEN", "message": "重置链接不对或已过期"}, status_code=400)
    try:
        accounts = MemberAccounts(os.getcwd())
        await asyncio.to_thread(accounts.reset_password, body.token, body.newPassword)
    except LookupError:
        return JSONResponse({"code": "INVALID_TOKEN", "message": "重置链接不对或已过期"}, status_code=400)
    except (AiAppsDamaged, Damaged, OSError):
        return JSONResponse({"code": "UNAVAILABLE", "message": "暂时改不了密码"}, status_code=409)
    except ValueError as error:
        return JSONResponse({"code": "INVALID_PASSWORD", "message": str(error)}, status_code=422)
    return {"status": True}


_HANDOVER_SECONDS = 60


def _handover_key(code: str) -> str:
    import hashlib
    return hashlib.sha256(code.encode("utf-8", "surrogatepass")).hexdigest()


@router.post("/api/auth/handover")
async def handover_start(request: Request):
    """只认显式的 Bearer 主人令牌：已登录的页面不能替别的窗口再造登录。"""
    import secrets
    import time
    from src.web.auth import ct_eq, get_api_token
    token = get_api_token()
    authorization = request.headers.get("authorization", "")
    if not token or not authorization.startswith("Bearer ") or not ct_eq(authorization[7:].strip(), token):
        return _error(403, "forbidden", "交接登录需要主人令牌")
    now = time.monotonic()
    for key in [key for key, expires in _HANDOVERS.items() if expires <= now]:
        _HANDOVERS.pop(key, None)
    if len(_HANDOVERS) >= 32:
        return _error(429, "too_many", "等待中的交接登录太多，请稍后再试")
    code = secrets.token_urlsafe(32)
    _HANDOVERS[_handover_key(code)] = now + _HANDOVER_SECONDS
    return {"code": code, "expiresIn": _HANDOVER_SECONDS}


@router.get("/api/auth/handover/{code}")
async def handover_finish(code: str, request: Request):
    """用掉交接码：对了就登录并跳回首页；错的、过期的、用过的一律回登录页，不说明是哪一种。"""
    import time
    from fastapi.responses import RedirectResponse
    from src.web.auth import get_api_token
    from src.web.routers.auth_routes import set_owner_cookie
    expires = _HANDOVERS.pop(_handover_key(code), None)
    token = get_api_token()
    if expires is None or expires <= time.monotonic() or not token:
        return RedirectResponse("/login", status_code=303)
    # Only the managed loopback client can enter the join page this way.
    # The invitation stays in native memory and is never part of this request.
    from src.web.routers.computers import direct_local_request
    joining = request.url.query == "desktop_join=1" and direct_local_request(request)
    redirect_to = "/"
    try:
        if not request.url.query and direct_local_request(request):
            from src.workflow import desktop_setup
            if desktop_setup.enabled():
                # A guest can join without finishing their own host setup.
                # On a cold start return to the previously paired workspace.
                from src.gateway.desktop_workspaces import directory
                manager = directory(os.getcwd())
                active = manager.guests.get(manager.active)
                joining = bool(active and active.record.get("host"))
        state = None if joining else await _local_setup(request)
        if joining:
            redirect_to = "/desktop/join"
        elif state and state["step"] != "done":
            redirect_to = "/onboarding"
    except (OSError, ValueError):
        # Keep authentication available so the onboarding page can display and retry this read failure.
        redirect_to = "/onboarding"
    response = RedirectResponse(redirect_to, status_code=303)
    set_owner_cookie(request, response, token)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.post("/api/app/phone-sign-in", member=member_auth.ALLOW)
async def phone_sign_in(request: Request):
    """界面「在手机上打开」：给调用人自己开一个 5 分钟、只能用一次的登录。server 是别的设备该连的地址。"""
    from src.web.routers.ai_apps import server_url
    from src.workflow.members.accounts import MemberAccounts, ReauthenticationRequired
    from src.workflow.members.one_time import OWNER, PENDING, TooMany
    if not views.owner_connection() or not member_auth.same_origin(request):
        return _error(403, "forbidden", "这里开不了一次性登录")
    account = getattr(request.state, "member_account", None)

    def mint():
        if account is None:
            return PENDING.mint(OWNER)
        accounts = MemberAccounts(os.getcwd())
        return accounts.mint_one_time(request.cookies.get(member_auth.MEMBER_COOKIE, ""), account["id"])

    try:
        token, seconds = await asyncio.to_thread(mint)
    except ReauthenticationRequired:
        return _error(401, "unauthorized", "请重新登录")
    except TooMany as error:
        return _error(429, "too_many", str(error))
    except (ValueError, OSError):
        return _error(503, "unavailable", "暂时开不了一次性登录")
    return {"token": token, "server": server_url(request), "expiresIn": seconds}


class _OneTime(BaseModel):
    token: str = ""


@router.post("/api/auth/sign-in/one-time-token")
async def one_time_sign_in(body: _OneTime, request: Request, response: Response):
    """另一台设备凭一次性登录换自己的登录。错的、过期的、用过的回同一句话。"""
    from src.web.auth import get_api_token
    from src.web.routers.auth_routes import set_owner_cookie
    from src.workflow.members.accounts import MemberAccounts
    from src.workflow.members.one_time import OWNER
    refused = JSONResponse({"code": "INVALID_TOKEN", "message": "这个登录链接不对、过期或已经用过"}, status_code=401)
    owner_token = get_api_token()
    if not owner_token or not member_auth.same_origin(request):
        return refused
    root = os.getcwd()
    try:
        who, session, account = await asyncio.to_thread(MemberAccounts(root).redeem_one_time, body.token)
    except (LookupError, ValueError, OSError):
        return refused
    if who == OWNER:
        set_owner_cookie(request, response, owner_token)
        return {"redirect": False, "token": None, "user": views.me(root)["user"]}
    if session is None:
        return refused
    member_auth.set_cookie(request, response, session)
    return {"redirect": False, "token": None,
            "user": {"id": account["member"] or account["id"], "name": account["name"], "email": account["email"]}}


@router.post("/api/auth/sign-out")
async def sign_out(request: Request, response: Response):
    """所有者的登录和成员的会话都退出。成员的会话在服务端也作废，不只是清 Cookie。"""
    from src.web.routers.auth_routes import logout
    from src.workflow.members.accounts import MemberAccounts
    await logout(request, response)
    token = request.cookies.get(member_auth.MEMBER_COOKIE, "")
    if token and member_auth.same_origin(request):
        try:
            MemberAccounts(os.getcwd()).sign_out(token)
        except (ValueError, OSError):
            pass                       # 账号文件读写不了：Cookie 照清，会话到期自己失效
    member_auth.clear_cookie(response)
    return {"success": True}


class _DeviceAccountSignOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    userId: str | None = Field(default=None, min_length=1, max_length=200)


@router.post("/api/app/device-accounts/sign-out", member=member_auth.ALLOW)
async def device_sign_out(request: Request, response: Response, body: _DeviceAccountSignOut | None = None):
    """退出当前账号。明确提供账号时，先核对它就是当前会话，防止旧页面退出后来登录的人。"""
    if body is not None and "userId" in body.model_fields_set:
        if body.userId is None:
            return _error(422, "invalid", "账号编号必须是非空字符串")
        account = getattr(request.state, "member_account", None)
        if account is None:
            if not app_staff.owner_proof(request):
                return _error(403, "owner_proof_required", "退出指定账号需要已认证的同源会话")
            current = views.owner_id(os.getcwd())
        else:
            current = member_auth.member_id(account) or account["id"]
        if body.userId != current:
            return _error(404, "not_found", "这个浏览器的当前会话不是指定账号")
    await sign_out(request, response)
    return {"signedIn": False}


class _EmailChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    newEmail: str = Field(min_length=3, max_length=254)
    code: str | None = Field(default=None, max_length=16)


def _email_code_key(account_id: str) -> str:
    return "account-email:" + account_id


@router.post("/api/app/account/email", member=member_auth.ALLOW)
async def change_login_email(body: _EmailChange, request: Request):
    from src.workflow.members import join_codes
    from src.workflow.members.accounts import Damaged, EmailHeld, MemberAccounts
    from src.workflow.members.registry import login_name

    root = os.getcwd()
    actor = member_auth.principal(request, root)
    if actor.is_owner:
        if not app_staff.owner_proof(request):
            return _error(403, "owner_proof_required", _NEEDS_OWNER)
        return _error(409, "account.owner_email", "所有者的登录由本机所有者认领管理，这里不能改")
    account = request.state.member_account
    try:
        address = login_name(body.newEmail)
    except ValueError:
        return _error(400, "account.invalid_email", "新邮箱地址无效")
    if address == account["email"]:
        return _error(400, "email.same", "和现在的登录邮箱一样")
    accounts = MemberAccounts(root)
    token = request.cookies.get(member_auth.MEMBER_COOKIE, "")
    try:
        if address != account["email"] and await asyncio.to_thread(accounts.account_with_email, address):
            return _error(409, "email.held", "这个邮箱已经是别的账号了")
        recent = await asyncio.to_thread(accounts.recently_signed_in, account["id"], token)
        if not join_codes.enabled():
            if not recent:
                return _error(403, "reauth.sign_in", "先用密码重新登录一次，10 分钟内回来改")
            await asyncio.to_thread(accounts.change_email, account["id"], address)
            if account.get("member"):
                await asyncio.to_thread(MemberRegistry(root).set_member_email, account["member"], address)
            return _no_store({"status": "changed", "email": address})
        if body.code:
            try:
                join_codes.CODES.check(_email_code_key(account["id"]), account["email"], body.code)
            except join_codes.CodeError as error:
                return _reauth_code_error(error)
        elif not recent:
            try:
                wait = await asyncio.to_thread(
                    join_codes.CODES.send_code, _email_code_key(account["id"]), account["email"], "更换登录邮箱的验证码",
                    "你在把这个家的登录邮箱换成别的地址，验证码是 {code}，10 分钟内有效。\n不是你在操作的话，改一下密码。")
            except join_codes.CodeError as error:
                return _reauth_code_error(error)
            except OSError:
                return _error(503, "mail_unavailable", "验证码没有发出去，请稍后再试")
            return _no_store({"status": "code", "email": account["email"], "resendIn": wait})
        link = await asyncio.to_thread(accounts.email_link, account["id"], address)
        origin = _invitation_origin(request)
        sent = await asyncio.to_thread(
            join_codes.CODES.mail, address, "确认新的登录邮箱",
            f"打开这个链接，把这个家的登录邮箱换成 {address}（24 小时内有效）：\n"
            f"{origin}/api/app/account/email/confirm?token={link}\n不是你在操作的话，忽略这封邮件就好。")
        if not sent:
            return _error(429, "reauth.code_wait", "发得太多了，请过一会儿再试")
    except EmailHeld as error:
        return _error(409, "email.held", str(error))
    except (Damaged, OSError, join_codes.CodeError):
        return _error(503, "unavailable", "暂时改不了登录邮箱")
    return _no_store({"status": "sent", "email": address})


@router.get("/api/app/account/email/confirm")
async def confirm_login_email(request: Request, token: str = Query(default="", max_length=200)):
    """新邮箱里的确认链接（不要求登录，凭链接里的令牌）。换好以后给旧邮箱发「不是我改的」。"""
    from fastapi.responses import RedirectResponse
    from src.workflow.members import join_codes
    from src.workflow.members.accounts import Damaged, EmailHeld, LinkGone, MemberAccounts
    root = os.getcwd()
    try:
        _, member_id, old, new, undo = await asyncio.to_thread(MemberAccounts(root).confirm_email, token)
        if member_id:
            await asyncio.to_thread(MemberRegistry(root).set_member_email, member_id, new)
    except (LinkGone, EmailHeld):
        return RedirectResponse("/?email=failed", status_code=303, headers={"Cache-Control": "no-store"})
    except (Damaged, OSError):
        return RedirectResponse("/?email=failed", status_code=303, headers={"Cache-Control": "no-store"})
    origin = _invitation_origin(request)
    try:
        await asyncio.to_thread(
            join_codes.CODES.mail, old, "你的登录邮箱换了",
            f"这个家的登录邮箱刚换成了 {new}。\n不是你改的话，7 天内打开这个链接换回来，所有登录都会结束：\n"
            f"{origin}/email-undo?token={undo}", notice=True)
    except (OSError, join_codes.CodeError):
        logging.getLogger(__name__).warning("旧邮箱的「邮箱换了」通知没有发出", exc_info=True)
    return RedirectResponse("/?email=changed", status_code=303, headers={"Cache-Control": "no-store"})


class _OnboardingStep(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    step: Literal["workspace", "context", "import", "agents", "computer", "ai", "team", "done"] | None = None
    finished: Literal[True] | None = None


@router.patch(_ORG + "/onboarding")
async def save_onboarding(org_id: str, body: _OnboardingStep, request: Request):
    """新建空间的引导：这个家只有一个、早已设好（本机安装走 /api/app/desktop-setup），没有要接着走的引导。
    照实回「已经完成」，带上主助理和当前的 /me；不另存一份不生效的进度。"""
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None or not who.is_owner:
        return _error(403, "forbidden", "引导只有所有者能走")
    if not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", _NEEDS_OWNER)
    if (body.step is None) == (body.finished is None):
        return _error(400, "invalid", "要么给 step，要么给 finished: true")
    profile = await _current_profile(root, request, who)
    if isinstance(profile, JSONResponse):
        return profile
    return JSONResponse({"step": "done", "finished": True, "rightHandId": views.main_agent_id(root), "me": profile},
                        headers={"Cache-Control": "no-store"})
