"""主人与空间设置、账号注销、身份组与成员、邀请链接、个人侧栏与成员手机路由。"""
from __future__ import annotations

import asyncio
import json
import os
from typing import Any, Dict, List, Literal
from fastapi import Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from src.utils.home_maintenance import HomeMaintenanceError
from src.web import app_views as views
from src.web import (
    app_channels,
    app_members,
    app_notice_inbox,
    app_org_logo,
    app_prefs,
    app_profile_avatar,
    app_staff,
    member_auth,
)
from src.workflow.members.registry import Damaged, MAX_GROUPS, MAX_MEMBERS, MemberRegistry, Refused, is_member_id
from ._common import (
    ADMIN_AUDIT_EVENT,
    _NEEDS_OWNER,
    _NOT_MEMBER,
    _ORG,
    _admin,
    _configured_invitation_origin,
    _current_profile,
    _error,
    _invitation_origin,
    _local_personal_codex_owner,
    _local_setup,
    _local_setup_enabled,
    _manager,
    _member_may,
    _member_reauth_refusal,
    _members_call,
    _no_store,
    _origin,
    _pkg,
    _reauth_code_error,
    _shareable_invitation_origin,
    _sidebar,
    _via_bridge,
    _waiting_for,
    _who,
)

router = member_auth.MemberAPIRouter()


def _setup_view(state: dict) -> dict:
    from src.workflow.desktop_setup import current_step
    configured = views.model_connected()
    fields = ("mode", "name", "context", "workArea")
    return {**{key: state[key] for key in fields if key in state},
            "step": current_step(state, configured), "modelConfigured": configured}


@router.get("/api/app/me", member=member_auth.ALLOW_DELETING)
async def me(request: Request, response: Response):
    from src.web.routers.computers import has_computer_owner_proof

    response.headers["Cache-Control"] = "no-store"
    root = os.getcwd()
    actor = member_auth.principal(request, root)
    result = await _current_profile(root, request, actor)
    if actor.is_owner and has_computer_owner_proof(request):
        try:
            setup = await _local_setup(request)
        except (OSError, ValueError):
            return _error(409, "setup_unavailable", "本机引导进度无法读取")
        if setup:
            result["desktopManaged"] = True
            if setup.get("modelDeferred") is True:
                result["desktopModelDeferred"] = True
            if setup["step"] != "done":
                result["desktopSetup"] = _setup_view(setup)
    return result


@router.get(_ORG + "/antigravity/status")
async def antigravity_status(org_id: str, request: Request):
    from src.agents.backends.antigravity import personal_antigravity_status
    from src.web.routers.computers import has_computer_owner_proof

    root = _pkg()._root(org_id)
    if (not _local_setup_enabled(request) or not member_auth.principal(request, root).is_owner
            or not has_computer_owner_proof(request)):
        return _error(403, "local_owner_required", "请在本机 VortoOne Desktop 的所有者工作区查看 Antigravity。")
    return _no_store({"status": await personal_antigravity_status()})


