"""新版 Desktop 界面接口的共用常量、错误处理与跨领域辅助函数。"""
from __future__ import annotations

import sys
import asyncio
import re
import logging
import os
from ipaddress import IPv6Address, ip_address
from typing import Any, Dict, List, Optional
from fastapi import Request, Response
from fastapi.responses import JSONResponse
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, StrictBool
from starlette.requests import HTTPConnection
from src.web import app_channel_agents
from src.web import app_issue_chat
from src.web import app_views as views
from src.web import app_waiting
from src.web import app_member_briefs
from src.web import app_member_push
from src.llm import decisions as _decisions
from src.web import app_channels, app_members, app_org_logo, app_staff, app_voice, member_auth
from src.workflow.members.person_mentions import MentionConflict, MentionsDisabled
from src.workflow.members.channel_threads import ThreadArchived, ThreadInUse, ThreadRangeUnavailable
from src.workflow.members.channels import (
    MAIN_CHANNEL_AGENT,
    ChannelCategoryNameConflict,
    TeamChannels,
    is_team_channel,
)
from src.workflow.members.registry import MemberRegistry
from src.workflow.wiki import Wiki, WikiError, WikiReader


def _pkg() -> Any:
    """返回 ``src.web.routers.app_api`` 包模块对象，便于测试按包路径 monkeypatch 钩子。"""
    return sys.modules[__package__]


app_member_briefs.register()      # 成员早晚报的整理函数登记给调度层（调度层不反向导入 Web）


app_member_push.register()        # 成员手机推送的候选读法登记给调度层（ADR-033）


def _register_weekly_usage() -> None:
    from src.scheduling.weekly_usage import set_weekly_usage_composer
    from src.web.app_usage import weekly_text
    set_weekly_usage_composer(weekly_text)   # 每周用量报告的摘要登记给调度层（ADR-038 第 5 节第 13 条）


_register_weekly_usage()


# 决策模型可以用所有者在「AI 密钥」里存的 OpenAI Decisions 密钥（llm 层不反向导入 Web）
def _saved_decisions_key(root: str):
    from src.web import app_credentials
    return app_credentials.decisions_backup_key(root)


_decisions.set_saved_key_source(_saved_decisions_key)


_ORG = "/api/app/organizations/{org_id}"


_THREAD = _ORG + "/threads/{thread_id}"


_APPROVAL_BROWSER_PREVIEW = _ORG + "/approvals/{approval_id}/browser-preview"


# 界面接口的版本是区间，不要求两边相等（HOME_AND_MEMBERS_DESIGN 第 4 节）：这个服务能给 MIN_API 到 API_CONTRACT
# 的界面用，App 自己也声明它能用的最老的服务（packages/client/src/lib/server.ts 的 APP_API_MIN）。两段有重叠就能连，
# 没有重叠时界面说清是哪一边要升级。加了界面要用的新东西就把 API_CONTRACT 加一；去掉老界面还在用的东西时才动 MIN_API。
API_CONTRACT = 21


MIN_API = 1


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


class _NotThisHome(Exception):
    pass


def _root(org_id: str) -> str:
    root = os.getcwd()
    if org_id != views.home_id(root):
        raise _NotThisHome()
    return root


def install_error_handler(app) -> None:
    @app.exception_handler(_NotThisHome)
    async def _not_this_home(_request, _error_value):  # noqa: ANN001
        return _error(404, "not_found", "没有这个空间")


_HANDOVERS: Dict[str, float] = {}        # 交接码的摘要 → 过期时刻（单进程内存；重启即全部作废）


# ── 主人与空间 ────────────────────────────────────────────────────────────────

async def _current_profile(root: str, request: Request, actor):
    if actor.is_owner:
        result = views.me(root)
    else:
        result = await _members_call(lambda: app_members.me(root, actor, request.state.member_account))
    if isinstance(result, dict) and result["organizations"] and (not actor.is_owner or app_staff.owner_proof(request)):
        result["organizations"][0]["logo"] = await asyncio.to_thread(app_org_logo.current, root)
    return result


def _local_setup_enabled(request: Request) -> bool:
    from src.web.routers.computers import direct_local_request
    from src.workflow import desktop_setup
    return desktop_setup.enabled() and direct_local_request(request)


async def _local_setup(request: Request):
    if _local_setup_enabled(request):
        from src.workflow import desktop_setup
        return await asyncio.to_thread(desktop_setup.read, os.getcwd())
    return None


def _reauth_code_error(error):
    """验证码的拒绝换成界面认的 reauth.code_*。"""
    code = {"join.code_wait": "reauth.code_wait", "join.code_expired": "reauth.code_expired",
            "join.code_wrong": "reauth.code_wrong", "join.codes_off": "reauth.no_email"}.get(error.code, error.code)
    body = {"code": code, "message": str(error), **({"retryIn": error.retry_in} if error.retry_in else {})}
    return JSONResponse({"error": body}, status_code=error.status, headers={"Cache-Control": "no-store"})


def _who(request: Request, root: str):
    """调用人。所有者照旧；成员要在册，账号还没加入或已被移除的返回 None。"""
    who = member_auth.principal(request, root)
    if who.is_owner:
        return who
    return who if member_auth.member_id(getattr(request.state, "member_account", None)) else None


_NOT_MEMBER = "还不是这个空间的成员"


def _manager(request: Request, root: str, item: str):
    """管理类接口按权限项放行（ADR-039 决定 2）：返回发起人，不放行返回 None。

    所有者照旧要主人证明（主人令牌，或登录 Cookie 加同源），证明强度不因本函数降低；
    成员要在册且身份组持有 ``item``。成员会话的同源检查、「服务配了主人令牌」已由
    ``member_auth.admit`` 在进处理函数前做过。对哪个成员、哪个身份组能动手，仍由登记处按先后核对。"""
    who = _who(request, root)
    if who is None:
        return None
    if who.is_owner:
        return who if app_staff.owner_proof(request) else None
    return who if _member_may(request, root, who, item) else None


def _via_bridge(request: Request) -> bool:
    if request.headers.get("x-vortoone-mobile-relay"):
        from src.web.mobile_v2_bridge import resolve_mobile_v2_bridge
        return resolve_mobile_v2_bridge(request) is not None
    return False


# 手机上能用的权限项（ADR-039 第 4 步，P4：手机上的管理员先只读）：只有这些，而且只在读的时候
PHONE_READ_ITEMS = frozenset({"space.view_usage", "space.view_audit"})


def _member_may(request: Request, root: str, who, item: str) -> bool:
    """成员能不能做这项管理动作：持有权限项；经手机桥来的，只认 ``PHONE_READ_ITEMS`` 里的读请求。

    手机桥按路径放行，像空间本身的路径读写同一个地址；所以只靠「不在桥的白名单里」不够，这里再拦一道。"""
    if _via_bridge(request) and not (request.method in {"GET", "HEAD"} and item in PHONE_READ_ITEMS):
        return False
    return app_members.may(root, who, item)


ADMIN_AUDIT_EVENT = "admin_action"
_ADMIN_ROUTES: Dict[tuple, type] = {}


def _admin(item: str, action: str) -> type:
    """管理动作的路由类（ADR-039 决定 7）：写操作成功后在共享审计台账里记一笔「团队审计」。

    用法：``@router.put(path, member=member_auth.ALLOW, route_class_override=_admin("space.manage_members",
    "member.role_changed"))``。记下谁（所有者或哪个成员）、凭哪个权限项、做了什么（``action`` 用审计页的
    「区域.动词」词汇）、对哪个对象（路径里除空间 id 以外的参数）。请求正文不记：台账只存元数据，
    正文里可能有邀请邮箱、链接之类不该进审计的东西。没成功（非 2xx）的不记，读的（GET）不记。"""
    from fastapi.routing import APIRoute

    key = (item, action)
    found = _ADMIN_ROUTES.get(key)
    if found is not None:
        return found

    class AdminActionRoute(APIRoute):
        admin_item = item
        admin_action = action

        def get_route_handler(self):
            handler = super().get_route_handler()
            route = self.path

            async def audited(request: Request) -> Response:
                response = await handler(request)
                # 接口可以声明这次动的不是团队的东西（如成员自己的个人邮箱），就不进团队审计
                if (request.method != "GET" and 200 <= response.status_code < 300
                        and not getattr(request.state, "not_admin_action", False)):
                    await asyncio.to_thread(_record_admin_action, request, item, action, route)
                return response

            return audited

    _ADMIN_ROUTES[key] = AdminActionRoute
    return AdminActionRoute