class _AntigravityConnect(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    verifyOnly: bool = False


@router.post(_ORG + "/antigravity/connect")
async def connect_antigravity(org_id: str, request: Request, response: Response, body: _AntigravityConnect | None = None):
    from src.agents.backends.antigravity import connect_personal_antigravity
    from src.gateway.connected_computers import ComputerUnavailable, ConnectedComputers
    from src.web.routers.computers import has_local_owner_browser_session
    from src.workflow.desktop_setup import enabled

    root = _pkg()._root(org_id)
    if not enabled() or not member_auth.principal(request, root).is_owner or not has_local_owner_browser_session(request):
        return _error(403, "local_owner_required", "请在本机 VortoOne Desktop 的所有者工作区连接 Antigravity。")

    computers = ConnectedComputers(root)
    owner_changed = "无法核对本机工作区的当前所有者，请刷新后重试。"
    try:
        identity = await asyncio.to_thread(computers.identity)
    except (ComputerUnavailable, OSError):
        return _error(409, "antigravity_owner_changed", owner_changed)
    if identity["ownership_state"] == "unclaimed":
        return _error(409, "antigravity_owner_changed", owner_changed)

    verify_only = body is not None and body.verifyOnly
    result = await (connect_personal_antigravity(verify_only=True) if verify_only else connect_personal_antigravity())
    try:
        same_owner = identity == await asyncio.to_thread(computers.identity)
    except (ComputerUnavailable, OSError):
        same_owner = False
    if not same_owner or not has_local_owner_browser_session(request):
        return _error(409, "antigravity_owner_changed", owner_changed)
    if result.stop_reason == "busy":
        return _error(409, "antigravity_connect_busy", result.error)
    if result.stop_reason in {"cli_missing", "unavailable"}:
        return _error(503, "antigravity_connect_unavailable", result.error)
    if verify_only and result.stop_reason == "login_required":
        return _no_store({"connected": False})
    if result.error or result.stop_reason != "authenticated":
        return _error(502, "antigravity_connect_failed", result.error or "Antigravity 尚未完成连接。")
    response.headers["Cache-Control"] = "no-store"
    return {"connected": True}


@router.get(_ORG + "/deepseek-harness/status")
async def deepseek_harness_status(org_id: str, request: Request):
    from src.agents.backends.deepseek_harness import personal_deepseek_harness_view
    from src.web.routers.computers import has_computer_owner_proof

    root = _pkg()._root(org_id)
    if (not _local_setup_enabled(request) or not member_auth.principal(request, root).is_owner
            or not has_computer_owner_proof(request)):
        return _error(403, "local_owner_required", "请在本机 VortoOne Desktop 的所有者工作区查看 DeepSeek Harness。")
    return _no_store(await personal_deepseek_harness_view())


class _DeepSeekHarnessCredential(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    credentialId: str = Field(min_length=1, max_length=256)


@router.post(_ORG + "/deepseek-harness/credential")
async def save_deepseek_harness_credential(org_id: str, request: Request, body: _DeepSeekHarnessCredential):
    from src.agents.backends.deepseek_harness import select_personal_deepseek_harness_credential
    from src.web.routers.computers import has_local_owner_browser_session

    root = _pkg()._root(org_id)
    if (not _local_setup_enabled(request) or not member_auth.principal(request, root).is_owner
            or not has_local_owner_browser_session(request)):
        return _error(403, "local_owner_required", "请在本机 VortoOne Desktop 的所有者工作区选择 DeepSeek 凭据。")
    try:
        await asyncio.to_thread(select_personal_deepseek_harness_credential, body.credentialId)
    except ValueError:
        return _error(409, "deepseek_harness_credential_unavailable", "这份 DeepSeek 凭据已不可用，请重新检测。")
    except OSError:
        return _error(503, "deepseek_harness_credential_save_failed", "暂时无法保存 DeepSeek 凭据选择，请重试。")
    return _no_store({"credentialId": body.credentialId})


@router.get(_ORG + "/pi/status")
async def pi_status(org_id: str, request: Request):
    from src.agents.backends.pi import personal_pi_status
    from src.web.routers.computers import has_computer_owner_proof

    root = _pkg()._root(org_id)
    if (not _local_setup_enabled(request) or not member_auth.principal(request, root).is_owner
            or not has_computer_owner_proof(request)):
        return _error(403, "local_owner_required", "请在本机 VortoOne Desktop 的所有者工作区查看 Pi。")
    return _no_store(await personal_pi_status())


class _LocalSetupAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    step: Literal["purpose", "name", "business", "about", "team", "model", "invite", "presets"]
    mode: Literal["personal", "team"] | None = None
    name: str | None = Field(default=None, max_length=80)
    context: str | None = Field(default=None, max_length=600)
    workArea: str | None = Field(default=None, max_length=200)
    skipModel: bool = False


_DESKTOP_MODEL_PROBE_MESSAGES = {
    "setup_model_probe_auth": "模型服务拒绝了身份验证，请检查 API Key、套餐和地址是否匹配",
    "setup_model_probe_endpoint": "找不到模型或接口，请检查模型 ID 和 OpenAI 兼容服务地址",
    "setup_model_probe_insecure_transport": "发送模型密钥或自定义请求头需要 HTTPS。请将服务地址改为 HTTPS 后重试。",
    "setup_model_probe_rate_limit": "模型服务暂时限制请求，请检查用量或稍后重试",
    "setup_model_probe_unavailable": "模型服务暂时不可用，请稍后重试",
    "setup_model_probe_timeout": "等待模型回复超时，请检查网络后重试",
    "setup_model_probe_network": "无法连接模型服务，请检查网络和服务地址",
    "setup_model_probe_failed": "模型未返回有效的聊天回复，请检查服务地址和模型 ID 后重试",
}


@router.patch("/api/app/desktop-setup")
async def save_desktop_setup(body: _LocalSetupAnswer, request: Request):
    from src.llm import endpoints
    from src.llm.providers import InsecureModelTransport
    from src.utils.home_maintenance import HomeMaintenanceError
    from src.web import app_credentials
    from src.web.routers.computers import has_local_owner_browser_session
    from src.workflow import desktop_setup

    if not _local_setup_enabled(request):
        return _error(404, "not_found", "本机引导不可用")
    root = os.getcwd()
    if not member_auth.principal(request, root).is_owner or not has_local_owner_browser_session(request):
        return _error(403, "forbidden", "请在本机工作区完成引导")

    try:
        answer = body.model_dump(exclude={"step", "skipModel"}, exclude_none=True)
        target = None
        tested = False
        if body.step == "model" and not body.skipModel:
            if answer:
                raise ValueError("试连使用这台服务已保存的配置")
            state = await _local_setup(request)
            if state is None:
                return _error(404, "not_found", "本机引导不可用")
            if desktop_setup.current_step(state, views.model_connected()) != "model" and not state.get("modelDeferred"):
                raise desktop_setup.SetupChanged
            try:
                target = app_credentials.desktop_model_probe_target()
            except InsecureModelTransport:
                code = "setup_model_probe_insecure_transport"
            except ValueError:
                code = "setup_model_probe_endpoint"
            else:
                if target is None:
                    raise desktop_setup.ModelRequired
                tested = app_credentials.recent_desktop_model_probe(target)
                code = None if tested else await app_credentials.check_desktop_model(*target)
            if code is not None:
                return _error(502, code, _DESKTOP_MODEL_PROBE_MESSAGES[code])

        def model_configured() -> bool:
            if target is not None:
                try:
                    current_target = app_credentials.desktop_model_probe_target()
                except ValueError:
                    raise desktop_setup.SetupChanged from None
                if current_target != target:
                    raise desktop_setup.SetupChanged
            return views.model_connected()

        def advance():
            # Hold the endpoint constant from the comparison through the durable step change.
            with endpoints.LOCK:
                result = desktop_setup.advance(root, body.step, answer, model_configured, skip_model=body.skipModel)
                if result is not None and tested and target is not None:
                    app_credentials.recent_desktop_model_probe(target, consume=True)
                return result

        result = await asyncio.to_thread(advance)
    except desktop_setup.SetupChanged:
        return _error(409, "setup_changed", "引导进度已更新，请重试")
    except HomeMaintenanceError:
        return _error(409, "setup_busy", "本机引导正在保存，请重试")
    except desktop_setup.ModelRequired:
        return _error(409, "setup_model_required", "先配置模型，或选择稍后设置并进入工作区")
    except ValueError:
        return _error(400, "invalid_setup_answer", "请检查当前步骤填写的信息")
    except OSError:
        return _error(503, "setup_unavailable", "本机引导进度无法保存")
    if result is None:
        return _error(404, "not_found", "本机引导不可用")
    view = _setup_view(result)
    if body.step == "presets" and result["mode"] == "personal" and view["modelConfigured"]:
        view["rightHandId"] = views.main_agent_id(root)
    return JSONResponse(view, headers={"Cache-Control": "no-store"})


def _workspace_unread_counts(root: str, actor, waiting=()) -> list[dict[str, Any]]:
    service = app_channels.channels(root)
    unread = sum(row.get("unreadCount", 0) for row in service.list(actor) if not row.get("muted"))
    unread += service.unread_thread_count(actor)
    if actor.is_owner:
        notices = app_notice_inbox.count(root, waiting=waiting)
    elif actor.is_member and is_member_id(actor.id):
        notices = app_notice_inbox.count(root, member_id=actor.id, waiting=waiting)   # 他自己的收件箱（ADR-032）
    else:
        notices = {"unread": 0, "waiting": 0}
    return [{"orgId": views.home_id(root), "unread": unread + notices["unread"], "waiting": notices["waiting"]}]


@router.get("/api/app/device-accounts", member=member_auth.ALLOW)
async def device_accounts(request: Request, response: Response):
    """Report the account of this session. Each browser session holds at most one account."""
    response.headers["Cache-Control"] = "no-store"
    root = os.getcwd()
    actor = member_auth.principal(request, root)
    if actor.is_owner:
        if not views.owner_connection():
            return {"accounts": []}
        if not app_staff.owner_proof(request):
            return _error(403, "owner_proof_required", "读取当前账号需要已认证的同源会话")
    profile = await _current_profile(root, request, actor)
    if isinstance(profile, JSONResponse):
        return profile
    user = profile["user"]
    unread = []
    if profile["organizations"]:
        try:
            unread = await asyncio.to_thread(_workspace_unread_counts, root, actor, await _waiting_for(root, actor))
        except (Refused, Damaged, app_notice_inbox.InboxUnavailable, HomeMaintenanceError, OSError):
            # An unavailable badge should not prevent the client from reading the active account.
            pass
    return {"accounts": [{"current": True, "user": {key: user[key] for key in ("id", "name", "email", "image")},
                          "organizations": profile["organizations"], "unread": unread}]}


@router.get("/api/app/me/unread", member=member_auth.ALLOW)
async def workspace_unread(request: Request, response: Response):
    """Aggregate only the unread activity this session can already see."""
    response.headers["Cache-Control"] = "no-store"
    root = os.getcwd()
    who = _who(request, root)
    if who is None:
        return {"organizations": []}
    if who.is_owner and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "读取工作区未读数需要已认证的同源会话")

    try:
        waiting = await _waiting_for(root, who)
        return {"organizations": await asyncio.to_thread(_workspace_unread_counts, root, who, waiting)}
    except Refused:
        return {"organizations": []}
    except (Damaged, app_notice_inbox.InboxUnavailable, HomeMaintenanceError, OSError):
        return _error(409, "unavailable", "暂时无法读取工作区未读数")


@router.patch("/api/app/me", status_code=204, member=member_auth.ALLOW)
async def update_me(body: Dict[str, Any], request: Request):
    """界面语言。只存给调用人自己（所有者或成员各一份），不碰名字、邮箱这些账号资料。"""
    root = os.getcwd()
    account = getattr(request.state, "member_account", None)
    key = views.owner_id(root) if account is None else app_members.member_auth_key(account)
    try:
        await asyncio.to_thread(app_prefs.set_locale, root, key, body)
    except (ValueError, OSError) as error:
        return _error(400, "invalid", str(error))
    return Response(status_code=204)


@router.post("/api/app/me/password", status_code=204, member=member_auth.ALLOW)
async def replace_member_password(body: Dict[str, Any], request: Request):
    from src.workflow.ai_apps.store import Damaged as AiAppsDamaged
    from src.workflow.members.accounts import Damaged, MemberAccounts, ReauthenticationRequired

    root = os.getcwd()
    actor = member_auth.principal(request, root)
    if actor.is_owner:
        if not app_staff.owner_proof(request):
            return _error(403, "forbidden", "更换密码需要已认证的会话")
        return _error(409, "account.password_unsupported", "所有者的邮箱密码由本机所有者认领流程管理")
    account = request.state.member_account
    if set(body) != {"password"}:
        return _error(422, "invalid_password", "只需提供自己的新密码")
    try:
        await asyncio.to_thread(MemberAccounts(root).change_password, account["id"],
                                request.cookies.get(member_auth.MEMBER_COOKIE, ""), body["password"])
    except ReauthenticationRequired:
        return _error(403, "reauth.sign_in", "请用当前密码重新登录")
    except (AiAppsDamaged, Damaged, OSError):
        return _error(503, "unavailable", "暂时改不了密码")
    except ValueError as error:
        return _error(422, "invalid_password", str(error))
    return Response(status_code=204)


# ── 注销自己的账号（主人 2026-11-24 定：成员可以注销自己的；整个家不删）──────────

_DELETION_CODE_SUBJECT = "注销账号的验证码"


_DELETION_CODE_TEXT = "你在注销这个家里的账号，验证码是 {code}，10 分钟内有效。\n不是你在操作的话，改一下密码。"


def _deletion_code_key(account_id: str) -> str:
    return "account-delete:" + account_id


def _owner_cannot_leave(request: Request):
    if not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", _NEEDS_OWNER)
    return _error(409, "sole_owner", "你是这个家唯一的所有者，所有者账号不能注销")


@router.get("/api/app/account/deletion", member=member_auth.ALLOW_DELETING)
async def account_deletion_plan(request: Request):
    root = os.getcwd()
    actor = member_auth.principal(request, root)
    if actor.is_owner and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", _NEEDS_OWNER)
    plan = await _members_call(lambda: app_members.deletion_plan(root, actor))
    if isinstance(plan, JSONResponse):
        return plan
    return JSONResponse(plan, headers={"Cache-Control": "no-store"})


@router.post("/api/app/account/deletion/code", member=member_auth.ALLOW)
async def account_deletion_code(request: Request):
    from src.workflow.members import join_codes

    actor = member_auth.principal(request, os.getcwd())
    if actor.is_owner:
        return _owner_cannot_leave(request)
    if not join_codes.enabled():
        return _error(409, "reauth.no_email", "这个家不发邮件：用你的密码确认")
    email = str(request.state.member_account["email"])
    try:
        wait = await asyncio.to_thread(join_codes.CODES.send_code, _deletion_code_key(request.state.member_account["id"]),
                                       email, _DELETION_CODE_SUBJECT, _DELETION_CODE_TEXT)
    except join_codes.CodeError as error:
        return _reauth_code_error(error)
    except OSError:
        return _error(503, "mail_unavailable", "验证码没有发出去，请稍后再试")
    return JSONResponse({"email": email, "resendIn": wait}, headers={"Cache-Control": "no-store"})


class _DeletionProof(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    code: str | None = Field(default=None, max_length=16)
    password: str | None = Field(default=None, max_length=256)


@router.delete("/api/app/account", status_code=204, member=member_auth.ALLOW)
async def delete_my_account(request: Request, body: _DeletionProof | None = None):
    """成员注销自己的账号：发信开着要邮件验证码，没开要自己的密码。7 天后移出这个家，所有登录现在就结束。"""
    from src.workflow.members import join_codes
    from src.workflow.members.accounts import Damaged, MemberAccounts, ReauthenticationRequired, WrongCredentials

    root = os.getcwd()
    actor = member_auth.principal(request, root)
    if actor.is_owner:
        return _owner_cannot_leave(request)
    account = request.state.member_account
    proof = body or _DeletionProof()
    password = None
    if join_codes.enabled():
        if not proof.code:
            return _error(403, "reauth.code", "先发一封验证码到你的邮箱")
        try:
            join_codes.CODES.check(_deletion_code_key(account["id"]), str(account["email"]), proof.code)
        except join_codes.CodeError as error:
            return _reauth_code_error(error)
    else:
        if not proof.password:
            return _error(403, "reauth.password", "用你的密码确认")
        password = proof.password
    try:
        await asyncio.to_thread(MemberAccounts(root).request_deletion, account["id"],
                                request.cookies.get(member_auth.MEMBER_COOKIE, ""), password=password)
    except WrongCredentials:
        return _error(403, "reauth.password", "密码不对")
    except ReauthenticationRequired:
        return _error(401, "unauthorized", "请重新登录")
    except (Damaged, OSError):
        return _error(503, "unavailable", "暂时注销不了")
    response = Response(status_code=204)
    member_auth.clear_cookie(response)
    return response


@router.delete("/api/app/account/deletion", status_code=204, member=member_auth.ALLOW_DELETING)
async def restore_my_account(request: Request):
    from src.workflow.members.accounts import Damaged, MemberAccounts, NotRestorable, ReauthenticationRequired

    root = os.getcwd()
    actor = member_auth.principal(request, root)
    if actor.is_owner:
        if not app_staff.owner_proof(request):
            return _error(403, "owner_proof_required", _NEEDS_OWNER)
        return Response(status_code=204)               # 所有者账号不会注销：没有要恢复的
    try:
        await asyncio.to_thread(MemberAccounts(root).restore, request.state.member_account["id"],
                                request.cookies.get(member_auth.MEMBER_COOKIE, ""))
    except NotRestorable:
        return _error(409, "account.not_restorable", "注销已经到期，账号回不来了")
    except ReauthenticationRequired:
        return _error(401, "unauthorized", "请重新登录")
    except (Damaged, OSError):
        return _error(503, "unavailable", "暂时恢复不了")
    return Response(status_code=204)


@router.put("/api/app/me/work-area", status_code=204, member=member_auth.ALLOW)
async def set_work_area(body: Dict[str, Any], request: Request):
    root = os.getcwd()
    actor = member_auth.principal(request, root)
    if actor.is_owner:
        if not app_staff.owner_proof(request):
            return _error(403, "forbidden", "保存工作领域需要已认证的所有者会话")
        key = actor.id
    else:
        key = app_members.member_auth_key(request.state.member_account)
    try:
        await asyncio.to_thread(app_prefs.set_work_area, root, key, body)
    except ValueError as error:
        return _error(400, "invalid", str(error))
    except OSError:
        return _error(503, "unavailable", "暂时无法保存工作领域")
    return Response(status_code=204)


@router.get("/api/app/models", member=member_auth.empty({'defaultModel': '', 'models': []}))
async def models():
    """List the workspace's available endpoint models without returning credentials."""
    from src.web import app_credentials
    return await asyncio.to_thread(app_credentials.models, os.getcwd())


@router.get(_ORG, member=member_auth.ALLOW)
async def workspace_details(org_id: str, request: Request, response: Response):
    """Return the caller's workspace summary and show its context to the owner."""
    from src.memory.assistant_profile import load_home_context

    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if who.is_owner and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "读取空间详情需要已认证的同源会话")
    profile = await _current_profile(root, request, who)
    if isinstance(profile, JSONResponse):
        return profile
    summary = next((org for org in profile["organizations"] if org["id"] == org_id), None)
    if summary is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    result = dict(summary)
    if who.is_owner:
        result["context"] = await asyncio.to_thread(load_home_context, root)
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get(_ORG + "/overview", member=member_auth.ALLOW)
async def overview(org_id: str, request: Request):
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    # 侧栏「审批」角标和顶部数量按此刻真的在等这个人的算：审批与「等你处理」读同一份，
    # 改进建议只有所有者能决定。读不出来时照旧报 0，不挡概览。
    approvals = await _waiting_for(root, who)
    if who.is_owner:
        from src.web import app_proposals
        try:
            proposals = len(await asyncio.to_thread(app_proposals.waiting_items, root, who))
        except (ValueError, OSError):
            proposals = 0
        return {**views.overview(root), "approvalsWaitingForMe": len(approvals), "proposalsWaitingForMe": proposals}
    sees_all = _member_may(request, root, who, "roles.view_all")
    result = await _members_call(lambda: app_members.member_overview(root, who, sees_all=sees_all))
    return {**result, "approvalsWaitingForMe": len(approvals)} if isinstance(result, dict) else result


@router.get(_ORG + "/settings", member=member_auth.ALLOW)
async def settings(org_id: str, request: Request, response: Response):
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    settings = views.settings(root)
    if not who.is_owner and not settings["shareChannelContext"]:
        settings["context"] = ""
    response.headers["Cache-Control"] = "no-store"
    return settings


_STORAGE = _ORG + "/storage"


def _storage_admin(org_id: str, request: Request):
    """存储设置要有「修改空间设置」（ADR-039）；所有者照旧要主人证明。"""
    if _manager(request, _pkg()._root(org_id), "space.edit_settings") is None:
        return _error(403, "owner_proof_required", "读取或管理存储要有「修改空间设置」权限（所有者要已认证的会话）")
    return None


@router.get(_STORAGE, member=member_auth.ALLOW)
async def storage_status(org_id: str, request: Request):
    if (refused := _storage_admin(org_id, request)) is not None:
        return refused
    # ArtifactStore writes to the server's disk. The client calls that option "agentes".
    return JSONResponse({
        "kind": "agentes",
        "platform": {"kind": "disk", "folder": None},
        "s3": None,
        "migration": None,
    }, headers={"Cache-Control": "no-store"})


_RUN_FIELDS = ("ok", "at", "lastOk", "failures", "error")


def _offsite_view(state: Dict[str, Any]) -> Dict[str, Any]:
    """异地备份状态给 Desktop 看的那部分：开没开、存到哪、上次备份和演练。不给对象名、摘要和任何密钥。"""
    config = state["settings"]
    backup = state.get("backup") or None
    drill = state.get("drill") or None
    return {
        "state": config["state"], "paused": config["paused"], "problem": config["problem"],
        "keep": config["keep"], "hour": config["hour"],
        "store": {"endpoint": config["endpoint"], "bucket": config["bucket"], "prefix": config["prefix"]},
        "backup": backup and {**{key: backup.get(key) for key in _RUN_FIELDS}, "bytes": backup.get("bytes")},
        "drill": drill and {**{key: drill.get(key) for key in _RUN_FIELDS}, "copies": drill.get("copies")},
        "running": bool(state.get("running")),
        "fullDrillRemindedAt": state.get("fullDrillRemindedAt"),
    }


@router.get(_ORG + "/backup/offsite", member=member_auth.ALLOW)
async def offsite_backup_status(org_id: str, request: Request):
    """异地备份的状态（docs/OFFSITE_BACKUP.md）。只给所有者看（要所有者证明，经手机桥不给）：备份是整个家的，
    存储地址也是服务器的配置。Desktop 只看不改，开关和密钥在服务器的环境文件里。"""
    from src.workflow import offsite_backup
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if not who.is_owner or _via_bridge(request):
        return _error(403, "forbidden", "异地备份只有所有者能看")
    if not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "查看异地备份需要已认证的所有者")
    state = await asyncio.to_thread(offsite_backup.status, root)
    return JSONResponse(_offsite_view(state), headers={"Cache-Control": "no-store"})


def _secrets_owner(org_id: str, request: Request, what: str):
    """凭据加密的接口只给所有者（要所有者证明，经手机桥不给）：钥匙和凭据都是整个家的。返回家目录或拒绝。"""
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if not who.is_owner or _via_bridge(request):
        return _error(403, "forbidden", f"{what}只有所有者能做")
    if not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", f"{what}需要已认证的所有者")
    return root


def _secrets_view(root: str) -> Dict[str, Any]:
    """凭据加密给 Desktop 看的：开没开、钥匙在哪（文件路径；宿主直接交的不给位置）、哪些读不出来。不给钥匙。"""
    from src.utils import secret_box
    state = secret_box.status(root)
    return {"state": state["state"], "problem": state["problem"], "keyFile": state["keyFile"] or None,
            "files": state["files"], "unreadable": secret_box.unreadable(root)}


@router.get(_ORG + "/secrets", member=member_auth.ALLOW)
async def credential_encryption_status(org_id: str, request: Request):
    """凭据加密的状态（docs/CREDENTIAL_ENCRYPTION.md）：主密钥在不在、对不对，哪些凭据读不出来。"""
    root = _secrets_owner(org_id, request, "查看凭据加密")
    if isinstance(root, Response):
        return root
    return JSONResponse(await asyncio.to_thread(_secrets_view, root), headers={"Cache-Control": "no-store"})


@router.post(_ORG + "/secrets/set-aside", member=member_auth.ALLOW)
async def set_aside_unreadable_credentials(org_id: str, request: Request):
    """主密钥找不回来时，把现在解不开的凭据挪开（原样保留在 .vortoone/unreadable-credentials/，不删），
    好重新填。没有读不出来的就什么也不做（409）。记一笔团队审计（只记挪了哪几份，不记内容）。"""
    from src.gateway.audit import append_audit
    from src.utils import secret_box
    root = _secrets_owner(org_id, request, "挪开读不出来的凭据")
    if isinstance(root, Response):
        return root

    def run():
        if not secret_box.unreadable(root):
            return None
        result = secret_box.set_aside(root)
        if result["setAside"]:
            append_audit(root, {"category": "event", "event": ADMIN_AUDIT_EVENT, "session": "app", "data": {
                "actor": views.owner_id(root), "byMember": False, "item": "credentials",
                "action": "credentials.set_aside", "files": result["setAside"]}}, durable=True)
        return result
    try:
        result = await asyncio.to_thread(run)
    except OSError:
        return _error(409, "unavailable", "没挪成，稍后再试")
    if result is None:
        return _error(409, "nothing_to_set_aside", "没有读不出来的凭据")
    if not result["setAside"]:
        return _error(409, "key_file_broken", result["problem"] or "主密钥文件本身坏了：先修好或拿掉它")
    view = await asyncio.to_thread(_secrets_view, root)
    return JSONResponse({**view, "setAside": result["setAside"]}, headers={"Cache-Control": "no-store"})


# 空间设置里有对应能力的：名字、个人或团队模式、默认时区（例行工作用的那个）、
# 背景信息（进所有 agent 的系统提示，下一个会话起生效）、
# GIF 开关和分级（团队频道里的 GIF）、语音消息开关。其余开关（团队巡视……）没有对应能力，改了也不会生效，
# 所以拒绝而不是假装存下。
_SETTINGS_WRITABLE = {"name", "mode", "timezone", "context", "shareChannelContext"}


_HOME_SWITCHES = {"gifs", "gifRating", "voiceMessages"}
# 只有所有者能改的空间设置（ADR-039 第 2 步 1c）：背景信息进每个 agent 的系统提示，包括所有者自己那个能跑命令、
# 写文件的助理，成员写进去就绕过了污点追踪；向频道共享会把它摆到频道里；个人 / 团队模式关系到整个空间。
# 持有「修改空间设置」的成员只能改名字、时区和这几个开关。
_OWNER_SETTINGS = {"context", "shareChannelContext", "mode"}


def _write_settings(root: str, body: Dict[str, Any], *, owner: bool = True) -> Dict[str, Any]:
    from src.memory import assistant_profile
    from src.workflow import desktop_setup
    from src.workflow.staff.routines import Routines
    current = views.settings(root)
    if not owner:
        kept = sorted(key for key in _OWNER_SETTINGS if key in body and current.get(key, object()) != body[key])
        if kept:
            raise PermissionError(f"这些设置只有所有者能改：{kept}")
    unsupported = sorted(key for key, value in body.items()
                         if key not in _SETTINGS_WRITABLE | _HOME_SWITCHES and current.get(key, object()) != value)
    if unsupported:
        raise ValueError(f"这些设置这里还不能改：{unsupported}")
    switches = {key: body[key] for key in _HOME_SWITCHES if key in body}
    app_prefs.check_home_settings(switches)
    mode = body.get("mode")
    if "mode" in body and mode not in ("personal", "team"):
        raise ValueError("请选择个人或团队工作区")
    changed_mode = mode if mode != current["mode"] else None
    share = body.get("shareChannelContext")
    if "shareChannelContext" in body and type(share) is not bool:
        raise ValueError("请选择是否向频道共享背景")
    if share and (mode or current["mode"]) != "team":
        raise ValueError("只有团队工作区可以向频道共享背景")
    if changed_mode is not None:
        setup = desktop_setup.read(root)
        if setup is not None and setup["step"] != "done":
            raise ValueError("请先完成工作区设置")
    name = None
    if "name" in body:
        raw_name = body["name"]
        if not isinstance(raw_name, str) or not (name := " ".join(raw_name.split())):
            raise ValueError("名字不能为空")
        limit = desktop_setup.MAX_NAME if desktop_setup.read(root) is not None else assistant_profile.MAX_NAME
        if len(name) > limit:
            raise ValueError(f"名字最多 {limit} 个字")
    if "context" in body and (not isinstance(body["context"], str)
                              or len(body["context"].strip()) > assistant_profile.MAX_CONTEXT):
        raise ValueError(f"背景信息最多 {assistant_profile.MAX_CONTEXT} 个字")
    if "timezone" in body and body["timezone"] != current["timezone"]:
        zone = body["timezone"]
        if not isinstance(zone, str) or not zone:
            raise ValueError("时区不能为空")
        registry = Routines(root)
        registry.configure_timezone(zone, registry.read()["revision"])     # 时区名不对由登记处拒绝
    if changed_mode == "personal" or share is False:
        assistant_profile.save_agent_settings(root, share_channel_context=False)
    if name is not None or changed_mode is not None:
        saved = desktop_setup.update_workspace_identity(root, name=name, mode=changed_mode)
        if not saved and name is not None:
            assistant_profile.save_profile(root, name=name)
    if "context" in body and body["context"] != current["context"]:
        assistant_profile.save_home_context(root, body["context"])
    if share:
        assistant_profile.save_agent_settings(root, share_channel_context=True)
    if switches:
        app_prefs.set_home_settings(root, switches)
    return views.settings(root)


async def _patch_settings(org_id: str, body: Dict[str, Any], request: Request):
    from src.utils.home_maintenance import HomeMaintenanceError
    root = _pkg()._root(org_id)
    who = _who(request, root)
    owner = who is not None and who.is_owner
    if who is None or not (owner or _member_may(request, root, who, "space.edit_settings")):
        return _error(403, "forbidden", "改空间设置要有「修改空间设置」权限")
    if not views.owner_connection():
        return _error(403, "forbidden", "改空间设置需要已认证的主人连接")
    try:
        return await asyncio.to_thread(_write_settings, root, body, owner=owner)
    except PermissionError as error:
        return _error(403, "settings.owner_only", str(error))
    except HomeMaintenanceError:
        return _error(409, "settings_busy", "工作区设置正在保存，请重试")
    except (ValueError, OSError) as error:
        return _error(400, "invalid", str(error))


@router.patch(_ORG + "/settings", member=member_auth.ALLOW,
              route_class_override=_admin("space.edit_settings", "organization.updated"))
async def update_settings(org_id: str, body: Dict[str, Any], request: Request):
    return await _patch_settings(org_id, body, request)


@router.patch(_ORG, status_code=204, member=member_auth.ALLOW,
              route_class_override=_admin("space.edit_settings", "organization.updated"))
async def update_home(org_id: str, body: Dict[str, Any], request: Request):
    """界面「改空间名字与背景」的旧写法，和 PATCH …/settings 同一套规矩。"""
    result = await _patch_settings(org_id, body, request)
    return result if isinstance(result, JSONResponse) else Response(status_code=204)


async def _change_workspace_logo(org_id: str, request: Request, *, remove: bool = False):
    from src.utils.home_maintenance import HomeMaintenanceError

    root = _pkg()._root(org_id)
    if _manager(request, root, "space.edit_settings") is None or not views.owner_connection():
        return _error(403, "owner_proof_required", "更新工作区 Logo 要有「修改空间设置」权限（所有者要同源会话）")
    try:
        if remove:
            await asyncio.to_thread(app_org_logo.remove_logo, root)
            return Response(status_code=204)
        if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
            return _error(415, "logo.invalid", "工作区 Logo 只接受 JSON 请求")
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > app_org_logo.MAX_REQUEST_BYTES:
                return _error(413, "logo.too_large", "工作区 Logo 请求过大")
            raw.extend(chunk)
        try:
            body = json.loads(raw)
        except (ValueError, RecursionError):
            return _error(400, "logo.invalid", "工作区 Logo 请求格式无效")
        logo = await asyncio.to_thread(app_org_logo.set_logo, root, body)
        return JSONResponse({"logo": logo}, headers={"Cache-Control": "no-store"})
    except app_org_logo.LogoTooLarge as error:
        return _error(413, "logo.too_large", str(error))
    except app_org_logo.InvalidLogo as error:
        return _error(400, "logo.invalid", str(error))
    except (HomeMaintenanceError, OSError):
        return _error(409, "logo.unavailable", "无法保存或删除工作区 Logo")


@router.put(_ORG + "/logo", member=member_auth.ALLOW,
              route_class_override=_admin("space.edit_settings", "organization.updated"))
async def set_workspace_logo(org_id: str, request: Request):
    return await _change_workspace_logo(org_id, request)


@router.delete(_ORG + "/logo", status_code=204, member=member_auth.ALLOW,
              route_class_override=_admin("space.edit_settings", "organization.updated"))
async def delete_workspace_logo(org_id: str, request: Request):
    return await _change_workspace_logo(org_id, request, remove=True)


@router.get(_ORG + "/members", member=member_auth.ALLOW)
async def members(org_id: str, request: Request):
    root = _pkg()._root(org_id)
    if not member_auth.principal(request, root).is_owner and not member_auth.member_id(request.state.member_account):
        return _error(403, "forbidden", "还不是这个空间的成员")
    return await _members_call(lambda: {"members": app_members.members(root)})


@router.get(_ORG + "/people", member=member_auth.ALLOW)
async def people(org_id: str, request: Request, response: Response):
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    response.headers["Cache-Control"] = "no-store"
    return await _members_call(lambda: {"people": app_members.people(root, who)})


_AVATAR_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def _avatar_error(status: int, code: str, message: str) -> JSONResponse:
    result = _error(status, code, message)
    result.headers.update(_AVATAR_HEADERS)
    return result


def _avatar_actor(request: Request, root: str):
    who = _who(request, root)
    return who if who and (not who.is_owner or app_staff.owner_proof(request)) else None


async def _avatar_body(request: Request):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise ValueError("头像上传需要 JSON 正文")
    limit = app_profile_avatar.MAX_REQUEST_BYTES
    try:
        declared = int(request.headers.get("content-length", "0"))
    except ValueError as error:
        raise ValueError("头像正文长度无效") from error
    if declared < 0:
        raise ValueError("头像正文长度无效")
    if declared > limit:
        raise app_profile_avatar.AvatarTooLarge("头像最大 768 KiB")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > limit:
            raise app_profile_avatar.AvatarTooLarge("头像最大 768 KiB")
        raw.extend(chunk)
    try:
        return json.loads(raw)
    except (ValueError, RecursionError) as error:
        raise ValueError("头像 JSON 无效") from error