def _record_admin_action(request: Request, item: str, action: str, route: str) -> None:
    from src.gateway.audit import append_audit
    org_id = request.path_params.get("org_id")
    try:
        root = _pkg()._root(str(org_id)) if org_id is not None else os.getcwd()   # 不带空间 id 的接口就是这个家
    except _NotThisHome:
        return
    who = _who(request, root)
    if who is None:
        return
    target = {str(name): str(value)[:120] for name, value in request.path_params.items() if name != "org_id"}
    append_audit(root, {"category": "event", "event": ADMIN_AUDIT_EVENT, "session": "app", "data": {
        "actor": who.id if who.is_member else views.owner_id(root), "byMember": who.is_member,
        "item": item, "action": action, "method": request.method, "route": route, "target": target}},
        durable=True)


ADMIN_REAUTH_MINUTES = 15


def _member_reauth_refusal(request: Request, root: str, what: str):
    """ADR-039 P3：成员做敏感管理操作前，这次会话要是 15 分钟内凭密码登录的。

    只管成员会话；所有者的请求本来就要出示主人令牌，不走这里。手机桥过来的成员请求没有登录 Cookie，
    一律要求先在 Desktop 重新登录（这些接口本来也不在手机桥的白名单里）。"""
    from datetime import timedelta
    from src.workflow.members.accounts import MemberAccounts
    found = getattr(request.state, "member_account", None)
    if found is None:
        return None
    token = request.cookies.get(member_auth.MEMBER_COOKIE, "")
    if token and MemberAccounts(root).recently_signed_in(
            found["id"], token, within=timedelta(minutes=ADMIN_REAUTH_MINUTES)):
        return None
    return _error(403, "reauth.sign_in", f"{what}前请先用密码重新登录一次，{ADMIN_REAUTH_MINUTES} 分钟内回来操作")


async def _members_call(action, *, write: bool = False):
    from src.workflow.members.registry import Damaged, Missing, Refused
    if write and not views.owner_connection():
        return _error(403, "forbidden", "改成员和身份组需要已认证的主人连接")
    try:
        return await asyncio.to_thread(action)
    except Refused as error:
        return _error(403, "forbidden", str(error))
    except (Missing, LookupError) as error:
        return _error(404, "not_found", str(error))
    except (Damaged, OSError):
        # 登记读不出来：照实说，不拿空名单顶替（那会让界面以为没有成员、没有身份组）
        return _error(409, "unavailable", "成员登记读不出来，需要先修复")
    except ValueError as error:
        return _error(400, "invalid", str(error))


def _origin(request: Request) -> str:
    """本服务对外的地址，用来拼邀请和重置链接。取这次请求自己用的地址——发链接的人正是从这里访问的。"""
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    scheme = request.headers.get("x-forwarded-proto") or request.url.scheme
    return f"{scheme if scheme in ('http', 'https') else 'http'}://{host}"


def _join_codes_on() -> bool:
    """界面凭这一项判断这台服务能不能发信：开着邮箱验证码（且配好了发信）时才走验证码那一套。"""
    from src.workflow.members.join_codes import enabled
    return enabled()


def _invitation_origin(request: Request) -> str:
    return _configured_invitation_origin() or str(request.base_url).rstrip("/")


def _configured_invitation_origin() -> str:
    """邀请优先走配置的 HTTPS 源（环境变量或已开启的远程访问隧道）。和 Desktop 一样，只收主机和可选端口。"""
    from src.gateway.remote_access import active_public_origin

    configured = os.getenv("VORTOONE_PUBLIC_URL", "").strip() or active_public_origin(os.getcwd())
    if not re.fullmatch(r"https://[^/?#@\\\s\x00-\x1f\x7f]+/?", configured, flags=re.IGNORECASE):
        return ""
    return _shareable_invitation_origin(configured)