@router.put(_ORG + "/me/avatar", member=member_auth.ALLOW)
async def set_person_avatar(org_id: str, request: Request, response: Response):
    from src.utils.home_maintenance import HomeMaintenanceError

    root = _pkg()._root(org_id)
    who = _avatar_actor(request, root)
    if who is None:
        return _avatar_error(403, "forbidden", "更改头像需要已认证的空间成员")
    try:
        body = await _avatar_body(request)
        avatar_url = await asyncio.to_thread(app_profile_avatar.set_avatar, root, org_id, who.id, body)
    except app_profile_avatar.AvatarTooLarge as error:
        return _avatar_error(413, "avatar_too_large", str(error))
    except ValueError as error:
        return _avatar_error(400, "invalid", str(error))
    except (OSError, HomeMaintenanceError):
        return _avatar_error(409, "unavailable", "无法保存头像")
    response.headers.update(_AVATAR_HEADERS)
    return {"avatarUrl": avatar_url}


@router.delete(_ORG + "/me/avatar", status_code=204, member=member_auth.ALLOW)
async def delete_person_avatar(org_id: str, request: Request):
    from src.utils.home_maintenance import HomeMaintenanceError

    root = _pkg()._root(org_id)
    who = _avatar_actor(request, root)
    if who is None:
        return _avatar_error(403, "forbidden", "更改头像需要已认证的空间成员")
    try:
        await asyncio.to_thread(app_profile_avatar.remove_avatar, root, who.id)
    except (OSError, HomeMaintenanceError):
        return _avatar_error(409, "unavailable", "无法删除头像")
    return Response(status_code=204, headers=_AVATAR_HEADERS)


@router.get(_ORG + "/people/{person_id}/avatar", member=member_auth.ALLOW)
async def person_avatar(org_id: str, person_id: str, request: Request, v: str = Query("", max_length=24)):
    from src.workflow.members.registry import Damaged, Missing

    root = _pkg()._root(org_id)
    if _avatar_actor(request, root) is None:
        return _avatar_error(403, "forbidden", "读取头像需要已认证的空间成员")
    try:
        if person_id != views.owner_id(root):
            await asyncio.to_thread(MemberRegistry(root).standing, person_id)
        content_type, data = await asyncio.to_thread(app_profile_avatar.media, root, person_id, v)
    except (Missing, FileNotFoundError):
        return _avatar_error(404, "not_found", "没有这个头像")
    except (Damaged, OSError, ValueError):
        return _avatar_error(409, "unavailable", "无法读取头像")
    headers = {**_AVATAR_HEADERS, "Cross-Origin-Resource-Policy": "same-origin"}
    return Response(data, media_type=content_type, headers=headers)


@router.put(_ORG + "/me/status", member=member_auth.ALLOW)
async def set_person_status(org_id: str, body: Dict[str, Any], request: Request, response: Response):
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if who.is_owner and views.owner_connection() and not app_staff.owner_proof(request):
        return _error(403, "forbidden", "需要所有者证明")
    response.headers["Cache-Control"] = "no-store"
    return await _members_call(lambda: app_members.set_person_status(root, who, body))


@router.patch(_ORG + "/me", member=member_auth.ALLOW)
async def update_person_profile(org_id: str, body: Dict[str, Any], request: Request, response: Response):
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if who.is_owner and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "保存个人资料需要已认证的同源会话")
    response.headers["Cache-Control"] = "no-store"
    return await _members_call(lambda: app_members.update_person_profile(root, who, body))


@router.get(_ORG + "/roles", member=member_auth.ALLOW)
async def roles(org_id: str, request: Request):
    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    if not who.is_owner and not member_auth.member_id(request.state.member_account):
        return _error(403, "forbidden", "还不是这个空间的成员")
    return await _members_call(lambda: app_members.roles(root, who))


@router.post(_ORG + "/roles", member=member_auth.ALLOW,
              route_class_override=_admin("space.manage_posts", "role.created"))
async def create_role(org_id: str, body: Dict[str, Any], request: Request):
    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    return await _members_call(lambda: {"id": app_members.create_role(root, who, body)}, write=True)