def _shareable_invitation_origin(origin: str) -> str:
    """拒绝回环和未指定地址，保留可通过局域网直连的 HTTP 地址。"""
    try:
        url = AnyHttpUrl(origin)  # 规范化浏览器接受的 IP、端口和 IDN 表示法
    except ValueError:
        return ""
    if not url.host or not url.port or url.username is not None or url.password is not None:
        return ""
    from src.gateway.remote_access import preview_hostname

    host = url.host.strip("[]").rstrip(".")
    if preview_hostname(host):
        return ""
    try:
        address = ip_address(host)
    except ValueError:
        if host == "localhost" or host.endswith(".localhost"):
            return ""
        if not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.split(".")):
            return ""
    else:
        if isinstance(address, IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        if address.is_loopback or address.is_unspecified:
            return ""
    return str(url).rstrip("/")


def _main_channel(org_id: str, channel_id: str) -> str | None:
    root = _pkg()._root(org_id)
    return root if views.is_main_dm(root, channel_id) else None


def _member_channel(org_id: str, channel_id: str) -> tuple[str, str] | None:
    """这个对话是不是与某位专员的私聊；是则返回 (家, 专员)。"""
    root = _pkg()._root(org_id)
    member_id = views.member_for_channel(root, channel_id)
    return (root, member_id) if member_id else None


_CODEX_DM = re.compile(r"codexdm_([0-9a-f-]{36})_([0-9a-f-]{36})\Z")


async def _codex_channel(org_id: str, channel_id: str, connection: HTTPConnection):
    """Session-specific DMs stay local and owner-only, including realtime subscriptions."""
    if not channel_id.startswith("codexdm_"):
        return None
    root = _pkg()._root(org_id)
    if not _local_personal_codex_owner(root, connection):
        return _error(403, "local_owner_required", "请在运行 Codex 的 Mac 上打开本机工作区")
    match = _CODEX_DM.fullmatch(channel_id)
    if not match:
        return _error(404, "not_found", "没有这个会话")

    def resolve():
        member, sessions = _personal_codex_sessions(root, match[1])
        session = sessions.session(match[2])
        return root, member["id"], session.id

    try:
        return await asyncio.to_thread(resolve)
    except (OSError, ValueError):
        return _error(404, "not_found", "没有这个会话")


_NEEDS_OWNER = "专员对话需要主人证明：先登录，并从本服务自己的页面发起"


def _member_dm(request: Request, org_id: str, channel_id: str):
    """凭成员会话打开的私聊：返回 (家, 专员, 成员)；不是成员会话返回 None。
    成员看不到的 agent、以及主助理的私聊，一律当作没有这个对话（抛 LookupError）。"""
    if getattr(request.state, "member_account", None) is None:
        return None
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        raise PermissionError(_NOT_MEMBER)
    staff_id = views.member_for_channel(root, channel_id)
    if staff_id is None or app_members.member_staff(root, who, views.member_agent_id(root, staff_id)) is None:
        raise LookupError("没有这个对话")
    return root, staff_id, who


async def _call_channel_agents(request: Request, org_id: str, channel_id: str, message: Dict[str, Any], *,
                               replayed: bool = False, skip: Optional[str] = None,
                               codex_override: dict[str, str] | None = None) -> None:
    """消息已经发出：叫到的 agent 接活。出了什么问题都不影响这条消息本身（agent 会在话题里说明）。
    留在事件循环线程：派活要把任务登记进执行池。"""
    root = _pkg()._root(org_id)
    actor = _who(request, root)
    if actor is None:
        return
    try:
        service = app_channels.channels(root)
        handles = app_channel_agents.mentioned(root, service, actor, channel_id, message.get("body") or "")
        if codex_override:
            # Never route a pinned request to a different agent if the roster changed after posting.
            handles = [h for h in handles if views.member_agent_id(root, h) == codex_override["agentId"]]
        if MAIN_CHANNEL_AGENT in handles:
            app_channel_agents.call(root, service, actor, channel_id, message, handles=[MAIN_CHANNEL_AGENT])
        # skip：话题目标正在推进时负责的 agent（它下一步会读到这条，不另派一件）
        staff = [handle for handle in handles if handle not in (MAIN_CHANNEL_AGENT, skip)]
        if staff:
            await _pkg()._dispatch_ready(root)
            app_channel_agents.call(root, service, actor, channel_id, message, handles=staff, replayed=replayed,
                                    codex_override=codex_override)
    except Exception:  # noqa: BLE001 —— 消息已存好，叫 agent 失败不能让发消息报错
        logging.getLogger(__name__).warning("频道里叫 agent 失败", exc_info=True)


async def _dispatch_ready(root: str) -> None:
    """派活要用主要聊天的会话当发起身份；新界面里还没打开过主要聊天时（直接去 agent 私聊派活）先登记上。"""
    if not views.main_chat_key(root):
        await _pkg().main_chat_bridge(root)


async def _as_member(request: Request, org_id: str, channel_id: str, answer, *, dispatch: bool = False):
    """成员会话走这里：answer(家, 专员, 成员) 给出回答。不是成员会话返回 None，交回原有逻辑。
    dispatch：answer 会把事交进执行池——执行池只能在事件循环所在的线程里登记任务，所以就地调用，不挪到工作线程。"""
    try:
        found = await asyncio.to_thread(_member_dm, request, org_id, channel_id)
    except PermissionError as error:
        return _error(403, "forbidden", str(error))
    except LookupError as error:
        return _error(404, "not_found", str(error))
    if found is None:
        return None
    from src.workflow.members.registry import Refused
    try:
        if dispatch:
            await _pkg()._dispatch_ready(found[0])
            return answer(*found)
        return await asyncio.to_thread(answer, *found)
    except Refused as error:
        return _error(403, "forbidden", str(error))
    except (ValueError, OSError) as error:
        return _error(409, "staff_unavailable", str(error))


def _staff_read(action):
    try:
        return action()
    except (ValueError, OSError) as error:
        return _error(409, "staff_unavailable", str(error))


async def _team_call(request, org_id, action, *, channel_id=None, empty_listing=None):
    from src.gateway.session_store import ChannelNameConflict
    from src.workflow.members.registry import Damaged, Missing, Refused

    if channel_id is not None and not is_team_channel(channel_id):
        return None
    root = _pkg()._root(org_id)
    actor = _who(request, root)
    if actor is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if actor.is_owner and not app_staff.owner_proof(request):
        if empty_listing is not None and not views.owner_connection():
            return empty_listing
        return _error(403, "owner_proof_required", "团队频道需要已认证的同源会话")
    bridged = _via_bridge(request)          # 频道里的拍板与验收按 app_members.may_approve 判，经手机桥来的成员不认
    try:
        return await asyncio.to_thread(lambda: app_members.without_member_admin(
            bridged, lambda: action(app_channels.channels(root), actor)))
    except (Refused, PermissionError) as error:
        return _error(403, "forbidden", str(error))
    except (Missing, LookupError) as error:
        return _error(404, "not_found", str(error))
    except (Damaged, OSError):
        return _error(409, "unavailable", "读取或保存频道记录失败")
    except ChannelNameConflict as error:
        return _error(409, "channel.name_taken", str(error))
    except ChannelCategoryNameConflict as error:
        return _error(409, "channel_category.name_taken", str(error))
    except MentionConflict as error:
        return _error(409, "person_mentions.conflict", str(error))
    except MentionsDisabled as error:
        return _error(409, "person_mentions.disabled", str(error))
    except ThreadArchived as error:
        return _error(409, "thread.archived", str(error))
    except ThreadInUse as error:
        return _error(409, "thread.in_use", str(error))
    except ThreadRangeUnavailable as error:
        return _error(422, "invalid", str(error))
    except ValueError as error:
        return _error(400, "invalid", str(error))


async def _person_dm_call(request, org_id, action):
    result = await _team_call(request, org_id, lambda _, actor:
                              action(app_channels.person_dms(_pkg()._root(org_id)), actor))
    response = result if isinstance(result, Response) else JSONResponse(result)
    response.headers["Cache-Control"] = "no-store"
    return response


def _person_dm_empty(direct, actor, channel_id, payload):
    if not direct.can_read(actor, channel_id):
        raise LookupError("没有这个私聊")
    return payload


def _team_response(response):
    return _error(404, "not_found", "没有这个频道") if response is None else response


async def _issue_chat_call(request, org_id, action):
    result = await _team_call(request, org_id, lambda _, actor: action(
        app_issue_chat.IssueChat(_pkg()._root(org_id)), actor))
    if isinstance(result, Response):
        result.headers["Cache-Control"] = "no-store"
        return result
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


def _team_receipt(action):
    action()
    return Response(status_code=204)


class _AgentChannel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channelId: str
    autoReply: StrictBool | None = None


class _AgentChannels(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channels: list[_AgentChannel] = Field(max_length=500)


_AUTO_REPLY_OFF = "不 @ 也回答第一期不做：频道里的 agent 只在被 @ 时回答"


_AGENT_NOT_IN_CHANNELS = "这个 agent 不能进团队频道：用本机 CLI 或连着登记项目的 agent 只在私聊里"


def _channel_agent(root: str, agent_id: str, *, agents_by_id=None, include_main: bool = False):
    """Resolve channel eligibility. The main assistant requires explicit owner enrollment."""
    if agent_id == views.main_agent_id(root):
        if include_main:
            return MAIN_CHANNEL_AGENT, None
        return None, _error(409, "agent_channels.unsupported", "主助理只能由所有者手动添加到频道")
    if agents_by_id is None:
        agents_by_id = {row["id"]: row for row in app_channels.channel_agents(root).values()}
    row = agents_by_id.get(agent_id)
    if row is None:
        return None, _error(404, "not_found", "没有这个 agent")
    if not row["callable"]:
        return None, _error(409, "agent_channels.unsupported", _AGENT_NOT_IN_CHANNELS)
    return row["handle"], None


def _channel_member_handle(root: str, agent_id: str) -> Optional[str]:
    if agent_id == views.main_agent_id(root):
        return MAIN_CHANNEL_AGENT
    return _staff_of(root, agent_id)      # 删掉的专员也能从频道拿出来


# 待批清单的组装移到了 web/app_waiting.py（收件箱的「等你处理」读同一份），这里沿用原名字
_staff_actions = app_waiting.staff_actions


_staff_proposal_approvals = app_waiting.staff_proposal_approvals


# ── 启动时读取、目前没有对应记录的列表：返回空的合法结构 ─────────────────────────

_EMPTY: Dict[str, Any] = {
    "/unread-tasks": {"tasks": []},
    "/machines/outages": {"outages": [], "targets": []},
    "/connectors": {"connections": []},
    "/skill-settings": {"agentsImprove": False},
    "/dashboards": {"home": None, "dashboards": [], "homeDashboardId": None},
}


# The client's 8 Mi UTF-16-code-unit batch budget can take three times as many UTF-8 bytes.
_MAX_WIKI_IMPORT_BYTES = 24 * 1024 * 1024 + 64 * 1024


def _wiki_for(root: str, actor):
    """这个人眼里的 Wiki（能不能写、能不能管、身份组成员映射、看得到哪些公开频道的来源）。"""
    state = MemberRegistry(root).snapshot()
    if actor.is_member and actor.id not in state["members"]:
        raise WikiError(403, "forbidden", _NOT_MEMBER)
    keys = app_members.permission_keys(root, actor)
    owner_id = views.owner_id(root)
    people = frozenset({owner_id, *state["members"]})
    known_roles = frozenset(gid for gid in state.get("groups", {}) if gid != "everyone")
    role_map: dict[str, set[str]] = {gid: set() for gid in known_roles}
    for member_id, record in state.get("members", {}).items():
        for gid in record.get("groups") or ():
            if gid in role_map:
                role_map[gid].add(member_id)
    role_members = {gid: frozenset(mids) for gid, mids in role_map.items()}
    return Wiki(
        root,
        WikiReader(
            actor,
            owner_id,
            people,
            "edit_wiki" in keys,
            "configure" in keys and not app_members.admin_blocked(actor),   # 经手机桥来的不认（ADR-039 P4）
            TeamChannels.readable_public_names(state, actor),
            known_roles=known_roles,
            role_members=role_members,
        ),
    )


# ── 话题目标的拍板人（主人 2026-11-23 定，2026-12-10 并进话题时只留拍板人）──

def _mission_people(drafts):
    from src.workflow.members.mission_runs import MissionPeople, MissionRuns
    return MissionPeople(MissionRuns(drafts))


async def _note_goal_message(request: Request, org_id: str, message: Dict[str, Any], *,
                             wake: bool = True) -> Optional[str]:
    """有人在设了目标的话题里发了一条（ADR-038 第 7 步）。目标正在推进时：
    - 拍板人（成员要还能叫这个 agent）说的、而且 agent 正闲着、没在等拍板或验收：马上请它接着做下一步；
    - 不管谁说的，都不再另派一件去叫负责的 agent（它下一步会读到这条），返回它的 handle 让调用方跳过。
    其他时候（还没开始、暂停、等收尾）照常：@ 它就是普通的叫 agent。wake=False（同一条消息重发）只判断要不要跳过。"""
    thread = message.get("threadId")
    if not thread:
        return None
    root = _pkg()._root(org_id)
    actor = member_auth.principal(request, root)

    def look():
        from src.web import app_members
        from src.workflow.members.mission_drafts import MissionDrafts
        from src.workflow.members.mission_runs import MissionRuns
        from src.workflow.members.registry import Missing
        drafts = MissionDrafts(app_channels.channels(root))
        try:
            row = drafts.get(actor, thread, by_thread=True)
        except Missing:
            return None, None
        if row["current_status"] != "active":
            return None, None
        wakes = wake and _mission_people(drafts).wakes(actor, row["id"])
        if wakes and actor.is_member and (
                not drafts.channels.can_call_agents(actor, row["channel_id"])
                or app_members.usable_level(root, row["staff_id"], actor) == "none"):
            wakes = False
        claimed = MissionRuns(drafts).claim_next(row["id"], "message") if wakes else None
        return row, claimed

    try:
        row, claimed = await asyncio.to_thread(look)
    except Exception:  # noqa: BLE001 —— 消息已经发出，接不上目标不能让发消息报错
        logging.getLogger(__name__).warning("话题目标没能接上这条消息", exc_info=True)
        return None
    if row is None:
        return None
    if claimed:
        from src.web import app_missions
        try:
            await _pkg()._dispatch_ready(root)
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).info("主要聊天没能登记", exc_info=True)
        await app_missions.dispatch(root, row["id"], claimed, "message")
    return row["staff_id"]


def _no_store(value: Any) -> JSONResponse:
    return JSONResponse(value, headers={"Cache-Control": "no-store"})


_MAX_VOICE_BODY = app_voice.MAX_UPLOAD_BYTES + 64 * 1024


async def _sidebar(org_id: str, request: Request, change):
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    try:
        return await asyncio.to_thread(change, root, who.id)
    except (ValueError, OSError) as error:
        return _error(400, "invalid", str(error))


# ── 记忆、例行工作、技能、制品 ────────────────────────────────────────────────

def _listing(build):
    """读取现有登记；登记损坏时如实报错，不当成空表。"""
    try:
        return build()
    except (ValueError, OSError) as error:
        return _error(409, "unavailable", str(error))


async def _waiting_for(root: str, who) -> List[Dict[str, Any]]:
    """此刻等这个人决定的审批：所有者是全部待批（含专员提议），成员只有替所有者代批的那些。"""
    live = app_waiting.live_approvals(root, who)
    return live + await asyncio.to_thread(_staff_proposal_approvals, root) if who.is_owner else live


async def _owner_write(request: Request, root: str, what: str):
    """只有所有者、且是已认证的主人连接才能改的东西。"""
    if not member_auth.principal(request, root).is_owner:
        return _error(403, "forbidden", f"{what}只有所有者能改")
    if not views.owner_connection():
        return _error(403, "forbidden", f"改{what}需要已认证的主人连接")
    return None


def _known_agent(org_id: str, agent_id: str) -> bool:
    return any(agent["id"] == agent_id for agent in views.agents(_pkg()._root(org_id)))


def _staff_of(root: str, agent_id: str) -> Optional[str]:
    """界面的 agent id 对应哪个专员（含归档的和删掉的）；主助理和不认识的返回 None。"""
    from src.workflow.staff.registry import StaffRegistry
    try:
        members = StaffRegistry(root).members()
    except (OSError, ValueError):
        return None
    return next((m["id"] for m in members if views.member_agent_id(root, m["id"]) == agent_id), None)


async def _body(request: Request) -> Dict[str, Any]:
    try:
        value = await request.json()
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


async def _lifecycle(request: Request, action):
    from src.workflow.members.registry import Refused
    from src.workflow.staff.agent_lifecycle import NotAllowed
    if not app_staff.owner_proof(request):
        return _error(403, "forbidden", "管理 agent 需要所有者")
    try:
        return await asyncio.to_thread(action)
    except (NotAllowed, Refused) as error:
        return _error(403, "forbidden", str(error))
    except ValueError as error:
        return _error(422, "invalid", str(error))
    except OSError:
        return _error(409, "unavailable", "agent 登记暂时写不了")


class _PersonalCodexModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    model: str = Field(max_length=80)
    effort: str = Field(default="", max_length=12)


def _personal_codex_catalog():
    from src.agents.external_workers import personal_codex_default, personal_codex_models

    models = personal_codex_models()
    configured = personal_codex_default(models)
    return {"models": models, **({"cliDefault": configured} if configured else {})}


def _check_codex_choice(choice, catalog):
    model = choice.model or catalog.get("cliDefault", {}).get("model")
    selected = next((row for row in catalog["models"] if row["id"] == model), None)
    if choice.model and selected is None:
        raise ValueError("请选择本机 Codex CLI 提供的模型")
    if choice.effort and (selected is None or choice.effort not in selected["efforts"]):
        raise ValueError("请选择该模型支持的推理强度")


def _local_personal_codex_owner(root: str, request: HTTPConnection) -> bool:
    from src.web.routers.computers import direct_local_request, has_computer_owner_proof

    return (direct_local_request(request) and member_auth.principal(request, root).is_owner
            and has_computer_owner_proof(request))


def _personal_codex_member(root: str, agent_id: str):
    from src.workflow.staff.initiators import require_personal_codex_owner
    from src.workflow.staff.registry import StaffRegistry
    from src.workflow.staff.roles import personal_codex_role

    staff_id = _staff_of(root, agent_id)
    if staff_id is None:
        raise ValueError("没有这个个人 Codex")
    registry = StaffRegistry(root)
    member = registry.member(staff_id)
    role = registry.role(member["role"])
    if member["engine"] != "codex" or member["status"] != "active" or not personal_codex_role(role):
        raise ValueError("没有这个个人 Codex")
    return member, require_personal_codex_owner(root, role)


def _personal_codex_sessions(root: str, agent_id: str):
    from src.workflow.staff.personal_codex_sessions import PersonalCodexSessions

    member, owner = _personal_codex_member(root, agent_id)
    return member, PersonalCodexSessions(root, member["id"], owner)


def _open_codex_dm(root: str, agent_id: str, session_id: str | None = None) -> JSONResponse:
    member, sessions = _personal_codex_sessions(root, agent_id)
    session = sessions.session() if session_id is None else sessions.session(session_id)
    dm = views.member_dm(root, member["id"], codex_session=session.id)
    return _no_store({"channelId": dm["channelId"], "dm": dm, "codexSession": session.view()})