class _PermissionRowHolder(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(min_length=1, max_length=128)
    level: int


class _PermissionRow(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    everyone: int
    roles: List[_PermissionRowHolder] = Field(max_length=MAX_GROUPS)


@router.put(_ORG + "/permissions/{row}", member=member_auth.ALLOW,
              route_class_override=_admin("space.manage_posts", "role.permission_set"))
async def set_role_permission_row(org_id: str, row: str, body: _PermissionRow, request: Request,
                                  response: Response):
    root = _pkg()._root(org_id)
    who = _manager(request, root, "space.manage_posts")
    response.headers["Cache-Control"] = "no-store"
    if who is None:
        result = _error(403, "owner_proof_required", "批量改身份组权限需要「管理身份组」权限（所有者要已认证的会话）")
    else:
        result = await _members_call(lambda: app_members.set_role_row(
            root, who, row, body.everyone, [(holder.id, holder.level) for holder in body.roles]), write=True)
    if isinstance(result, JSONResponse):
        result.headers["Cache-Control"] = "no-store"
    return result


# 先于 /roles/{role_id} 登记：否则 "order" 会被当成一个身份组的 id
@router.put(_ORG + "/roles/order", status_code=204, member=member_auth.ALLOW,
              route_class_override=_admin("space.manage_posts", "role.moved"))
async def reorder_roles(org_id: str, body: Dict[str, Any], request: Request):
    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    result = await _members_call(lambda: app_members.reorder_roles(root, who, body.get("ids")), write=True)
    return result if isinstance(result, JSONResponse) else Response(status_code=204)


@router.patch(_ORG + "/roles/{role_id}", status_code=204, member=member_auth.ALLOW,
              route_class_override=_admin("space.manage_posts", "role.updated"))
async def change_role(org_id: str, role_id: str, body: Dict[str, Any], request: Request):
    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    result = await _members_call(lambda: app_members.change_role(root, who, role_id, body), write=True)
    return result if isinstance(result, JSONResponse) else Response(status_code=204)


@router.delete(_ORG + "/roles/{role_id}", status_code=204, member=member_auth.ALLOW,
              route_class_override=_admin("space.manage_posts", "role.deleted"))
async def delete_role(org_id: str, role_id: str, request: Request):
    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    result = await _members_call(lambda: app_members.delete_role(root, who, role_id), write=True)
    return result if isinstance(result, JSONResponse) else Response(status_code=204)


class _RoleMembersPreview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    userIds: List[str] = Field(max_length=MAX_MEMBERS)


@router.post(_ORG + "/roles/{role_id}/members/preview", member=member_auth.ALLOW)
async def preview_role_members(org_id: str, role_id: str, body: _RoleMembersPreview, request: Request,
                               response: Response):
    root = _pkg()._root(org_id)
    who = _manager(request, root, "space.manage_members")
    response.headers["Cache-Control"] = "no-store"
    if who is None:
        result = _error(403, "forbidden", "预查授予身份组需要「管理成员」权限（所有者要已认证的连接）")
    else:
        result = await _members_call(lambda: app_members.role_mail_loss(root, who, role_id, body.userIds))
    if isinstance(result, JSONResponse):
        result.headers["Cache-Control"] = "no-store"
    return result


@router.put(_ORG + "/members/{user_id}/roles", member=member_auth.ALLOW,
              route_class_override=_admin("space.manage_members", "member.role_changed"))
async def set_member_roles(org_id: str, user_id: str, body: Dict[str, Any], request: Request):
    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    return await _members_call(
        lambda: {"roleIds": app_members.set_member_roles(root, who, user_id, body.get("roleIds"))}, write=True)


@router.get(_ORG + "/members/{user_id}/removal", member=member_auth.ALLOW)
async def member_removal_preview(org_id: str, user_id: str, request: Request, response: Response, heir: str = ""):
    """移除前的预览；带上 heir（接手人的 userId）再算交给他会交多少（docs/DEPARTURE_HANDOVER.md）。"""
    root = _pkg()._root(org_id)
    who = _manager(request, root, "space.manage_members")
    response.headers["Cache-Control"] = "no-store"
    if who is None:
        result = _error(403, "forbidden", "移除成员预览需要「管理成员」权限（所有者要已认证的连接）")
    else:
        result = await _members_call(lambda: app_members.removal_preview(root, who, user_id, heir))
    if isinstance(result, JSONResponse):
        result.headers["Cache-Control"] = "no-store"
    return result


@router.delete(_ORG + "/members/{user_id}", status_code=204, member=member_auth.ALLOW,
              route_class_override=_admin("space.manage_members", "member.removed"))
async def remove_member(org_id: str, user_id: str, request: Request, heir: str = "", drive: bool = False):
    """移出成员。带上 heir 就先把他手上团队的事交给接手人（docs/DEPARTURE_HANDOVER.md），回交接结果；
    再带上 drive 就把他云盘里现有的文件也交过去。"""
    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    if (refused := _member_reauth_refusal(request, root, "移除成员")) is not None:
        return refused
    result = await _members_call(lambda: app_members.remove_member(root, who, user_id, heir, drive), write=True)
    if isinstance(result, JSONResponse):
        return result
    return JSONResponse({"handover": result}) if result is not None else Response(status_code=204)


@router.get(_ORG + "/invitations", member=member_auth.ALLOW)
async def invitations(org_id: str, request: Request):
    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    return await _members_call(lambda: {"invitations": app_members.invitations(root, who)})


@router.post(_ORG + "/invitations", member=member_auth.ALLOW,
              route_class_override=_admin("space.invite", "invitation.sent"))
async def invite(org_id: str, body: Dict[str, Any], request: Request):
    root = _pkg()._root(org_id)
    who, origin = member_auth.principal(request, root), _invitation_origin(request)
    result = await _members_call(lambda: app_members.invite(root, who, body, origin), write=True)
    if isinstance(result, dict):
        from src.gateway.platform_client import enrich_invitation_with_platform

        result = await enrich_invitation_with_platform(root, result, email=str(body.get("email") or ""))
    return result


@router.delete(_ORG + "/invitations/{invitation_id}", status_code=204, member=member_auth.ALLOW,
              route_class_override=_admin("space.invite", "invitation.revoked"))
async def revoke_invitation(org_id: str, invitation_id: str, request: Request):
    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    result = await _members_call(lambda: app_members.revoke_invitation(root, who, invitation_id), write=True)
    return result if isinstance(result, JSONResponse) else Response(status_code=204)


@router.get(_ORG + "/invitations/all", member=member_auth.ALLOW)
async def all_invitations(org_id: str, request: Request):
    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    proven = who.is_member or (who.is_owner and app_staff.owner_proof(request))
    return await _members_call(lambda: {"invitations": app_members.all_invitations(root, who, proven=proven)})


@router.post(_ORG + "/invitations/batch", member=member_auth.ALLOW,
              route_class_override=_admin("space.invite", "invitation.sent"))
async def invite_many(org_id: str, body: Dict[str, Any], request: Request):
    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    result = await _members_call(
        lambda: {"results": app_members.invite_many(root, who, body, _invitation_origin(request))},
        write=True,
    )
    if isinstance(result, dict) and isinstance(result.get("results"), list):
        from src.gateway.platform_client import enrich_invitation_with_platform, platform_client_from_root

        if platform_client_from_root(root) is not None:
            enriched = []
            for item in result["results"]:
                if isinstance(item, dict) and "/invite/" in str(item.get("url") or ""):
                    enriched.append(
                        await enrich_invitation_with_platform(root, item, email=str(item.get("email") or ""))
                    )
                else:
                    enriched.append(item)
            result = {**result, "results": enriched}
    return result


@router.patch(_ORG + "/invitations/{invitation_id}", member=member_auth.ALLOW,
              route_class_override=_admin("space.invite", "invitation.updated"))
async def update_invitation(org_id: str, invitation_id: str, body: Dict[str, Any], request: Request):
    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    return await _members_call(lambda: app_members.update_invitation(root, who, invitation_id, body), write=True)


@router.post(_ORG + "/invitations/{invitation_id}/resend", member=member_auth.ALLOW,
              route_class_override=_admin("space.invite", "invitation.resent"))
async def resend_invitation(org_id: str, invitation_id: str, body: Dict[str, Any], request: Request,
                            response: Response):
    """更换有效邮箱邀请的单次链接，由操作的人复制转交。要有「邀请」，具体哪份能换由登记处核对。"""
    root = _pkg()._root(org_id)
    who = _manager(request, root, "space.invite")
    response.headers["Cache-Control"] = "no-store"
    if who is None:
        result = _error(403, "forbidden", "更换邮箱邀请链接要有「邀请成员」权限（所有者要已认证的连接）")
    elif body:
        result = _error(400, "invalid", "换链只接受空 JSON 对象")
    elif not (origin := _shareable_invitation_origin(_invitation_origin(request))):
        # 换链会立即撤销旧令牌，必须先确认新地址能交给其他设备。
        result = _error(409, "invite_origin_required", "请先配置对方可访问的工作空间地址，原邀请链接仍然有效")
    else:
        result = await _members_call(
            lambda: app_members.resend_invitation(root, who, invitation_id, origin), write=True)
        if isinstance(result, dict):
            from src.gateway.platform_client import enrich_invitation_with_platform

            result = await enrich_invitation_with_platform(root, result)
    if isinstance(result, JSONResponse):
        result.headers["Cache-Control"] = "no-store"
    return result


async def _manages_member(root: str, who, member_id: str):
    """对这位成员能不能动手：所有者，或持有「管理成员」且排在他之前（登记处按先后核对）。"""
    from src.workflow.members.registry import Damaged, Missing
    try:
        if await asyncio.to_thread(MemberRegistry(root).manages, who, member_id):
            return None
    except Missing:
        return _error(404, "not_found", "没有这个成员")
    except (Damaged, OSError):
        return _error(409, "unavailable", "成员登记读不出来，需要先修复")
    return _error(403, "forbidden", "不能管这位成员：他的身份组要排在你之后")


_JOIN_REQUESTS = _ORG + "/join-requests"


async def _join_suggestion_call(org_id: str, request: Request, response: Response, action, *,
                                review: bool, write: bool = False, empty: bool = False):
    """review：处理申请（所有者或「管理成员」，ADR-039）；否则是成员自己提、看、撤回推荐。"""
    from src.workflow.members.registry import JoinSuggestionConflict

    root = _pkg()._root(org_id)
    who = _manager(request, root, "space.manage_members") if review else _who(request, root)
    response.headers["Cache-Control"] = "no-store"
    if who is None or (not review and who.is_owner):
        result = _error(403, "forbidden", "处理加入申请要有「管理成员」权限（所有者要已认证的连接）" if review
                        else "此操作需要已加入空间的成员")
    else:
        try:
            result = await _members_call(lambda: action(root, who), write=write)
        except JoinSuggestionConflict as error:
            status = 400 if error.code == "join.invalid_email" else 409
            result = _error(status, error.code, str(error))
    if empty and result is None:
        result = Response(status_code=204)
    if isinstance(result, Response):
        result.headers["Cache-Control"] = "no-store"
    return result


@router.get(_JOIN_REQUESTS, member=member_auth.ALLOW)
async def list_join_suggestions(org_id: str, request: Request, response: Response):
    """所有者的加入申请：成员的推荐，加上凭邀请链接来的申请（主人 2026-11-23 定）。"""
    from src.workflow.members.invite_links import links_for
    return await _join_suggestion_call(org_id, request, response, review=True, action=lambda root, who: {
        "requests": app_members.join_suggestions(root, who, everyone=True) + links_for(root).inbox(who)})


@router.get(_JOIN_REQUESTS + "/mine", member=member_auth.ALLOW)
async def my_join_suggestions(org_id: str, request: Request, response: Response):
    return await _join_suggestion_call(org_id, request, response, review=False, action=lambda root, who: {
        "suggestions": app_members.join_suggestions(root, who)})


@router.post(_JOIN_REQUESTS + "/suggest", member=member_auth.ALLOW)
async def suggest_join(org_id: str, body: Dict[str, Any], request: Request, response: Response):
    return await _join_suggestion_call(org_id, request, response, review=False, write=True,
                                       action=lambda root, who: app_members.suggest_join(root, who, body))


@router.delete(_JOIN_REQUESTS + "/{suggestion_id}", status_code=204, member=member_auth.ALLOW)
async def cancel_join_suggestion(org_id: str, suggestion_id: str, request: Request, response: Response):
    from src.workflow.members.registry import MemberRegistry

    return await _join_suggestion_call(org_id, request, response, review=False, write=True, empty=True,
                                       action=lambda root, who: MemberRegistry(root).close_join_suggestion(
                                           who, suggestion_id))


@router.post(_JOIN_REQUESTS + "/{suggestion_id}/approve", member=member_auth.ALLOW,
              route_class_override=_admin("space.manage_members", "invitation.sent"))
async def approve_join_suggestion(org_id: str, suggestion_id: str, body: Dict[str, Any],
                                  request: Request, response: Response):
    from src.workflow.members.invite_links import links_for
    links = links_for(_pkg()._root(org_id))
    if links.is_request(suggestion_id):             # 凭邀请链接来的：按链接给的身份组批准
        if body:
            return _error(400, "invalid", "凭邀请链接的申请按链接给的身份组批准，这里不另选")
        return await _join_suggestion_call(org_id, request, response, review=True, write=True,
                                           action=lambda root, who: links.approve(who, suggestion_id,
                                                                                  _invitation_origin(request)))
    return await _join_suggestion_call(org_id, request, response, review=True, write=True,
                                       action=lambda root, who: app_members.approve_join_suggestion(
                                           root, who, suggestion_id, body, _invitation_origin(request)))


@router.post(_JOIN_REQUESTS + "/{suggestion_id}/deny", status_code=204, member=member_auth.ALLOW,
              route_class_override=_admin("space.manage_members", "invitation.declined"))
async def deny_join_suggestion(org_id: str, suggestion_id: str, body: Dict[str, Any], request: Request,
                               response: Response):
    from src.workflow.members.invite_links import links_for
    links = links_for(_pkg()._root(org_id))
    if links.is_request(suggestion_id):
        if set(body) - {"reason"} or (body.get("reason") or "").strip():
            return _error(400, "invalid", "这里发不了文字理由给对方，请清空理由后拒绝")
        return await _join_suggestion_call(org_id, request, response, review=True, write=True, empty=True,
                                           action=lambda root, who: links.deny(who, suggestion_id))
    return await _join_suggestion_call(org_id, request, response, review=True, write=True, empty=True,
                                       action=lambda root, who: app_members.deny_join_suggestion(
                                           root, who, suggestion_id, body))


@router.patch(_ORG + "/members/{user_id}", status_code=204)
async def change_member_role(org_id: str, user_id: str, body: Dict[str, Any], request: Request):
    """这里的成员不分「管理员 / 普通成员」两档：权限按身份组给（PUT …/members/{id}/roles）。
    只接受「成员」这一档（不变），其它的如实拒绝，不悄悄换成身份组。"""
    root = _pkg()._root(org_id)
    if body != {"role": "member"}:
        return _error(400, "unsupported", "成员的权限按身份组给，请在成员资料里改身份组")
    if user_id not in {row["userId"] for row in app_members.members(root)} or user_id == views.owner_id(root):
        return _error(404, "not_found", "没有这个成员")
    return Response(status_code=204)


@router.post(_ORG + "/members/{user_id}/password-link", member=member_auth.ALLOW,
              route_class_override=_admin("space.manage_members", "member.password_link"))
async def password_link(org_id: str, user_id: str, request: Request):
    root = _pkg()._root(org_id)
    who, origin = member_auth.principal(request, root), _origin(request)
    return await _members_call(lambda: app_members.password_link(root, who, user_id, origin), write=True)


@router.get("/api/app/invitations/{token}")
async def invitation_preview(token: str, request: Request, response: Response, receipt: str = ""):
    from src.workflow.members.invite_links import links_for
    root = os.getcwd()

    def read():
        name, mode = views.workspace_identity(root)
        preview = app_members.invitation_preview(root, token)
        if preview is None:
            preview = links_for(root).preview(token, name,
                                              account=member_auth.account(request) if receipt == "1" else None,
                                              org_id=views.home_id(root))
        if preview is not None and "mode" in preview:
            preview["mode"] = mode or "personal"
        return preview

    if receipt == "1":
        response.headers["Cache-Control"] = "private, no-store"
    result = await _members_call(read)
    return result if result is not None else _error(404, "not_found", "邀请不存在或已失效")


# ── 邀请链接（主人 2026-11-23 定）：所有者开链接；拿到的人只能申请，进门要所有者批准 ──

def _link_error(error):
    body = {"code": error.code, "message": str(error)}
    return JSONResponse({"error": body}, status_code=error.status, headers={"Cache-Control": "no-store"})


async def _invite_link_call(org_id: str, request: Request, action, *, status: int = 200):
    from src.workflow.members.invite_links import LinkError, links_for
    root = _pkg()._root(org_id)
    who = _manager(request, root, "space.invite")
    if who is None:
        return _error(403, "forbidden", "管邀请链接要有「邀请成员」权限（所有者要已认证的连接）")
    try:
        result = await _members_call(lambda: action(links_for(root), who, _invitation_origin(request)), write=True)
    except LinkError as error:
        return _link_error(error)
    if isinstance(result, Response):
        result.headers["Cache-Control"] = "no-store"
        return result
    return JSONResponse(result, status_code=status, headers={"Cache-Control": "no-store"})


@router.get(_ORG + "/invite-links", member=member_auth.ALLOW)
async def invite_links(org_id: str, request: Request):
    return await _invite_link_call(org_id, request, lambda links, who, origin: {"links": links.listing(who, origin)})


@router.post(_ORG + "/invite-links", member=member_auth.ALLOW,
              route_class_override=_admin("space.invite", "invitation.created"))
async def create_invite_link(org_id: str, body: Dict[str, Any], request: Request):
    return await _invite_link_call(org_id, request, lambda links, who, origin: links.create(who, body, origin))


@router.patch(_ORG + "/invite-links/{link_id}", member=member_auth.ALLOW,
              route_class_override=_admin("space.invite", "invitation.updated"))
async def edit_invite_link(org_id: str, link_id: str, body: Dict[str, Any], request: Request):
    return await _invite_link_call(org_id, request, lambda links, who, origin: links.edit(who, link_id, body, origin))


@router.delete(_ORG + "/invite-links/{link_id}", status_code=204, member=member_auth.ALLOW,
              route_class_override=_admin("space.invite", "invitation.revoked"))
async def turn_off_invite_link(org_id: str, link_id: str, request: Request):
    return await _invite_link_call(org_id, request, lambda links, who, origin: (
        links.turn_off(who, link_id), Response(status_code=204))[1])


@router.post(_ORG + "/invite-links/{link_id}/renew", member=member_auth.ALLOW,
              route_class_override=_admin("space.invite", "invitation.updated"))
async def renew_invite_link(org_id: str, link_id: str, request: Request):
    return await _invite_link_call(org_id, request, lambda links, who, origin: links.renew(who, link_id))


async def _public_join_call(request: Request, action):
    """凭链接的公开接口：不要求登录，但要同源（浏览器里本服务自己的页面）。"""
    from src.workflow.members.invite_links import LinkError
    from src.workflow.members.join_codes import CodeError
    if not views.owner_connection() or not member_auth.same_origin(request):
        return _error(403, "forbidden", "这里现在不能申请加入")
    try:
        result = await _members_call(action)
    except LinkError as error:
        return _link_error(error)
    except CodeError as error:
        body = {"code": error.code, "message": str(error), **({"retryIn": error.retry_in} if error.retry_in else {})}
        return JSONResponse({"error": body}, status_code=error.status, headers={"Cache-Control": "no-store"})
    if isinstance(result, Response):
        result.headers["Cache-Control"] = "no-store"
        return result
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


def _link_of(root: str, token: str):
    """凭 token 找到开着的邀请链接（找不到、关了、过期都按没有）。返回 (链接 id, InviteLinks)。"""
    from src.workflow.members.invite_links import LinkError, links_for
    from src.workflow.members.registry import Missing
    links = links_for(root)
    shown = links.preview(token, "")
    if shown is None:
        raise Missing("没有这条邀请链接")
    if shown.get("closed"):
        raise LinkError("join.closed", "这条邀请链接已经关掉或过期了")
    state = links.registry.snapshot()
    link_id, _ = links._by_token(state, token)
    return link_id, links


def _join_email(body: Dict[str, Any], account: Dict[str, Any] | None = None) -> str:
    from src.workflow.members.invite_links import LinkError
    from src.workflow.members.registry import login_name
    if account is not None:
        if account.get("deletion") or set(body) & {"email", "name", "password"}:
            raise LinkError("join.invalid", "请用当前账号的名字和邮箱申请", 400)
        return account["email"]
    try:
        return login_name(body.get("email"))
    except ValueError as error:
        raise LinkError("join.invalid_email", "邮箱格式不对", 400) from error


@router.post("/api/app/invitations/{token}/code")
async def send_join_code(token: str, body: Dict[str, Any], request: Request):
    """发邮箱验证码。开关关着（默认）或没配发信时如实 409，申请页直接提交就行。"""
    from src.workflow.members.join_codes import CODES
    root = os.getcwd()

    def send():
        link_id, _ = _link_of(root, token)
        email = _join_email(body, member_auth.account(request))
        return {"email": email, "resendIn": CODES.send(link_id, email, views.overview(root)["name"])}

    return await _public_join_call(request, send)


@router.post("/api/app/invitations/{token}/code/check")
async def check_join_code(token: str, body: Dict[str, Any], request: Request):
    from src.workflow.members.join_codes import CODES, enabled
    from src.workflow.members.join_codes import CodeError
    root = os.getcwd()

    def check():
        if not enabled():
            raise CodeError("join.codes_off", "这个家没有开邮箱验证码，直接提交申请就行")
        link_id, _ = _link_of(root, token)
        CODES.check(link_id, _join_email(body, member_auth.account(request)), str(body.get("code") or ""))
        return {"verified": True}

    return await _public_join_call(request, check)


@router.post("/api/app/invitations/{token}/requests")
async def ask_to_join(token: str, body: Dict[str, Any], request: Request):
    """凭链接申请加入。已登录的成员、所有者不用申请。开关开着时要先证实邮箱。"""
    from src.web.auth import is_authed
    from src.workflow.members.invite_links import LinkError
    from src.workflow.members.join_codes import CODES, enabled
    root = os.getcwd()
    def ask():
        account = member_auth.account(request)
        if is_authed(request) or member_auth.member_id(account):
            raise LinkError("join.already_in", "你已经加入了这个家，不用再申请")
        link_id, links = _link_of(root, token)
        email = _join_email(body, account)
        verified = False
        if enabled():
            verified = CODES.proven(link_id, email, body.get("code"))
            if not verified:
                raise LinkError("join.code_required", "请先用邮箱验证码证实这个邮箱", 400)
        if account is not None:
            return links.ask(token, {**body, "name": account["name"], "email": email},
                             verified=verified, requester=account["id"])
        return links.ask(token, body, verified=verified)

    return await _public_join_call(request, ask)


class _JoinClaimBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    key: str = Field(min_length=1, max_length=200)


@router.post("/api/app/invitations/{token}/requests/claim")
async def claim_join_request(token: str, body: _JoinClaimBody, request: Request):
    """申请页凭申请时拿到的 key 看结果；批准了就给一次性登录。key 对不上回 404。"""
    from src.workflow.members.invite_links import links_for
    from src.workflow.members.registry import Missing
    root = os.getcwd()

    def claim():
        found = links_for(root).claim(token, body.key, views.home_id(root))
        if found is None:
            raise Missing("没有这份申请")
        return found

    return await _public_join_call(request, claim)


@router.post("/api/app/invitations/{token}/request-new")
async def request_new_invitation(token: str, request: Request):
    """过期的邮件邀请想要一份新的：这里没法替你转告邀请人，如实说明。"""
    if not member_auth.same_origin(request):
        return _error(403, "forbidden", "这里现在不能申请")
    return _error(409, "join.ask_inviter", "这里没法替你转告：请直接联系邀请你的人再发一份")


@router.get("/api/app/invitations/{token}/state")
async def invitation_state(token: str, request: Request, response: Response, receipt: str = ""):
    from src.web.auth import is_authed

    root = os.getcwd()
    response.headers["Cache-Control"] = "no-store"

    def read():
        account = None
        # 旧界面退出时会保留邀请缓存，只对已更新缓存策略的客户端启用回执。
        if receipt == "1" and not is_authed(request) and member_auth.same_origin(request):
            account = member_auth.account(request)
        return app_members.invitation_state(root, token, account)

    result = await _members_call(read)
    if result is None:
        result = _error(404, "not_found", "邀请不存在或已失效")
    if isinstance(result, JSONResponse):
        result.headers["Cache-Control"] = "no-store"
    return result


@router.post("/api/app/invitations/{token}/accept")
async def accept_invitation(token: str, request: Request):
    """已登录的成员账号接受邀请、成为成员。所有者不需要、也不能接受邀请。"""
    from src.web.auth import is_authed
    from src.workflow.members.accounts import MemberAccounts
    from src.workflow.members.registry import MemberRegistry
    root = os.getcwd()
    # Use the same identity ordering as the authenticated routes when both sessions are present.
    account = None if is_authed(request) else member_auth.account(request)
    if account is None or not member_auth.same_origin(request):
        return _error(401, "unauthorized", "先登录或注册，再接受邀请")

    def join():
        registry, accounts = MemberRegistry(root), MemberAccounts(root)
        if member_auth.member_id(account):
            return {"orgId": views.home_id(root)}               # 已经是成员：再点一次不出错
        # 上一次接受到一半（成员记下了、账号还没指过去）：补上指向，不再消耗一份邀请
        mine = next((member_id for member_id, member in registry.snapshot()["members"].items()
                     if member.get("account") == account["id"]), None)
        if mine is None:
            mine = registry.accept_invitation(token, account["name"], email=account["email"], account=account["id"])
        accounts.bind_member(account["id"], mine)
        return {"orgId": views.home_id(root)}
    return await _members_call(join)


class _MyActivity(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    show: bool


class _MyStart(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    page: Literal["home", "last", "channel"]
    channelId: str | None = Field(default=None, max_length=128)


async def _change_my_display(org_id, request, action):
    root = _pkg()._root(org_id)
    actor = _who(request, root)
    if actor is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if actor.is_owner and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "请登录后更改界面偏好")

    def update():
        if actor.is_member and actor.id not in MemberRegistry(root).snapshot()["members"]:
            return _error(403, "forbidden", _NOT_MEMBER)
        return action(root, actor)

    try:
        return await asyncio.to_thread(update)
    except (ValueError, OSError) as error:
        return _error(400, "invalid", str(error))


@router.put(_ORG + "/me/activity", member=member_auth.ALLOW)
async def set_my_activity(org_id: str, body: _MyActivity, request: Request):
    return await _change_my_display(org_id, request, lambda root, actor:
                                    app_prefs.set_show_activity(root, actor.id, body.show))


@router.put(_ORG + "/me/start", member=member_auth.ALLOW)
async def set_my_start(org_id: str, body: _MyStart, request: Request):
    if (body.page == "channel") != bool(body.channelId) or body.channelId == "":
        return _error(400, "invalid", "只有频道启动页需要填写频道")
    def change(root, actor):
        if body.channelId and not app_channels.channels(root).can_read(actor, body.channelId):
            return _error(404, "not_found", "没有你能打开的这个频道")
        return app_prefs.set_start(root, actor.id, body.page, body.channelId)

    return await _change_my_display(org_id, request, change)


@router.put(_ORG + "/me/chat", member=member_auth.ALLOW)
async def set_my_chat_look(org_id: str, body: Dict[str, Any], request: Request):
    def change(root, actor):
        if "feedbackAuto" in body:
            return _error(409, "unavailable", "自动发送反馈暂不可用")
        return app_prefs.set_chat_look(root, actor.id, body)

    return await _change_my_display(org_id, request, change)


@router.get(_ORG + "/me/sidebar", member=member_auth.ALLOW)
async def sidebar_items(org_id: str, request: Request):
    return await _sidebar(org_id, request, lambda root, who: {"items": app_prefs.sidebar_items(root, who)})


@router.patch(_ORG + "/me/sidebar", member=member_auth.ALLOW)
async def move_sidebar_item(org_id: str, body: Dict[str, Any], request: Request):
    if set(body) != {"item", "place"}:
        return _error(400, "invalid", "要给 item 和 place")
    return await _sidebar(org_id, request, lambda root, who: {
        "items": app_prefs.set_sidebar_item(root, who, body["item"], body["place"])})


@router.put(_ORG + "/me/sidebar", member=member_auth.ALLOW)
async def set_sidebar_items(org_id: str, body: Dict[str, Any], request: Request):
    if set(body) != {"items"}:
        return _error(400, "invalid", "要给 items")
    return await _sidebar(org_id, request, lambda root, who: {
        "items": app_prefs.set_sidebar_items(root, who, body["items"])})


@router.get(_ORG + "/me/sidebar/order", member=member_auth.ALLOW)
async def sidebar_order(org_id: str, request: Request):
    return await _sidebar(org_id, request, lambda root, who: {"order": app_prefs.sidebar_order(root, who)})


@router.put(_ORG + "/me/sidebar/order", member=member_auth.ALLOW)
async def set_sidebar_order(org_id: str, body: Dict[str, Any], request: Request):
    if set(body) != {"order"}:
        return _error(400, "invalid", "要给 order")
    return await _sidebar(org_id, request, lambda root, who: {
        "order": app_prefs.set_sidebar_order(root, who, body["order"])})


@router.get(_ORG + "/me/sidebar/tools", member=member_auth.ALLOW)
async def sidebar_tools(org_id: str, request: Request):
    return await _sidebar(org_id, request, lambda root, who: {"order": app_prefs.sidebar_tools(root, who)})


@router.put(_ORG + "/me/sidebar/tools", member=member_auth.ALLOW)
async def set_sidebar_tools(org_id: str, body: Dict[str, Any], request: Request):
    if set(body) != {"order"}:
        return _error(400, "invalid", "要给 order")
    return await _sidebar(org_id, request, lambda root, who: {
        "order": app_prefs.set_sidebar_tools(root, who, body["order"])})


@router.get(_ORG + "/me/sidebar/view", member=member_auth.ALLOW)
async def sidebar_view(org_id: str, request: Request):
    return await _sidebar(org_id, request, lambda root, who: {"view": app_prefs.sidebar_view(root, who)})


@router.put(_ORG + "/me/sidebar/view", member=member_auth.ALLOW)
async def set_sidebar_view(org_id: str, body: Dict[str, Any], request: Request):
    if set(body) != {"view"}:
        return _error(400, "invalid", "要给 view")
    return await _sidebar(org_id, request, lambda root, who: {
        "view": app_prefs.set_sidebar_view(root, who, body["view"])})


# ── 成员的手机（ADR-033）：成员管自己的，所有者能看能撤销 ─────────────────────────────

_PHONE_NOT_MEMBER = "所有者的手机在「在手机上打开」里用账号登录，这里只给成员添加手机"


async def _phones_call(action):
    from src.gateway.mobile_devices import MobileStoreError
    from src.web.app_member_devices import PhonesUnavailable
    from src.workflow.members.registry import Missing
    try:
        return _no_store(await asyncio.to_thread(action))
    except Refused:
        return _error(403, "forbidden", _NOT_MEMBER)
    except PhonesUnavailable as error:
        return _error(409, "phones_unavailable", str(error))
    except (Missing, KeyError):
        return _error(404, "not_found", "没有这台手机或这个成员")
    except ValueError as error:
        return _error(400, "invalid", str(error))
    except (MobileStoreError, Damaged, OSError):
        return _error(409, "unavailable", "暂时读不出手机登记")


def _phone_member(request: Request, root: str):
    who = _who(request, root)
    return who if who is not None and not who.is_owner and is_member_id(who.id) else None


@router.get(_ORG + "/me/phones", member=member_auth.ALLOW)
async def my_phones(org_id: str, request: Request):
    from src.web import app_member_devices
    root = _pkg()._root(org_id)
    who = _phone_member(request, root)
    if who is None:
        return _error(403, "forbidden", _PHONE_NOT_MEMBER)
    return await _phones_call(lambda: app_member_devices.overview(root, who.id))


class _PhonePairing(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    open: StrictBool


@router.post(_ORG + "/me/phones/pairing", member=member_auth.ALLOW)
async def my_phone_pairing(org_id: str, body: _PhonePairing, request: Request):
    from src.web import app_member_devices
    root = _pkg()._root(org_id)
    who = _phone_member(request, root)
    if who is None:
        return _error(403, "forbidden", _PHONE_NOT_MEMBER)
    return await _phones_call(lambda: app_member_devices.set_pairing(root, who, body.open))


class _PhoneDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    code: str = Field(min_length=8, max_length=12)
    approve: StrictBool


@router.post(_ORG + "/me/phones/pairings/{request_id}", member=member_auth.ALLOW)
async def decide_my_phone(org_id: str, request_id: str, body: _PhoneDecision, request: Request):
    from src.web import app_member_devices
    root = _pkg()._root(org_id)
    who = _phone_member(request, root)
    if who is None:
        return _error(403, "forbidden", _PHONE_NOT_MEMBER)
    return await _phones_call(
        lambda: app_member_devices.decide(root, who, request_id, body.code, body.approve))


@router.delete(_ORG + "/me/phones/{device_id}", member=member_auth.ALLOW)
async def remove_my_phone(org_id: str, device_id: str, request: Request):
    from src.web import app_member_devices
    root = _pkg()._root(org_id)
    who = _phone_member(request, root)
    if who is None:
        return _error(403, "forbidden", _PHONE_NOT_MEMBER)
    return await _phones_call(lambda: app_member_devices.revoke(root, who, device_id))


@router.get(_ORG + "/members/{user_id}/phones", member=member_auth.ALLOW)
async def member_phones(org_id: str, user_id: str, request: Request):
    from src.web import app_member_devices
    root = _pkg()._root(org_id)
    who = _manager(request, root, "space.manage_members")
    if who is None:
        return _error(403, "forbidden", "查看成员的手机需要「管理成员」权限")
    if not is_member_id(user_id):
        return _error(404, "not_found", "没有这个成员")
    if (refused := await _manages_member(root, who, user_id)) is not None:
        return refused
    return await _phones_call(lambda: app_member_devices.member_phones(root, user_id))


@router.delete(_ORG + "/members/{user_id}/phones/{device_id}", member=member_auth.ALLOW,
              route_class_override=_admin("space.manage_members", "member.phone_removed"))
async def revoke_member_phone(org_id: str, user_id: str, device_id: str, request: Request):
    from src.web import app_member_devices
    root = _pkg()._root(org_id)
    who = _manager(request, root, "space.manage_members")
    if who is None or not views.owner_connection():
        return _error(403, "forbidden", "撤销成员的手机需要「管理成员」权限")
    if not is_member_id(user_id):
        return _error(404, "not_found", "没有这个成员")
    if (refused := await _manages_member(root, who, user_id)) is not None:
        return refused
    return await _phones_call(lambda: app_member_devices.revoke_member_phone(root, user_id, device_id))


# ── 个人 Mac / NAT 远程访问（P1 #5：Cloudflare Tunnel / Tailscale Funnel / 自定义 HTTPS）──


@router.post("/api/app/desktop/guest")
async def desktop_guest(request: Request):
    """The local owner only. Never echo password, invitation or device material in validation errors."""
    from src.gateway.desktop_link import GuestError
    from src.gateway.desktop_workspaces import directory

    root = os.getcwd()
    if not _local_personal_codex_owner(root, request) or not member_auth.same_origin(request):
        return _error(403, "local_owner_required", "仅可由本机所有者连接其他工作区")
    headers = {"Cache-Control": "no-store"}
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        return JSONResponse({"problem": "invalid"}, status_code=400, headers=headers)
    try:
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 16384:
                raise GuestError("invalid")
            raw.extend(chunk)
        body = json.loads(raw)
        if not isinstance(body, dict):
            raise GuestError("invalid")
        if body.get("action") == "ddns-preview":
            from src.gateway.ddns_preview import preview_action
            result = await preview_action(root, body)
        elif body.get("action") == "host-receipts":
            from src.gateway.desktop_host_receipts import host_receipts
            result = await host_receipts(root, body)
        else:
            result = await directory(root).action(body)
    except GuestError as error:
        result = {"problem": str(error)}
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        result = {"problem": "invalid"}
    except Exception:
        result = {"problem": "offline"}
    return JSONResponse(result, headers=headers)


class _OfficialRelayAction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["start", "stop", "invite", "invite_direct", "cancel_invite", "approve", "reject", "revoke"]
    id: str = Field(default="", max_length=128)
    kind: Literal["self", "member"] | None = None
    channelIds: List[str] = Field(default_factory=list, max_length=100)


async def _official_relay(org_id: str, request: Request, response: Response,
                          body: _OfficialRelayAction | None = None):
    from src.gateway.official_relay import home
    from src.gateway.relay_channels import available_channels
    from aiohttp import ClientError

    response.headers["Cache-Control"] = "no-store"
    root = _pkg()._root(org_id)
    if not _local_personal_codex_owner(root, request):
        return _error(403, "local_owner_required", "仅可在本机由工作区所有者管理连接")
    try:
        relay = home(root)
        channels = await asyncio.to_thread(available_channels, root)
        url = ""
        if body:
            url = await relay.change(body.action, channels, ids=body.channelIds, item=body.id, kind=body.kind or "")
        return relay.view(channels, url)
    except (ClientError, OSError, asyncio.TimeoutError):
        return _error(503, "relay_unavailable", "连接服务暂时不可用，请稍后重试")
    except (ValueError, KeyError, LookupError):
        return _error(409, "relay_changed", "无法完成操作，请检查邀请、账号和当前频道权限")


@router.get(_ORG + "/official-relay")
async def official_relay_status(org_id: str, request: Request, response: Response):
    return await _official_relay(org_id, request, response)


@router.post(_ORG + "/official-relay")
async def change_official_relay(org_id: str, body: _OfficialRelayAction, request: Request, response: Response):
    return await _official_relay(org_id, request, response, body)


class _RemoteAccessUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["off", "custom", "tailscale", "cloudflare"]
    publicOrigin: str | None = Field(default=None, max_length=300)
    cloudflareToken: str | None = Field(default=None, max_length=2048)
    clearCloudflareToken: bool = False
    startTunnel: bool = True
    syncDirectory: StrictBool | None = None


def _remote_access_payload(root: str, *, probe_tailscale: bool = True) -> Dict[str, Any]:
    from src.gateway.platform_client import PlatformBindingStore
    from src.gateway.remote_access import (
        RemoteAccessStore,
        active_public_origin,
        detect_remote_tools,
        tunnel_runner,
    )

    cfg = RemoteAccessStore(root).read()
    tunnel = tunnel_runner(root).status()
    effective = active_public_origin(root) or (
        os.getenv("VORTOONE_MOBILE_PUBLIC_ORIGIN", "").strip()
        or os.getenv("VORTOONE_PUBLIC_URL", "").strip()
    ).rstrip("/")
    binding = PlatformBindingStore(root).read()
    return {
        "mode": cfg["mode"],
        "publicOrigin": cfg["public_origin"] or None,
        "effectiveOrigin": effective or None,
        "inviteOrigin": _configured_invitation_origin() or None,
        "syncDirectory": cfg["sync_directory"],
        "tunnelRunning": bool(tunnel["running"]),
        "tunnelStatus": tunnel["status"],
        "tunnelError": tunnel["error"],
        "hasCloudflareToken": bool(cfg["has_cloudflare_token"]),
        "platformLinked": bool(binding or os.getenv("VORTOONE_PLATFORM_HOME_TOKEN", "").strip()),
        "tools": detect_remote_tools(probe_tailscale=probe_tailscale),
    }


@router.get(_ORG + "/remote-access")
async def get_remote_access(org_id: str, request: Request, response: Response):
    """查看本空间远程访问配置、受控隧道状态与本机工具检测（仅限已认证所有者）。"""
    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    response.headers["Cache-Control"] = "no-store"
    if not who.is_owner or not app_staff.owner_proof(request):
        return _error(403, "forbidden", "只有已认证的所有者能查看远程访问配置")
    return await asyncio.to_thread(_remote_access_payload, root)


@router.put(_ORG + "/remote-access")
async def update_remote_access(
    org_id: str,
    body: _RemoteAccessUpdate,
    request: Request,
    response: Response,
):
    """配置或启停远程访问（Cloudflare Quick/Named Tunnel、Tailscale Funnel 或自定义 HTTPS），并立即同步到瘦登录平台。"""
    from src.gateway.platform_client import PlatformBindingStore, sync_platform_heartbeat_once
    from src.gateway.remote_access import RemoteAccessStore, active_public_origin, tunnel_runner

    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    response.headers["Cache-Control"] = "no-store"
    if not who.is_owner or not app_staff.owner_proof(request) or not views.owner_connection():
        return _error(403, "forbidden", "只有已认证的所有者能修改远程访问配置")
    if not member_auth.same_origin(request):
        return _error(403, "forbidden", "跨源请求不能修改远程访问配置")

    store = RemoteAccessStore(root)
    runner = tunnel_runner(root)
    try:
        saved = await asyncio.to_thread(
            store.save,
            mode=body.mode,
            public_origin=body.publicOrigin or "",
            cloudflare_token=body.cloudflareToken,
            clear_cloudflare_token=body.clearCloudflareToken,
            sync_directory=body.syncDirectory,
        )
    except ValueError as error:
        return _error(400, "invalid_remote_access", str(error))
    except OSError:
        return _error(503, "storage_unavailable", "暂时无法保存远程访问配置")

    if body.mode == "cloudflare" and body.startTunnel:
        local_port = int(request.url.port or 8080)
        token = await asyncio.to_thread(store.read_cloudflare_token)
        try:
            await asyncio.to_thread(
                runner.start_cloudflare,
                local_port=local_port,
                tunnel_token=token,
                named_origin=saved["public_origin"],
            )
        except ValueError as error:
            return _error(400, "invalid_remote_access", str(error))
        except RuntimeError as error:
            return _error(503, "tunnel_unavailable", str(error))
    else:
        await asyncio.to_thread(runner.stop)

    # 若已连接瘦登录平台，立即更新持久化 endpoint 并推送一次心跳，让手机工作空间目录秒级生效
    live_origin = active_public_origin(root)
    if live_origin and saved["sync_directory"]:
        binding = await asyncio.to_thread(PlatformBindingStore(root).read)
        if binding is not None and binding.get("endpoint") != live_origin:
            try:
                await asyncio.to_thread(
                    PlatformBindingStore(root).save,
                    base_url=str(binding["base_url"]),
                    home_id=str(binding["home_id"]),
                    home_token=str(binding["home_token"]),
                    endpoint=live_origin,
                    name=str(binding.get("name") or ""),
                )
            except (ValueError, OSError):
                pass
        await sync_platform_heartbeat_once(root)

    return await asyncio.to_thread(_remote_access_payload, root, probe_tailscale=False)


# ── 统一外部 Harness 注册表与试跑入口（Harness Hub）──────────────────────────


class _HarnessRunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(min_length=1, max_length=4000)
    model: str = Field(default="", max_length=120)
    timeoutSeconds: int | None = Field(default=None, ge=5, le=180)


class _HarnessAgentCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    handle: str = Field(min_length=2, max_length=32)
    title: str = Field(default="", max_length=80)
    instructions: str = Field(default="", max_length=4000)
    model: str = Field(default="", max_length=120)
    project: str = Field(default="", max_length=100)


_PROJECT_BINDING_HARNESSES = frozenset({"codex", "claude-code", "opencode"})


class _RegisterProjectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    repoRoot: str = Field(min_length=1, max_length=1024)
    port: int = Field(default=8080, ge=1024, le=65535)


def _projects_view() -> List[Dict[str, Any]]:
    from src.workflow.workbench.resident_projects import load_resident_projects

    return [
        {"name": str(item["name"]), "repoRoot": str(item["repo_root"]), "port": int(item["port"])}
        for item in load_resident_projects()
    ]


def _bound_agents_by_harness(root: str) -> Dict[str, List[Dict[str, Any]]]:
    """统计每个外部 Harness 已绑定的团队 AI 专员（Slime）列表（支持一对多及项目绑定展示）。"""
    from src.web import app_views

    by_harness: Dict[str, List[Dict[str, Any]]] = {}
    for row in app_views.agents(root):
        hid = row.get("harnessId") or ("codex" if row.get("personalCodex") else None)
        if not hid:
            continue
        project = row.get("boundProject") or row.get("personalCodexProject") or None
        by_harness.setdefault(str(hid), []).append(
            {
                "id": str(row["id"]),
                "name": str(row["name"]),
                "handle": str(row["handle"]),
                "project": str(project) if project else None,
            }
        )
    return by_harness


@router.get(_ORG + "/projects")
async def list_registered_projects(org_id: str, request: Request, response: Response):
    """列出已登记的本地 Git 项目（供 Codex / Claude Code / OpenCode 写代码专员绑定）。"""
    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    response.headers["Cache-Control"] = "no-store"
    if not who.is_owner or not app_staff.owner_proof(request):
        return _error(403, "forbidden", "只有已认证的所有者能查看已登记项目")
    return {"projects": await asyncio.to_thread(_projects_view)}


@router.post(_ORG + "/projects")
async def register_project(
    org_id: str,
    body: _RegisterProjectBody,
    request: Request,
    response: Response,
):
    """登记一个本地 Git 仓库根目录，供隔离写代码专员绑定。"""
    from src.workflow.workbench.resident_projects import register_resident_project

    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    response.headers["Cache-Control"] = "no-store"
    if not who.is_owner or not app_staff.owner_proof(request) or not views.owner_connection():
        return _error(403, "forbidden", "只有已认证的所有者能登记本地项目")
    if not member_auth.same_origin(request):
        return _error(403, "forbidden", "跨源请求不能登记本地项目")
    try:
        entry = await asyncio.to_thread(
            register_resident_project,
            body.name,
            body.repoRoot,
            port=body.port,
        )
    except ValueError as error:
        return _error(400, "invalid_project", str(error))
    except OSError:
        return _error(503, "unavailable", "暂时无法保存项目登记表")
    return {
        "project": {"name": entry["name"], "repoRoot": entry["repo_root"], "port": entry["port"]},
        "projects": await asyncio.to_thread(_projects_view),
    }


@router.delete(_ORG + "/projects/{project_name}")
async def delete_registered_project(
    org_id: str,
    project_name: str,
    request: Request,
    response: Response,
):
    """移除一个已登记的本地 Git 项目。"""
    from src.workflow.workbench.resident_projects import remove_resident_project

    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    response.headers["Cache-Control"] = "no-store"
    if not who.is_owner or not app_staff.owner_proof(request) or not views.owner_connection():
        return _error(403, "forbidden", "只有已认证的所有者能移除本地项目")
    if not member_auth.same_origin(request):
        return _error(403, "forbidden", "跨源请求不能移除本地项目")
    try:
        removed = await asyncio.to_thread(remove_resident_project, project_name)
    except OSError:
        return _error(503, "unavailable", "暂时无法更新项目登记表")
    if not removed:
        return _error(404, "not_found", "没有找到这个已登记项目")
    return {"projects": await asyncio.to_thread(_projects_view)}


def _resolve_registered_project_root(project_name: str) -> str:
    from src.workflow.staff.projects import target as project_target

    row = project_target(project_name)
    return str(row["repo_root"])


class _CrossReviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    branch: str = Field(min_length=1, max_length=200)
    reviewerHarnessId: str = Field(min_length=1, max_length=64)
    base: str = Field(default="", max_length=200)
    focus: str = Field(default="", max_length=400)


class _MergeBranchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    branch: str = Field(min_length=1, max_length=200)


@router.get(_ORG + "/projects/{project_name}/branches")
async def list_project_delivery_branches(
    org_id: str,
    project_name: str,
    request: Request,
    response: Response,
    mainlineOnly: bool = False,
    deliveryBranch: str | None = None,
):
    """列出已登记 Git 项目的分支，或仅向本机所有者提供个人 Codex 的本地主线名。"""
    from src.agents.harness_review import delivery_plan, list_project_branches

    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    response.headers["Cache-Control"] = "no-store"
    if not who.is_owner or not app_staff.owner_proof(request):
        return _error(403, "forbidden", "只有已认证的所有者能查看项目分支")
    if mainlineOnly:
        if not _local_personal_codex_owner(root, request):
            return _error(403, "local_owner_required", "请在运行 Codex 的 Mac 上打开本机工作区")

        def preview():
            from subprocess import SubprocessError
            from src.agents.codex_project_sync import mainline

            try:
                branch, _ = mainline(_resolve_registered_project_root(project_name))
            except (OSError, ValueError, SubprocessError):
                return {}  # Never substitute the checked-out branch or expose Git diagnostics.
            return {"mainline": branch}

        return await asyncio.to_thread(preview)
    try:
        repo_root = await asyncio.to_thread(_resolve_registered_project_root, project_name)
        if deliveryBranch is not None:
            return await asyncio.to_thread(delivery_plan, repo_root, deliveryBranch)
        return await asyncio.to_thread(list_project_branches, repo_root)
    except ValueError as error:
        if deliveryBranch is not None:
            return _error(409, "delivery_target_unavailable", str(error))
        return _error(404, "project_not_found", str(error))


@router.get(_ORG + "/projects/{project_name}/diff")
async def get_project_branch_diff(
    org_id: str,
    project_name: str,
    request: Request,
    response: Response,
    branch: str = "",
    base: str = "",
):
    """查看交付分支相对基线分支的文件变更与有界 Diff。"""
    from src.agents.harness_review import inspect_branch_diff

    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    response.headers["Cache-Control"] = "no-store"
    if not who.is_owner or not app_staff.owner_proof(request):
        return _error(403, "forbidden", "只有已认证的所有者能查看分支差异")
    try:
        repo_root = await asyncio.to_thread(_resolve_registered_project_root, project_name)
        return await asyncio.to_thread(inspect_branch_diff, repo_root, branch, base=base)
    except ValueError as error:
        return _error(400, "invalid_diff_request", str(error))


@router.post(_ORG + "/projects/{project_name}/cross-review")
async def cross_review_project_branch(
    org_id: str,
    project_name: str,
    body: _CrossReviewBody,
    request: Request,
    response: Response,
):
    """调用指定外部 Harness 对本地交付分支进行只读交叉 Code Review。"""
    from src.agents.harness_registry import inspect_harness
    from src.agents.harness_review import run_cross_harness_review

    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    response.headers["Cache-Control"] = "no-store"
    if not who.is_owner or not app_staff.owner_proof(request) or not views.owner_connection():
        return _error(403, "forbidden", "只有已认证的所有者能发起交叉 Code Review")
    if not member_auth.same_origin(request):
        return _error(403, "forbidden", "跨源请求不能发起交叉 Code Review")

    info = await inspect_harness(body.reviewerHarnessId)
    if info is None:
        return _error(404, "not_found", "没有这个审查 Harness")
    if not info.get("ready"):
        return _error(409, "harness_not_ready", f"{info.get('name', body.reviewerHarnessId)} 尚未就绪，无法审查")

    try:
        repo_root = await asyncio.to_thread(_resolve_registered_project_root, project_name)
        return await run_cross_harness_review(
            repo_root,
            body.branch,
            body.reviewerHarnessId,
            base=body.base,
            focus=body.focus,
        )
    except ValueError as error:
        return _error(400, "invalid_review_request", str(error))
    except KeyError:
        return _error(404, "not_found", "没有这个审查 Harness")


@router.post(_ORG + "/projects/{project_name}/merge")
async def merge_project_delivery_branch(
    org_id: str,
    project_name: str,
    body: _MergeBranchBody,
    request: Request,
    response: Response,
):
    """交付已审查的分支：有远端就推送并开 PR（合并留给代码托管平台和 CI）；没有远端才本地合入，且不合进默认分支。"""
    from src.agents.harness_review import deliver_branch

    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    response.headers["Cache-Control"] = "no-store"
    if not who.is_owner or not app_staff.owner_proof(request) or not views.owner_connection():
        return _error(403, "forbidden", "只有已认证的所有者能交付分支")
    if not member_auth.same_origin(request):
        return _error(403, "forbidden", "跨源请求不能合入交付分支")

    try:
        repo_root = await asyncio.to_thread(_resolve_registered_project_root, project_name)
        from src.web.app_deliveries import require_unmanaged_branch

        await asyncio.to_thread(require_unmanaged_branch, root, body.branch)
        return await asyncio.to_thread(deliver_branch, repo_root, body.branch, confirmation=body.confirmation)
    except ValueError as error:
        return _error(409, "merge_rejected", str(error))


class _MainHarnessUpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    harnessId: str = Field(default="", max_length=64)


@router.get(_ORG + "/harnesses")
async def list_harnesses(org_id: str, request: Request, response: Response):
    """列出所有主流外部 Harness（ChatGPT/Codex、Claude Code、Gemini CLI、Antigravity、OpenCode、DeepSeek、Pi、Qwen）状态。"""
    from src.agents.harness_registry import inspect_all_harnesses
    from src.agents.harness_sessions import MainHarnessSessions
    from src.memory.assistant_profile import harness_override

    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    response.headers["Cache-Control"] = "no-store"
    if not who.is_owner or not app_staff.owner_proof(request):
        return _error(403, "forbidden", "只有已认证的所有者能查看外部 Harness 状态")
    payload = await inspect_all_harnesses()
    bound = await asyncio.to_thread(_bound_agents_by_harness, root)
    projects = await asyncio.to_thread(_projects_view)
    active_main = await asyncio.to_thread(harness_override, root)
    session_summary = await asyncio.to_thread(MainHarnessSessions(root).summary)
    for item in payload.get("harnesses", []):
        hid = str(item.get("id") or "")
        item["boundAgents"] = bound.get(hid, [])
        item["supportsProjectBinding"] = hid in _PROJECT_BINDING_HARNESSES
    payload["projects"] = projects
    payload["mainHarness"] = active_main or "vortocode"
    payload["mainHarnessSessions"] = session_summary
    return payload


@router.get(_ORG + "/harnesses/quotas")
async def get_harness_quotas(
    org_id: str,
    request: Request,
    response: Response,
    refresh: int = 0,
):
    """列出当前空间 Owner 权限下已关联各平台 Harness 的订阅额度窗口与刷新状态（仅 Owner 可见）。"""
    from src.agents.harness_quotas import collect_owner_harness_quotas

    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    response.headers["Cache-Control"] = "no-store"
    if not who.is_owner or not app_staff.owner_proof(request):
        return _error(403, "forbidden", "只有已认证的所有者能查看个人关联平台的订阅额度")
    return await collect_owner_harness_quotas(root, refresh=bool(refresh))


@router.put(_ORG + "/main-harness")
async def update_main_harness(
    org_id: str,
    body: _MainHarnessUpdateBody,
    request: Request,
    response: Response,
):
    """将主助理切换到任意已就绪的外部 Harness，或切回 VortoOne 原生引擎（vortocode）。"""
    from src.agents.harness_registry import inspect_harness
    from src.memory.assistant_profile import save_harness_override

    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    response.headers["Cache-Control"] = "no-store"
    if not who.is_owner or not app_staff.owner_proof(request) or not views.owner_connection():
        return _error(403, "forbidden", "只有已认证的所有者能切换主助理引擎")
    if not member_auth.same_origin(request):
        return _error(403, "forbidden", "跨源请求不能切换主助理引擎")

    target = body.harnessId.strip()
    if target not in {"", "vortocode"}:
        info = await inspect_harness(target)
        if info is None:
            return _error(404, "not_found", "没有这个外部 Harness")
        if not info.get("ready"):
            return _error(
                409,
                "harness_not_ready",
                f"{info.get('name', target)} 尚未就绪（当前状态：{info.get('status')}），请先安装并完成登录后再设为主助理引擎",
            )
    try:
        saved = await asyncio.to_thread(save_harness_override, root, target)
    except ValueError as error:
        return _error(400, "invalid_harness", str(error))
    except OSError:
        return _error(503, "unavailable", "暂时无法保存主助理引擎配置")
    return {"mainHarness": saved or "vortocode"}


class _MainHarnessResetBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    harnessId: str = Field(default="", max_length=64)


@router.post(_ORG + "/main-harness/reset")
async def reset_main_harness_session(
    org_id: str,
    body: _MainHarnessResetBody,
    request: Request,
    response: Response,
):
    """重置主助理指定外部 Harness（或全部外部 Harness）的原生持久会话，下轮重新开始干净对话。"""
    from src.agents.harness_sessions import MainHarnessSessions

    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    response.headers["Cache-Control"] = "no-store"
    if not who.is_owner or not app_staff.owner_proof(request) or not views.owner_connection():
        return _error(403, "forbidden", "只有已认证的所有者能重置主助理外部会话")
    if not member_auth.same_origin(request):
        return _error(403, "forbidden", "跨源请求不能重置主助理外部会话")
    target = body.harnessId.strip() or None
    sessions = MainHarnessSessions(root)
    reset_ids = await asyncio.to_thread(sessions.reset, target)
    return {"reset": reset_ids, "mainHarnessSessions": await asyncio.to_thread(sessions.summary)}


@router.post(_ORG + "/harnesses/{harness_id}/run")
async def run_harness(
    org_id: str,
    harness_id: str,
    body: _HarnessRunBody,
    request: Request,
    response: Response,
):
    """通过统一契约向指定外部 Harness 发送一次安全只读文本试跑（仅限已认证所有者同源调用）。"""
    from src.agents.harness_registry import get_harness_spec, run_harness_turn

    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    response.headers["Cache-Control"] = "no-store"
    if not who.is_owner or not app_staff.owner_proof(request) or not views.owner_connection():
        return _error(403, "forbidden", "只有已认证的所有者能运行外部 Harness")
    if not member_auth.same_origin(request):
        return _error(403, "forbidden", "跨源请求不能运行外部 Harness")
    if get_harness_spec(harness_id) is None:
        return _error(404, "not_found", "没有这个外部 Harness")
    try:
        return await run_harness_turn(
            harness_id,
            body.prompt,
            model=body.model,
            timeout=float(body.timeoutSeconds or 120),
        )
    except ValueError as error:
        return _error(400, "invalid_harness_request", str(error))
    except KeyError:
        return _error(404, "not_found", "没有这个外部 Harness")


@router.post(_ORG + "/harnesses/{harness_id}/agents")
async def create_harness_agent(
    org_id: str,
    harness_id: str,
    body: _HarnessAgentCreateBody,
    request: Request,
    response: Response,
):
    """将任意已就绪的外部 Harness 一键绑定为团队里的 AI 专员（Slime），支持频道 @ 与私聊协同。"""
    from src.agents.harness_registry import inspect_harness
    from src.web.routers.app_api.agents import _agent_view
    from src.workflow.staff.agent_lifecycle import create_harness_specialist

    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    response.headers["Cache-Control"] = "no-store"
    if not who.is_owner or not app_staff.owner_proof(request) or not views.owner_connection():
        return _error(403, "forbidden", "只有已认证的所有者能绑定外部 Harness 专员")
    if not member_auth.same_origin(request):
        return _error(403, "forbidden", "跨源请求不能绑定外部 Harness 专员")
    info = await inspect_harness(harness_id)
    if info is None:
        return _error(404, "not_found", "没有这个外部 Harness")
    if not info.get("ready"):
        return _error(
            409,
            "harness_not_ready",
            f"{info.get('name', harness_id)} 尚未就绪（当前状态：{info.get('status')}），请先安装并完成登录后再绑定专员",
        )
    try:
        staff_id = await asyncio.to_thread(
            create_harness_specialist,
            root,
            who,
            harness_id=harness_id,
            name=body.name,
            handle=body.handle,
            title=body.title,
            instructions=body.instructions,
            model=body.model,
            project=body.project,
        )
        created = await asyncio.to_thread(_agent_view, root, staff_id)
    except ValueError as error:
        return _error(400, "invalid_harness_agent", str(error))
    except OSError:
        return _error(503, "unavailable", "暂时无法保存外部 Harness 专员")
    if created is None:
        return _error(500, "agent_not_found", "专员创建成功但读取详情失败")
    return created
