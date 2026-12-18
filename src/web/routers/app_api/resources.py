"""收件箱、记忆/例行/技能/制品、用量、例行提议、例行 webhook 与写入操作路由。"""
from __future__ import annotations

import asyncio
import json
import os
from typing import Any, Dict, Literal, Optional
from fastapi import Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from src.gateway.mobile_devices import PushCategory
from src.utils.home_maintenance import HomeMaintenanceError, home_maintenance
from src.web import app_views as views
from src.web import app_channels, app_members, app_notice_inbox, app_prefs, app_schedule, app_staff, member_auth
from src.workflow.members.channels import ChannelAgentAskConflict, is_team_channel
from src.workflow.members.registry import Damaged, MemberRegistry, Refused, is_member_id
from ._common import (
    _via_bridge,
    _NEEDS_OWNER,
    _NOT_MEMBER,
    _ORG,
    _admin,
    _body,
    _channel_agent,
    _error,
    _known_agent,
    _listing,
    _member_may,
    _members_call,
    _origin,
    _owner_write,
    _pkg,
    _staff_of,
    _team_call,
    _waiting_for,
    _who,
)

router = member_auth.MemberAPIRouter()


@router.get(_ORG + "/agents/{agent_id}/memories", member=member_auth.empty({'memories': []}))
async def agent_memories(org_id: str, agent_id: str):
    if not _known_agent(org_id, agent_id):
        return _error(404, "not_found", "没有这个角色")
    return _listing(lambda: {"memories": views.memories(_pkg()._root(org_id), agent_id)})


@router.get(_ORG + "/memories", member=member_auth.empty({'memories': []}))
async def all_memories(org_id: str):
    root = _pkg()._root(org_id)
    return _listing(lambda: {"memories": views.memories(root, views.main_agent_id(root))})


_INBOX = _ORG + "/notifications"


class _AuditRetention(BaseModel):
    model_config = ConfigDict(extra="forbid")
    months: StrictInt


class _AgentCreationAsk(BaseModel):
    model_config = ConfigDict(extra="forbid")
    what: Literal["create_agents"]


class _ChannelAgentAsk(BaseModel):
    model_config = ConfigDict(extra="forbid")
    what: Literal["channel_agent"]
    channelId: str = Field(min_length=1, max_length=128)
    agentId: str = Field(min_length=1, max_length=128)


class _WebhookAsk(BaseModel):
    model_config = ConfigDict(extra="forbid")
    what: Literal["webhook"]
    provider: Literal["github", "sentry"]


@router.post(_ORG + "/admin-asks", member=member_auth.ALLOW)
async def ask_owner(org_id: str, body: _AgentCreationAsk | _ChannelAgentAsk | _WebhookAsk, request: Request):
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None or not who.is_member or not views.owner_connection():
        return _error(403, "forbidden", "只有当前在册成员能向所有者发送申请")
    if isinstance(body, _WebhookAsk):
        # 服务级 webhook 这里没有，所有者也接不了：不发一条做不到的申请
        return _error(409, "webhooks.unavailable", "这里还没有按 GitHub / Sentry 事件触发的例行工作，所有者也接不了")

    def submit():
        if isinstance(body, _AgentCreationAsk):
            MemberRegistry(root).request_agent_creation(who)
            return None
        if not is_team_channel(body.channelId):
            return _error(404, "not_found", "没有这个频道")
        if app_members.member_staff(root, who, body.agentId) is None:
            return _error(404, "not_found", "没有这个 agent")
        staff, refused = _channel_agent(root, body.agentId)
        if refused is not None:
            return refused
        try:
            app_channels.channels(root).request_agent(who, body.channelId, staff)
        except ChannelAgentAskConflict as error:
            return _error(409, "channel_agent_ask.conflict", str(error))
        return None

    result = await _members_call(submit, write=True)
    return result if isinstance(result, JSONResponse) else {"sent": 1}


class _ReadNotice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    read: StrictBool


class _DoneNotice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    done: StrictBool


class _SnoozeNotice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    until: str | None


class _InboxFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filter: app_notice_inbox.NoticeFilter = "all"


async def _notifications_call(request: Request, org_id: str, action, *, write=False):
    """收件箱按调用人分流（ADR-032）：所有者读原台账，成员只读写他自己的那一份。

    ``action(root, member_id, extra)``：所有者时 member_id 是 None。成员在登记处被移出后立即读不到。
    ``extra`` 带审批、提及及其状态写入口，以及由原卡实时算出的工作待办。"""
    from src.utils.home_maintenance import HomeMaintenanceError
    from src.web.app_mentions import MentionsUnavailable

    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    if who.is_owner and write and (not views.owner_connection() or not app_staff.owner_proof(request)):
        return _error(403, "owner_proof_required", "更新通知需要已认证的同源会话")
    if not who.is_owner and not who.is_member:
        return _error(403, "forbidden", "收件箱需要已认证的空间成员")
    waiting = await _waiting_for(root, who)

    def run():
        from src.web import app_mentions, app_proposals, app_work_inbox
        mentions = app_mentions.items(root, who)
        # 待审的改进建议也是「等你处理」（UI 2.0 决定 6）；和工作待办一样现算，只能在原处决定
        work = app_work_inbox.items(root, who) + app_proposals.waiting_items(root, who)

        def call(member, state=None):
            return action(root, member, {"waiting": waiting, "mentions": mentions, "work": work,
                                        "save_mentions": lambda changed, field: app_mentions.save(
                                            root, who, changed, field, state=state)})

        if who.is_owner:
            return call(None)
        with MemberRegistry(root).while_actor_current(who) as state:
            return call(who.id, state)

    bridged = _via_bridge(request)          # 经手机桥来的成员看不到要他验收的别人的工作（ADR-039 P4）
    try:
        result = await asyncio.to_thread(app_members.without_member_admin, bridged, run)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
    except Refused:
        return _error(403, "forbidden", "只有在册成员能查看自己的收件箱")
    except Damaged:
        return _error(409, "unavailable", "成员登记暂时读不出来")
    except app_notice_inbox.NoticeMissing as error:
        return _error(404, "not_found", str(error))
    except (app_notice_inbox.InboxUnavailable, MentionsUnavailable, HomeMaintenanceError, OSError):
        return _error(409, "unavailable", "无法读取或保存通知状态")
    except ValueError as error:
        return _error(400, "invalid", str(error))


class _NoticePreferenceChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    category: PushCategory
    on: bool


async def _member_notification_preferences(root: str, who, body: Optional[Dict[str, Any]], refused):
    """成员自己的手机推送设置（ADR-033 第 5 条）。成员还不能登记手机的服务上照旧给空的。"""
    from src.gateway import mobile_push
    from src.gateway.mobile_devices import MobileStoreError
    from src.web import app_member_devices, app_member_push
    from src.workflow.members.personal_space import SpaceUnavailable
    from src.workflow.members.phone_push_prefs import PrefsDamaged
    if not mobile_push.configured() or app_member_devices.phone_origin() is None or not is_member_id(who.id):
        if body is not None:
            return refused(409, "unavailable", "此工作区还不能给成员的手机推送")
        return {"categories": [], "phones": 0}
    try:
        if body is None:
            return await asyncio.to_thread(app_member_push.preferences, root, who.id)
        return await asyncio.to_thread(app_member_push.change, root, who, body)
    except Refused:
        return refused(403, "forbidden", _NOT_MEMBER)
    except (PrefsDamaged, SpaceUnavailable, MobileStoreError, OSError):
        return refused(409, "unavailable", "无法读取或保存你的手机通知设置")
    except ValueError as error:
        return refused(400, "invalid", str(error))


async def _notification_preferences(
    org_id: str, request: Request, response: Response, change: _NoticePreferenceChange | None = None,
    member_body: Optional[Dict[str, Any]] = None, member_change: bool = False,
):
    from src.gateway import mobile_push
    from src.gateway.mobile_devices import MobileDevices, MobileStoreError

    def refused(status: int, code: str, message: str) -> JSONResponse:
        error = _error(status, code, message)
        error.headers["Cache-Control"] = "no-store"
        return error

    root = _pkg()._root(org_id)
    who = _who(request, root)
    response.headers["Cache-Control"] = "no-store"
    if who is None or (who.is_owner and not app_staff.owner_proof(request)):
        return refused(403, "forbidden", "通知设置需要已认证的空间成员")
    if not who.is_owner:
        return await _member_notification_preferences(root, who, member_body if member_change else None, refused)
    if member_change:
        try:
            change = _NoticePreferenceChange.model_validate(member_body)
        except ValueError:
            return refused(422, "invalid", "只能开关这台服务器会推的类别")
    if not mobile_push.configured():
        if change is not None:
            return refused(409, "unavailable", "此工作区尚未配置手机推送")
        return {"categories": [], "phones": 0}

    def snapshot():
        store = MobileDevices(root)
        if change is None:
            phones = len(store.push_targets())
            prefs = store.push_preferences()
        else:
            with home_maintenance(root):
                phones = len(store.push_targets())
                prefs = store.set_push_preference(change.category, change.on)
        return {"categories": [{"id": name, "on": enabled} for name, enabled in prefs.items()],
                "phones": phones}

    try:
        return await asyncio.to_thread(snapshot)
    except (MobileStoreError, HomeMaintenanceError, OSError):
        message = "无法读取手机通知登记" if change is None else "无法保存手机通知设置"
        return refused(409, "unavailable", message)


@router.get(_ORG + "/notification-prefs", member=member_auth.ALLOW)
async def notification_preferences(org_id: str, request: Request, response: Response):
    return await _notification_preferences(org_id, request, response)


@router.put(_ORG + "/notification-prefs", member=member_auth.ALLOW)
async def set_notification_preference(org_id: str, request: Request, response: Response):
    body = await _body(request)
    if not isinstance(body, dict):
        return _error(422, "invalid", "需要 JSON 对象")
    return await _notification_preferences(org_id, request, response, member_body=body, member_change=True)


@router.get(_INBOX, member=member_auth.ALLOW)
async def notifications(
    org_id: str,
    request: Request,
    filter_name: app_notice_inbox.NoticeFilter | Literal[""] = Query("all", alias="filter"),
    cursor: int = Query(0, ge=0),
    limit: int = 50,
):
    return await _notifications_call(request, org_id, lambda root, member, extra: app_notice_inbox.page(
        root, filter_name or "all", cursor, max(1, min(limit, 100)), member_id=member, waiting=extra["waiting"],
        mentions=extra["mentions"], work=extra["work"]))


@router.get(_INBOX + "/count", member=member_auth.ALLOW)
async def notifications_count(org_id: str, request: Request):
    return await _notifications_call(request, org_id, lambda root, member, extra: app_notice_inbox.count(
        root, member_id=member, waiting=extra["waiting"], mentions=extra["mentions"], work=extra["work"]))


@router.post(_INBOX + "/{notice_id}/read", member=member_auth.ALLOW)
async def read_notice(org_id: str, notice_id: str, body: _ReadNotice, request: Request):
    return await _notifications_call(request, org_id, lambda root, member, extra: app_notice_inbox.set_status(
        root, notice_id, "read", body.read, member_id=member, **extra), write=True)


@router.post(_INBOX + "/{notice_id}/done", member=member_auth.ALLOW)
async def done_notice(org_id: str, notice_id: str, body: _DoneNotice, request: Request):
    return await _notifications_call(request, org_id, lambda root, member, extra: app_notice_inbox.set_status(
        root, notice_id, "done", body.done, member_id=member, **extra), write=True)


@router.post(_INBOX + "/{notice_id}/snooze", member=member_auth.ALLOW)
async def snooze_notice(org_id: str, notice_id: str, body: _SnoozeNotice, request: Request):
    return await _notifications_call(request, org_id, lambda root, member, extra: app_notice_inbox.set_status(
        root, notice_id, "snooze", app_notice_inbox.snooze_time(body.until), member_id=member, **extra),
        write=True)


class _MentionAction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["follow_up", "accept", "decline", "resolve", "reopen"]
    expectedRevision: int = Field(ge=1)
    clientId: str = Field(min_length=1, max_length=120)


_MENTION_REQUEST = _ORG + "/mention-requests/{request_id}"


def _mention_response(result):
    response = result if isinstance(result, Response) else JSONResponse(result)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get(_MENTION_REQUEST, member=member_auth.ALLOW)
async def mention_request(org_id: str, request_id: str, request: Request):
    result = await _team_call(request, org_id, lambda service, actor: service.person_mentions.detail(actor, request_id))
    return _mention_response(result)


@router.post(_MENTION_REQUEST + "/actions", member=member_auth.ALLOW)
async def mention_request_action(org_id: str, request_id: str, body: _MentionAction, request: Request):
    result = await _team_call(request, org_id, lambda service, actor: service.person_mentions.action(
        actor, request_id, body.action, body.expectedRevision, body.clientId))
    return _mention_response(result)


@router.post(_MENTION_REQUEST + "/draft", member=member_auth.ALLOW)
async def mention_request_draft(org_id: str, request_id: str, request: Request):
    from src.web import app_member_assistant

    async def current():
        return await _team_call(request, org_id, lambda service, actor: (
            actor, service.person_mentions.detail(actor, request_id)))

    before = await current()
    if isinstance(before, Response):
        return _mention_response(before)
    actor, detail = before
    if not detail["canDraft"]:
        return _mention_response(_error(503, "mention.draft_unavailable", "暂时无法准备草稿，你仍可以查看依据"))
    try:
        draft = await app_member_assistant.draft_mention_reply(_pkg()._root(org_id), actor, detail)
    except app_member_assistant.Unavailable as error:
        return _mention_response(_error(503, "mention.draft_unavailable", str(error)))
    after = await current()
    if isinstance(after, Response):
        return _mention_response(after)
    if before != after:
        return _mention_response(_error(409, "mention.draft_changed", "请求或依据已更新，请刷新后重试"))
    return _mention_response({"draft": draft})


_PROGRESS_WORK = _ORG + "/channels/{channel_id}/work/{work_ref}"


class _ProgressPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool
    expectedRevision: int = Field(ge=0)
    days: int = Field(default=7, ge=1, le=30)


class _ProgressQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    personId: str = Field(min_length=1, max_length=120)
    clientId: str = Field(min_length=1, max_length=120)


def _check_progress_actor(request, actor):
    from src.workflow.members.person_mentions import MentionConflict

    if request.headers.get("x-vortoone-expected-author-id", actor.id) != actor.id:
        raise MentionConflict("登录账号已经更换，请切回原账号")


@router.get(_PROGRESS_WORK + "/progress-policy", member=member_auth.ALLOW)
async def progress_policy(org_id: str, channel_id: str, work_ref: str, request: Request):
    from src.workflow.members.person_mention_proxy import ProgressProxy

    result = await _team_call(request, org_id, lambda service, actor: ProgressProxy(service).policy(
        actor, channel_id, work_ref), channel_id=channel_id)
    return _mention_response(result if result is not None else _error(404, "not_found", "没有这个频道"))


@router.put(_PROGRESS_WORK + "/progress-policy", member=member_auth.ALLOW)
async def set_progress_policy(org_id: str, channel_id: str, work_ref: str, body: _ProgressPolicy, request: Request):
    from src.workflow.members.person_mention_proxy import ProgressProxy

    def change(service, actor):
        _check_progress_actor(request, actor)
        return ProgressProxy(service).policy(actor, channel_id, work_ref, allow=body.enabled,
                                             expected=body.expectedRevision, days=body.days)

    result = await _team_call(request, org_id, change, channel_id=channel_id)
    return _mention_response(result if result is not None else _error(404, "not_found", "没有这个频道"))


@router.post(_PROGRESS_WORK + "/progress-query", member=member_auth.ALLOW)
async def query_work_progress(org_id: str, channel_id: str, work_ref: str, body: _ProgressQuery, request: Request):
    from src.workflow.members.person_mention_proxy import ProgressProxy

    def post(service, actor):
        _check_progress_actor(request, actor)
        return ProgressProxy(service).request(actor, channel_id, work_ref, body.personId, body.clientId)

    posted = await _team_call(request, org_id, post, channel_id=channel_id)
    if not isinstance(posted, tuple):
        return _mention_response(posted if posted is not None else _error(404, "not_found", "没有这个频道"))
    message, request_id = posted
    reply = await _team_call(request, org_id, lambda service, actor: ProgressProxy(service).publish(
        actor, channel_id, request_id), channel_id=channel_id) if request_id else None
    return _mention_response({"message": message, **({"reply": reply} if isinstance(reply, dict) else {})})


class _NoticeFeedback(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: Literal["less", "sooner"] | None


@router.post(_INBOX + "/{notice_id}/feedback")
async def notice_feedback(org_id: str, notice_id: str, body: _NoticeFeedback, request: Request):
    """所有者对一条通知的提醒反馈（「这类不用提醒我」「应该早点告诉我」）。只用来校准决策模型，不改提醒。"""
    from src.web import app_notice_feedback
    root = _pkg()._root(org_id)
    if not member_auth.principal(request, root).is_owner:
        return _error(403, "forbidden", "只有所有者能给提醒反馈")
    if not views.owner_connection() or not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "提醒反馈需要已认证的同源会话")
    try:
        return await asyncio.to_thread(app_notice_inbox.give_feedback, root, notice_id, body.value)
    except app_notice_inbox.NoticeMissing as error:
        return _error(404, "not_found", str(error))
    except (app_notice_feedback.FeedbackUnavailable, app_notice_inbox.InboxUnavailable, OSError):
        return _error(409, "unavailable", "无法保存提醒反馈")


@router.post(_INBOX + "/read-all", member=member_auth.ALLOW)
async def read_all_notices(org_id: str, body: _InboxFilter, request: Request):
    return await _notifications_call(request, org_id, lambda root, member, extra: app_notice_inbox.clear(
        root, body.filter, done=False, member_id=member, mentions=extra["mentions"],
        save_mentions=extra["save_mentions"]), write=True)


@router.post(_INBOX + "/done-all", member=member_auth.ALLOW)
async def done_all_notices(org_id: str, body: _InboxFilter, request: Request):
    return await _notifications_call(request, org_id, lambda root, member, extra: app_notice_inbox.clear(
        root, body.filter, done=True, member_id=member, mentions=extra["mentions"],
        save_mentions=extra["save_mentions"]), write=True)


@router.get(_ORG + "/runs", member=member_auth.empty({'runs': []}))
async def runs(org_id: str, agentId: str = "", limit: int = 50):  # noqa: N803 —— 界面的查询参数名
    root = _pkg()._root(org_id)
    return _listing(lambda: {"runs": views.runs(root, agent_id=agentId, limit=limit)})


@router.get(_ORG + "/runs/{run_id}")
async def run_detail(org_id: str, run_id: str):
    """一件事的详情。专员的过程只留在任务台账的进度尾部（主人在「输出」里看），这里没有逐步记录，``steps`` 为空。"""
    root = _pkg()._root(org_id)

    def read():
        row = next((item for item in views.runs(root, limit=200) if item["id"] == run_id), None)
        return None if row is None else {"run": row, "steps": []}
    result = await asyncio.to_thread(read)
    return result if result is not None else _error(404, "not_found", "没有这件事")


def _audit_scope(request: Request, root: str):
    """谁能看（也就能导出）审计、看多少：所有者（要所有者证明）看全部，持有「看审计」的成员和经手机桥的所有者
    只看团队审计（ADR-039 决定 7、第 4 步）。返回 ``(who, personal)``，不能看就返回错误应答。"""
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    personal = who.is_owner and not _via_bridge(request)
    if personal and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "查看审计记录需要已认证的所有者")
    if not personal and not _member_may(request, root, who, "space.view_audit"):
        return _error(403, "forbidden", "这一页要有「看审计」权限")
    return who, personal


def _audit_people(root: str) -> Dict[str, Any]:
    """审计行里要用的名字：所有者、主助理、各个 agent 与成员。"""
    me = views.me(root)["user"]
    main = views.main_agent_id(root)
    everyone = views.agents(root)
    agent = next((item for item in everyone if item["id"] == main), {})
    return {"owner": {"id": me["id"], "name": me["name"]}, "agent": {"id": main, "name": agent.get("name")},
            "agents": {item["handle"]: {"id": item["id"], "name": item["name"]} for item in everyone},
            "people": {row["userId"]: row["name"] for row in app_members.members(root)}}


@router.get(_ORG + "/audit/export", member=member_auth.ALLOW)
async def audit_export(org_id: str, request: Request, format: str = "csv", since: str = "", until: str = "",  # noqa: A002
                       actorType: str = "", actorId: str = "", via: str = "", outcome: str = "",  # noqa: N803
                       kind: str = ""):
    """导出一段时间的审计（CSV 或 JSON Lines）。能看审计的就能导出、范围同审计页；每次导出本身也记一笔团队审计
    （时间段、格式、条数，不记内容）。超过上限截断时应答头 ``X-Audit-Export`` 是 ``truncated``。"""
    from src.web import app_audit
    root = _pkg()._root(org_id)
    scope = _audit_scope(request, root)
    if isinstance(scope, Response):
        return scope
    who, personal = scope

    def read():
        made = app_audit.export(root, **_audit_people(root), fmt=format, since=since, until=until,
                                actor_type=actorType, actor_id=actorId, via=via, outcome=outcome, kind=kind,
                                personal=personal)
        app_audit.record(root, who.id if who.is_member else views.owner_id(root), by_member=who.is_member,
                         action="audit.exported", extra={"export": {
                             "since": made["since"], "until": made["until"], "format": format,
                             "rows": made["rows"], "scope": "all" if personal else "team"}})
        return made
    try:
        made = await asyncio.to_thread(read)
    except app_audit.AuditQueryError as error:
        return _error(400, "invalid", str(error))
    kind_of = "text/csv; charset=utf-8" if format == "csv" else "application/x-ndjson; charset=utf-8"
    name = f"audit-{made['since']}-to-{made['until']}.{'csv' if format == 'csv' else 'jsonl'}"
    return Response(made["body"], media_type=kind_of, headers={
        "Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="{name}"',
        "X-Audit-Export": made["status"], "Access-Control-Expose-Headers": "X-Audit-Export"})


@router.get(_ORG + "/audit/retention", member=member_auth.ALLOW)
async def audit_retention(org_id: str, request: Request):
    """审计保留多久。能看审计的都能看；``canChange`` 只有所有者是真。"""
    from src.gateway import audit as ledger
    root = _pkg()._root(org_id)
    scope = _audit_scope(request, root)
    if isinstance(scope, Response):
        return scope
    _who_, personal = scope
    result = await asyncio.to_thread(ledger.retention, root)
    return JSONResponse({**result, "canChange": personal}, headers={"Cache-Control": "no-store"})


@router.put(_ORG + "/audit/retention", member=member_auth.ALLOW)
async def set_audit_retention(org_id: str, body: _AuditRetention, request: Request):
    """所有者改审计保留月数（主人 2026-12-14 定：6 个月到 7 年）。要所有者证明，手机上不能改；记一笔团队审计。
    缩短不当场删，超出的归档在下一次按月轮转时才清掉。"""
    from src.gateway import audit as ledger
    from src.web import app_audit
    root = _pkg()._root(org_id)
    scope = _audit_scope(request, root)
    if isinstance(scope, Response):
        return scope
    _who_, personal = scope
    if not personal:
        return _error(403, "forbidden", "只有所有者能改审计保留期限")
    months = body.months

    def change():
        before = ledger.retention(root)["months"]
        result = ledger.set_retention(root, months)
        if result["months"] != before:
            app_audit.record(root, views.owner_id(root), by_member=False, action="audit.retention_set",
                             extra={"retention": {"from": before, "to": result["months"]}})
        return result
    try:
        result = await asyncio.to_thread(change)
    except ValueError as error:
        return _error(400, "invalid", str(error))
    except OSError:
        return _error(409, "unavailable", "保留期限没存上，稍后再试")
    return JSONResponse({**result, "canChange": True}, headers={"Cache-Control": "no-store"})


@router.get(_ORG + "/audit", member=member_auth.ALLOW)
async def audit(org_id: str, request: Request, actorType: str = "", actorId: str = "",  # noqa: N803 —— 界面的查询参数名
                via: str = "", outcome: str = "", waiting: str = "", kind: str = "", before: str = "",
                limit: int | None = None):
    """审计页：共享审计台账的投影（ADR-039 决定 7）。

    所有者（要所有者证明）看全部；持有「看审计」（``space.view_audit``）的成员只看团队审计，也就是管理动作，
    看不到工具调用和确认门的决定：那些参数里有主人对话里的路径和命令。手机上（经手机桥）所有者也只看团队审计
    （ADR-039 第 4 步）。"""
    from src.web import app_audit
    root = _pkg()._root(org_id)
    scope = _audit_scope(request, root)
    if isinstance(scope, Response):
        return scope
    _who_, personal = scope

    def read():
        return app_audit.page(root, **_audit_people(root), actor_type=actorType, actor_id=actorId, via=via,
                              outcome=outcome, waiting=waiting == "true", kind=kind, before=before, limit=limit,
                              personal=personal)
    try:
        result = await asyncio.to_thread(read)
    except app_audit.AuditQueryError as error:
        return _error(400, "invalid", str(error))
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get(_ORG + "/search", member=member_auth.ALLOW)
async def search(org_id: str, request: Request, q: str = "", kinds: str = "", limit: int | None = None):
    """搜索：团队频道消息与任务卡片，各按调用人能看到的范围（见 app_search 的说明）。"""
    from src.web import app_search
    filters = {key: request.query_params.get(key, "") for key in (
        "in", "fromUsers", "fromAgents", "mentionsUsers", "mentionsAgents", "has", "author", "pinned", "after",
        "before", "sort")}
    try:
        parsed = app_search.parse(q=q, kinds=kinds, limit=limit, **filters)
    except app_search.SearchQueryError as error:
        return _error(400, "invalid", str(error))
    root = _pkg()._root(org_id)
    result = await _team_call(request, org_id, lambda service, actor:
                              {"hits": app_search.query(root, service, actor, parsed)})
    return JSONResponse(result, headers={"Cache-Control": "no-store"}) if isinstance(result, dict) else result


async def _question_reply(request: Request, org_id: str, question_id: str, answer):
    """专员问的问题：只有被问的那个人能回答或跳过；回答后按返工路径接着做下一轮。"""
    from src.workflow.staff import questions
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if who.is_owner and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", _NEEDS_OWNER)

    def run():
        task, item = questions.respond(root, question_id, None if who.is_owner else who.id, answer)
        view = task.to_dict()
        member = str(task.collaboration["dispatch"]["member"])
        carrier = views.message_id(task.id, "assistant", item["round"])
        return views.staff_question(root, member, view, item, carrier)
    try:
        await _pkg()._dispatch_ready(root)
        return run()          # 接着做会把事交进执行池，只能在事件循环线程里登记
    except questions.QuestionMissing as error:
        return _error(404, "not_found", str(error))
    except questions.QuestionError as error:
        ended = str(error) in {"这个问题已经回答过了", "agent 已经不在等这个回答"}
        return _error(409 if ended else 400, "question.ended" if ended else "invalid", str(error))
    except (ValueError, OSError) as error:
        return _error(409, "staff_unavailable", str(error))


@router.post(_ORG + "/questions/{question_id}/answer", member=member_auth.ALLOW)
async def answer_question(org_id: str, question_id: str, request: Request):
    body = await _body(request)
    value = body.get("choice", body.get("text")) if isinstance(body, dict) else None
    if not isinstance(value, str):
        return _error(400, "invalid", "回答要是文字")
    return await _question_reply(request, org_id, question_id, value)


@router.post(_ORG + "/questions/{question_id}/dismiss", member=member_auth.ALLOW)
async def dismiss_question(org_id: str, question_id: str, request: Request):
    return await _question_reply(request, org_id, question_id, None)


# ── 用量页（主人 2026-11-23 定：按价格折成美元、可给成员设上限）──────────────────────

async def _usage_call(org_id: str, request: Request, action, *, members: bool = False, read: bool = False):
    """用量接口的共同关卡（ADR-039 第 2 步第 2 批）。

    所有者（要所有者证明）看全部、能改；read 为真时，持有「看用量」（``space.view_usage``）的成员也看全部，
    含金额；members 为真时，其余成员也能进，处理函数只给他自己的。改上限、答复加额度、停掉排队的事
    仍只认所有者（read 为假）。处理函数收到 ``(root, who, sees_all)``。"""
    from src.workflow.members.registry import Damaged, Missing, Refused
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    owner = who.is_owner
    if owner and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "看用量需要已认证的所有者")
    sees_all = owner or (read and _member_may(request, root, who, "space.view_usage"))
    if not sees_all and not members:
        return _error(403, "forbidden", "这一页要有「看用量」权限")
    try:
        result = await asyncio.to_thread(action, root, who, sees_all)
    except Refused as error:
        return _error(403, "forbidden", str(error))
    except (Missing, LookupError) as error:
        return _error(404, "not_found", str(error))
    except (Damaged, OSError):
        return _error(409, "unavailable", "用量或成员登记读不出来")
    except ValueError as error:
        return _error(400, "invalid", str(error))
    if isinstance(result, Response):
        result.headers["Cache-Control"] = "no-store"
        return result
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get(_ORG + "/usage/report", member=member_auth.ALLOW)
async def usage_report(org_id: str, request: Request, since: str = Query("", max_length=40)):
    from src.web import app_usage
    return await _usage_call(org_id, request, lambda root, who, _all: app_usage.report(root, since), read=True)


@router.get(_ORG + "/usage/weekly", member=member_auth.ALLOW)
async def usage_weekly(org_id: str, request: Request, week: str = Query("", max_length=10)):
    """每周用量报告（ADR-038 第 5 节第 13 条）：各频道、各角色、各家引擎，频道上限，到点作废的订阅额度。"""
    from src.web import app_usage
    return await _usage_call(org_id, request, lambda root, who, _all: app_usage.weekly(root, week), read=True)


@router.get(_ORG + "/usage/plans", member=member_auth.ALLOW)
async def usage_plans(org_id: str, request: Request):
    from src.web import app_usage
    return await _usage_call(org_id, request, lambda root, who, _all: app_usage.plans(root), read=True)


@router.get(_ORG + "/usage/people", member=member_auth.ALLOW)
async def usage_people(org_id: str, request: Request, month: str = Query("", max_length=10)):
    from src.web import app_usage
    return await _usage_call(org_id, request, lambda root, who, _all: app_usage.people(root, month), read=True)


@router.get(_ORG + "/usage/people/{user_id}", member=member_auth.ALLOW)
async def usage_person(org_id: str, user_id: str, request: Request, month: str = Query("", max_length=10)):
    """所有者看任何人（带金额）；成员只看自己（占上限的百分比）。"""
    from src.web import app_usage

    def read(root, who, sees_all):
        if not sees_all and who.id != user_id:
            return _error(403, "forbidden", "只能看自己的用量")
        found = app_usage.person(root, user_id, money=sees_all, month=month)
        return found if found is not None else _error(404, "not_found", "没有这个人")

    return await _usage_call(org_id, request, read, members=True, read=True)


@router.get(_ORG + "/usage/limits", member=member_auth.ALLOW)
async def usage_limits(org_id: str, request: Request):
    from src.workflow.members.registry import MemberRegistry
    from src.workflow import usage_month

    def read(root, who, _all):
        current = usage_month.limits(MemberRegistry(root))
        return {"defaultUsd": current.get("defaultUsd"), "roles": dict(current.get("roles") or {}),
                "people": dict(current.get("people") or {}), "onLimit": current.get("onLimit", "block"),
                "warn": bool(current.get("warn", True)), "channels": dict(current.get("channels") or {})}

    return await _usage_call(org_id, request, read, read=True)


@router.put(_ORG + "/usage/limits")
async def set_usage_limits(org_id: str, body: Dict[str, Any], request: Request):
    from src.workflow.members.registry import MemberRegistry
    from src.workflow import usage_month

    def write(root, who, _all):
        current = usage_month.set_limits(MemberRegistry(root), who, body)
        return {"defaultUsd": current.get("defaultUsd"), "roles": dict(current.get("roles") or {}),
                "people": dict(current.get("people") or {}), "onLimit": current.get("onLimit", "block"),
                "warn": bool(current.get("warn", True)), "channels": dict(current.get("channels") or {})}

    return await _usage_call(org_id, request, write)


@router.post(_ORG + "/usage/limits/request", member=member_auth.ALLOW)
async def request_more_usage(org_id: str, request: Request):
    """成员申请这个月加额度（所有者在用量页看到并答复）。"""
    from src.workflow.members.registry import MemberRegistry
    from src.workflow import usage_month

    def ask(root, who, _all):
        if who.is_owner:
            return _error(409, "usage.owner", "所有者不用申请")
        return {"requestedAt": usage_month.ask_more(MemberRegistry(root), who)}

    return await _usage_call(org_id, request, ask, members=True)


class _RaiseLimit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limitUsd: float = Field(ge=0, le=100000)


@router.post(_ORG + "/usage/people/{user_id}/raise", status_code=204)
async def raise_person_limit(org_id: str, user_id: str, body: _RaiseLimit, request: Request):
    from src.workflow.members.registry import MemberRegistry
    from src.workflow import usage_month
    return await _usage_call(org_id, request, lambda root, who, _all: (
        usage_month.answer(MemberRegistry(root), who, user_id, raise_to=body.limitUsd), Response(status_code=204))[1])


@router.post(_ORG + "/usage/people/{user_id}/refuse", status_code=204)
async def refuse_more_usage(org_id: str, user_id: str, request: Request):
    from src.workflow.members.registry import MemberRegistry
    from src.workflow import usage_month
    return await _usage_call(org_id, request, lambda root, who, _all: (
        usage_month.answer(MemberRegistry(root), who, user_id, raise_to=None), Response(status_code=204))[1])


@router.get(_ORG + "/agents/{agent_id}/usage", member=member_auth.ALLOW)
async def agent_plan_usage(org_id: str, agent_id: str, request: Request):
    from src.web import app_usage
    return await _usage_call(org_id, request, lambda root, who, _all: app_usage.agent_usage(root, agent_id)
                             or _error(404, "not_found", "没有这个 agent"), read=True)


@router.get(_ORG + "/agents/{agent_id}/usage-queue")
async def agent_usage_queue(org_id: str, agent_id: str, request: Request):
    from src.web import app_usage
    # 排着的事逐条列出私聊里的运行、还能停：属于「所有者看得到全部」，不随「看用量」开放。
    return await _usage_call(org_id, request, lambda root, who, _all: app_usage.usage_queue(root, agent_id)
                             or _error(404, "not_found", "没有这个 agent"))


@router.post(_ORG + "/agents/{agent_id}/usage-queue/cancel")
async def cancel_agent_usage_queue(org_id: str, agent_id: str, request: Request):
    """「都别做了」：在等额度的事全部停下（走主人的停止决定，有审计）。"""
    from src.web import app_usage
    root = _pkg()._root(org_id)
    found = await _usage_call(org_id, request, lambda root, who, _all: app_usage.usage_queue(root, agent_id)
                              or _error(404, "not_found", "没有这个 agent"))
    if found.status_code != 200:
        return found
    canceled = skipped = 0
    for row in json.loads(found.body)["rows"]:
        try:
            stopped = app_staff.stop(root, row["runId"])
        except (ValueError, OSError, LookupError):
            stopped = False
        canceled += bool(stopped)
        skipped += not stopped
    return JSONResponse({"canceled": canceled, "skipped": skipped}, headers={"Cache-Control": "no-store"})


@router.get(_ORG + "/usage", member=member_auth.empty({'usage': []}))
async def usage(org_id: str):
    root = _pkg()._root(org_id)
    return _listing(lambda: {"usage": views.usage(root)})


@router.get(_ORG + "/routines", member=member_auth.ALLOW)
async def routines(org_id: str, request: Request):
    """所有者看全部。持有「管理例行工作」的成员只看成员建的那些（ADR-039 第 2 步第 5 批），别的成员看到空表。"""
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return {"routines": []}
    if not who.is_member:
        return _listing(lambda: {"routines": views.routines(root)})
    if not _member_may(request, root, who, "roles.manage_routines"):
        return {"routines": []}

    def team():
        from src.workflow.staff.routines import Routines
        ids = {row["id"] for row in Routines(root).list() if row.get("initiator") and not row["retired"]}
        # 接手只给所有者；能管的就是这些，按钮跟 canManage 走。
        return {"routines": [{**row, "canManage": True, "canTakeOver": False}
                             for row in views.routines(root) if row["id"] in ids]}
    return _listing(team)


def _routine_actor(request: Request, root: str, routine_id: str, *, read: bool = False):
    """例行工作的管理动作（ADR-039 第 2 步第 5 批）：返回 ``(发起人, None)`` 或 ``(None, 拒绝)``。

    所有者（要所有者证明）管全部。持有「管理例行工作」（``roles.manage_routines``）的成员只管成员建的那些：
    它们带着 ``initiator``，每次运行都按创建者自己的权限核对（``Routines.check_creator``）。所有者自己的例行工作
    按所有者的权限跑（主助理、他的电脑），改它、跑它、看它的记录、拿它的 webhook 都只给所有者。"""
    from src.workflow.staff.routines import Routines
    who = _who(request, root)
    if who is None:
        return None, _error(403, "forbidden", _NOT_MEMBER)
    if not who.is_member:
        if not read and not app_staff.owner_proof(request):   # 运行记录本来就不要所有者证明
            return None, _error(403, "owner_proof_required", "例行工作的管理需要已认证的所有者")
        return who, None
    if not _member_may(request, root, who, "roles.manage_routines"):
        return None, _error(403, "forbidden", "例行工作要有「管理例行工作」权限")
    item = next((row for row in Routines(root).list() if row["id"] == routine_id and not row["retired"]), None)
    if item is None:
        return None, _error(404, "not_found", "没有这条例行工作")
    if not item.get("initiator"):
        return None, _error(403, "routine.owner_only", "所有者自己的例行工作只有所有者能动")
    return who, None


@router.get(_ORG + "/routines/{routine_id}/runs", member=member_auth.ALLOW)
async def routine_runs(org_id: str, routine_id: str, request: Request, response: Response):
    root = _pkg()._root(org_id)
    _, refused = await asyncio.to_thread(lambda: _routine_actor(request, root, routine_id, read=True))
    if refused is not None:
        return refused
    response.headers["Cache-Control"] = "no-store"

    def read():
        rows = views.routine_runs(root, routine_id)
        return {"runs": rows} if rows is not None else _error(404, "not_found", "没有这条例行工作")

    return await asyncio.to_thread(_listing, read)


def _routine_proposal_row(item: Dict[str, Any]) -> Dict[str, Any]:
    snapshot = item["snapshot"]
    data = snapshot["data"]
    return {"id": item["id"], "name": data["name"], "agentName": snapshot["member_snapshot"]["name"],
            "schedule": data["schedule"], "timezone": data["timezone"],
            "createdAt": item["created_at"], "status": item["status"]}


@router.get(_ORG + "/routines/proposals", member=member_auth.ALLOW)
async def member_routine_proposals(org_id: str, request: Request):
    """只给成员自己的提议状态，不返回所有者的审批凭证或岗位登记。"""
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None or not who.is_member:
        return _error(403, "forbidden", "需要已加入空间的成员会话")

    def read():
        from src.workflow.staff.approvals import StaffApprovals
        return {"proposals": [_routine_proposal_row(item)
                              for item in StaffApprovals(root).member_routine_proposals(who.id)]}

    return await _members_call(read)


@router.post(_ORG + "/routines/proposals", status_code=201, member=member_auth.ALLOW)
async def propose_member_routine(org_id: str, body: Dict[str, Any], request: Request):
    """成员只提交提议。发起人来自登录，排期仍须所有者按原流程批准。"""
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None or not who.is_member:
        return _error(403, "forbidden", "需要已加入空间的成员会话")
    definition = body.get("definition")
    if (set(body) != {"agentId", "definition", "reason"} or not isinstance(body["agentId"], str)
            or not isinstance(definition, dict) or "member" in definition):
        return _error(400, "invalid", "需要指定智能体、例行工作内容和提议理由")

    def propose():
        from src.gateway.main_conversation import main_chat_key
        from src.workflow.members.registry import Refused
        from src.workflow.staff.approvals import StaffApprovals
        if "manage_routines" not in app_members.permission_keys(root, who):
            raise Refused("你没有管理例行工作的权限")
        staff_id = app_members.member_staff(root, who, body["agentId"])
        if staff_id is None:
            raise LookupError("没有这个智能体")
        owner = main_chat_key(root)
        if not owner:
            raise ValueError("所有者尚未登记主要聊天，无法提交例行工作提议")
        result = StaffApprovals(root).propose(
            owner, "routine", {**definition, "member": staff_id}, body["reason"], initiator=who.id)
        return {"id": result["id"], "status": result["status"]}

    return await _members_call(propose, write=True)


def _schedule_error(error: "app_schedule.ScheduleError") -> Dict[str, Any]:
    return {"ok": False, "error": str(error), "code": error.code}


def _home_timezone(root: str, wanted: Any) -> str:
    return wanted if isinstance(wanted, str) and wanted else (views.settings(root)["timezone"] or "UTC")


@router.post(_ORG + "/routines/parse-schedule")
async def parse_schedule(org_id: str, body: Dict[str, Any]):
    root = _pkg()._root(org_id)
    try:
        info = app_schedule.parse_phrase(str(body.get("phrase") or ""), _home_timezone(root, body.get("timezone")))
    except (app_schedule.ScheduleError, ValueError) as error:
        return {"ok": False, "error": str(error)}
    return {"ok": True, "cron": info["cron"], "description": info["description"], "timezone": info["rule"]["timezone"]}


@router.post(_ORG + "/routines/parse-rule")
async def parse_rule(org_id: str, body: Dict[str, Any]):
    root = _pkg()._root(org_id)
    try:
        return app_schedule.parse_phrase(str(body.get("phrase") or ""), _home_timezone(root, body.get("timezone")))
    except app_schedule.ScheduleError as error:
        return _schedule_error(error)
    except ValueError as error:
        return {"ok": False, "error": str(error), "code": "invalid"}


@router.post(_ORG + "/routines/describe-rule")
async def describe_rule(org_id: str, body: Dict[str, Any]):
    _pkg()._root(org_id)
    try:
        return app_schedule.rule_info(body.get("rule"))
    except app_schedule.ScheduleError as error:
        return _schedule_error(error)


def _routine_schedule(root: str, trigger: Any) -> tuple:
    """界面的 trigger → (排期写法, 时区)。认按时间的三种和 webhook；事件、邮件、连接器触发没有对应能力。"""
    if isinstance(trigger, dict) and trigger.get("type") == "webhook":
        from src.workflow.staff.routine_hooks import methods_of
        if set(trigger) - {"type", "methods"}:
            raise app_schedule.ScheduleError("invalid", "webhook 触发只能选方法")
        methods_of(trigger.get("methods"))
        return "webhook", _home_timezone(root, None)
    if not isinstance(trigger, dict) or trigger.get("type") not in ("schedule", "once"):
        raise app_schedule.ScheduleError("routine.trigger_unsupported", "这里的例行工作只能按时间或 webhook 触发")
    if trigger["type"] == "once":
        at = trigger.get("at")
        tz = _home_timezone(root, trigger.get("timezone"))
        from src.scheduling.routine_schedule import instant, zone
        zone(tz)
        try:
            moment = instant(at)
        except (ValueError, TypeError) as error:
            raise app_schedule.ScheduleError("invalid", "一次性的时间要带时区") from error
        return f"once {moment.isoformat()}", tz
    if "rule" in trigger:
        info = app_schedule.rule_info(trigger["rule"])
    else:
        info = app_schedule.parse_phrase(str(trigger.get("phrase") or ""),
                                         _home_timezone(root, trigger.get("timezone")))
    return info["cron"], info["rule"]["timezone"]


def _submit_desktop_routine(root: str, data: Dict[str, Any], reason: str, *, expected=None) -> Dict[str, Any]:
    from src.gateway.main_conversation import main_chat_key
    from src.workflow.staff.approvals import StaffApprovals

    owner = main_chat_key(root)
    if not owner:
        raise ValueError("主要聊天还没登记，暂时不能提议例行工作")
    proposal = StaffApprovals(root).propose(owner, "routine", data, reason, expected=expected)
    app_prefs.remember_ui_routine_proposal(root, proposal["id"])
    row = next((row for row in views.routines(root) if row["id"] == data["id"]), None)
    if row is None:
        raise ValueError("提议已保存，暂时无法读取待核对记录")
    return row


def _propose_routine(root: str, body: Dict[str, Any]) -> Dict[str, Any]:
    import uuid

    allowed = {"name", "agentId", "prompt", "target", "trigger", "access", "report"}
    if set(body) - allowed:
        raise ValueError(f"这些选项这里还不支持：{sorted(set(body) - allowed)}")
    agent_id = body.get("agentId")
    if not isinstance(agent_id, str):
        raise ValueError("要选一位 agent")
    staff_id = _staff_of(root, agent_id)
    if staff_id is None:
        if agent_id == views.main_agent_id(root):
            raise ValueError("例行工作要交给一位专员；主助理可以替你提议")
        raise LookupError("没有这个 agent")
    target = body.get("target") or {"type": "dm"}
    if target != {"type": "dm"}:
        raise ValueError("例行工作的结果目前只能发到和这位 agent 的私聊")
    if body.get("report") not in (None, "always", "when_new"):
        raise ValueError("report 只能是 always 或 when_new")
    prompt = body.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("要写这件事要做什么")
    name = body.get("name") if isinstance(body.get("name"), str) and body["name"].strip() else prompt.strip()[:30]
    schedule, timezone = _routine_schedule(root, body.get("trigger"))
    data = {"id": "routine-" + uuid.uuid4().hex[:12], "name": name.strip()[:80], "member": staff_id,
            "prompt": prompt.strip(), "schedule": schedule, "timezone": timezone,
            "delivery": "notify" if body.get("report") == "always" else "review", "enabled": True,
            "token_budget": 0, "acceptance": []}
    if schedule == "webhook":
        from src.workflow.staff.routine_hooks import RoutineHooks, methods_of
        RoutineHooks(root).prepare(data["id"], methods_of(body["trigger"].get("methods")))
    return _submit_desktop_routine(root, data, f"主人在界面上新建例行工作「{data['name']}」")


@router.post(_ORG + "/routines")
async def create_routine(org_id: str, body: Dict[str, Any], request: Request):
    root = _pkg()._root(org_id)
    if not member_auth.principal(request, root).is_owner or not app_staff.owner_proof(request):
        return _error(403, "forbidden", "新建例行工作需要已认证的所有者")
    try:
        return await asyncio.to_thread(_propose_routine, root, body)
    except app_schedule.ScheduleError as error:
        return _error(400, error.code, str(error))
    except LookupError as error:
        return _error(404, "not_found", str(error))
    except (ValueError, OSError) as error:
        return _error(400, "invalid", str(error))


class _RoutineCopyInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: Optional[str] = Field(default=None, max_length=120)


def _routine_copy_name(original: str, requested: Optional[str]) -> str:
    original = original.strip()
    if requested is None:
        return original[:76].rstrip() + "（副本）"
    name = requested.strip()
    if 0 < len(name) <= 80:
        return name
    # Keep the locale's copy indicator when the client adds it to a maximum-length source name.
    prefix, source_name, suffix = name.partition(original)
    room = 80 - len(prefix) - len(suffix)
    if source_name and (prefix or suffix) and room > 0:
        return prefix + source_name[:room].rstrip() + suffix
    raise app_schedule.ScheduleError("routine.copy_name", "副本名称须为 1～80 字符")


def _propose_routine_copy(root: str, routine_id: str, requested_name: Optional[str]) -> Dict[str, Any]:
    import uuid
    from src.workflow.staff.routines import Routines

    registry = Routines(root)
    source = next((item for item in registry.list() if item["id"] == routine_id and not item["retired"]), None)
    if source is None:
        raise LookupError("没有这条例行工作")
    if source.get("initiator") or source["legacy"] is not None or source["state"].get("takeover"):
        raise ValueError("成员发起、接手或迁移的例行工作暂不支持复制")
    registry.check_binding(source)
    data = {key: source[key] for key in ("member", "prompt", "acceptance", "delivery", "schedule", "timezone",
                                        "token_budget")}
    data.update(id="routine-" + uuid.uuid4().hex[:12], name=_routine_copy_name(source["name"], requested_name),
                enabled=False, revision=1)
    binding = source["binding"]
    expected = {"kind": "routine", "data": data, "previous": None, "member_snapshot": binding["member"],
                "role_snapshot": binding["role"]}
    reason = f"主人在界面上复制例行工作「{source['name']}」，副本默认暂停"
    return _submit_desktop_routine(root, data, reason, expected=expected)


@router.post(_ORG + "/routines/{routine_id}/duplicate")
async def duplicate_routine(org_id: str, routine_id: str, body: _RoutineCopyInput, request: Request):
    root = _pkg()._root(org_id)
    if not member_auth.principal(request, root).is_owner or not app_staff.owner_proof(request):
        return _error(403, "forbidden", "复制例行工作需要已认证的所有者")
    try:
        return await asyncio.to_thread(_propose_routine_copy, root, routine_id, body.name)
    except app_schedule.ScheduleError as error:
        return _error(400, error.code, str(error))
    except LookupError as error:
        return _error(404, "not_found", str(error))
    except ValueError as error:
        return _error(409, "routine.copy_unavailable", str(error))
    except OSError:
        return _error(409, "unavailable", "暂时无法保存例行工作副本")


def _routine_row(root: str, routine_id: str):
    return next((row for row in views.routines(root) if row["id"] == routine_id), None)


@router.post(_ORG + "/routines/{routine_id}/run", member=member_auth.ALLOW,
              route_class_override=_admin("roles.manage_routines", "routine.started"))
async def run_routine(org_id: str, routine_id: str, request: Request):
    """立即运行一次，留在事件循环线程把任务登记进执行池。"""
    from src.workflow.staff.routines import RoutineRunRejected, Routines
    root = _pkg()._root(org_id)
    actor, refused = _routine_actor(request, root, routine_id)
    if refused is not None:
        return refused
    try:
        Routines(root).run_now(routine_id, owner=actor.id)
        return _routine_row(root, routine_id)
    except RoutineRunRejected as error:
        if error.reason == "not_found":
            return _error(404, "not_found", str(error))
        if error.reason == "audit_unavailable":
            return _error(503, "audit_unavailable", str(error))
        return _error(409, f"routine.{error.reason}", str(error))
    except (ValueError, OSError) as error:
        return _error(409, "routine.unavailable", str(error))


# ── 例行工作的 webhook 触发（主人 2026-11-24 定：做，带密钥；触发进来的内容按外部内容）────────

def _hook_routine(root: str, routine_id: str):
    from src.workflow.staff.routines import Routines
    item = next((row for row in Routines(root).list() if row["id"] == routine_id and not row["retired"]), None)
    return item if item is not None and item["schedule"] == "webhook" else None


async def _hook_call(org_id: str, routine_id: str, request: Request, action):
    from src.workflow.staff.routine_hooks import HookDamaged, RoutineHooks
    root = _pkg()._root(org_id)
    _, refused = await asyncio.to_thread(_routine_actor, request, root, routine_id)
    if refused is not None:
        return refused
    try:
        if await asyncio.to_thread(_hook_routine, root, routine_id) is None:
            return _error(404, "not_found", "没有这条 webhook 触发的例行工作")
        result = await asyncio.to_thread(action, RoutineHooks(root), _origin(request))
    except (HookDamaged, OSError, ValueError):
        return _error(503, "unavailable", "webhook 记录暂时读不出来")
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get(_ORG + "/routines/{routine_id}/hook", member=member_auth.ALLOW)
async def routine_hook(org_id: str, routine_id: str, request: Request):
    return await _hook_call(org_id, routine_id, request, lambda hooks, origin: hooks.view(routine_id, origin))


@router.post(_ORG + "/routines/{routine_id}/hook/address", member=member_auth.ALLOW,
              route_class_override=_admin("roles.manage_routines", "routine.updated"))
async def new_routine_hook_address(org_id: str, routine_id: str, request: Request):
    return await _hook_call(org_id, routine_id, request, lambda hooks, origin: hooks.new_address(routine_id, origin))


@router.post(_ORG + "/routines/{routine_id}/hook/secret", member=member_auth.ALLOW,
              route_class_override=_admin("roles.manage_routines", "routine.updated"))
async def new_routine_hook_secret(org_id: str, routine_id: str, request: Request):
    def make(hooks, origin):
        secret, hook = hooks.new_secret(routine_id, origin)
        return {"secret": secret, "hook": hook}
    return await _hook_call(org_id, routine_id, request, make)


@router.delete(_ORG + "/routines/{routine_id}/hook/secret", member=member_auth.ALLOW,
              route_class_override=_admin("roles.manage_routines", "routine.updated"))
async def remove_routine_hook_secret(org_id: str, routine_id: str, request: Request):
    return await _hook_call(org_id, routine_id, request, lambda hooks, origin: hooks.remove_secret(routine_id, origin))


_HOOK_SAMPLE = '{"text":"这是一次测试调用","test":true}'


@router.post(_ORG + "/routines/{routine_id}/hook/test", member=member_auth.ALLOW,
              route_class_override=_admin("roles.manage_routines", "routine.started"))
async def test_routine_hook(org_id: str, routine_id: str, request: Request):
    """「测试」：用一份样例内容叫一次，agent 会被告知这是测试。暂停着的也能试。"""
    import uuid
    from src.workflow.staff.routine_hooks import HookDamaged, RoutineHooks
    from src.workflow.staff.routines import RoutineRunRejected, Routines
    root = _pkg()._root(org_id)
    actor, refused = _routine_actor(request, root, routine_id)
    if refused is not None:
        return refused
    if _hook_routine(root, routine_id) is None:
        return _error(404, "not_found", "没有这条 webhook 触发的例行工作")
    hooks = RoutineHooks(root)
    try:
        run = Routines(root).run_now(routine_id, owner=actor.id,
                                     hook={"call": uuid.uuid4().hex[:16], "data": _HOOK_SAMPLE, "test": True})
    except RoutineRunRejected as error:
        if error.reason == "audit_unavailable":
            return _error(503, "audit_unavailable", str(error))
        return _error(409, f"routine.{error.reason}", str(error))
    except (ValueError, OSError) as error:
        return _error(409, "routine.unavailable", str(error))
    try:
        hooks.record(routine_id, "accepted", 202, len(_HOOK_SAMPLE.encode()), run, True)
        hook = hooks.view(routine_id, _origin(request))
    except (HookDamaged, OSError):
        return _error(503, "unavailable", "webhook 记录暂时读不出来")
    return JSONResponse({"runId": run, "hook": hook}, headers={"Cache-Control": "no-store"})


def _hook_answer(status: int, code: str, message: str, **extra):
    return JSONResponse({"status": code, "message": message, **extra}, status_code=status,
                        headers={"Cache-Control": "no-store", **({"Retry-After": "60"} if status == 429 else {})})


@router.api_route("/api/routine-hooks/{address}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def call_routine_hook(address: str, request: Request):
    """例行工作的触发地址：不登录，凭地址（和签名，设了密钥时）。对方发来的内容整段交给 agent 当资料。"""
    import uuid
    from src.workflow.staff.routine_hooks import MAX_BYTES, HookDamaged, RoutineHooks
    from src.workflow.staff.routines import RoutineRunRejected, Routines
    root = os.getcwd()
    hooks = RoutineHooks(root)
    try:
        routine_id = hooks.routine_at(address)
        if routine_id is None or _hook_routine(root, routine_id) is None:
            return _hook_answer(404, "not_found", "没有这个触发地址")
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > MAX_BYTES:
            data = b"x" * (MAX_BYTES + 1)              # 不读进来：按「太大」记一次
        elif request.method == "GET":
            data = request.url.query.encode("utf-8")
        else:
            data = await request.body()
        refused = hooks.admit(routine_id, request.method, data, request.headers.get("x-vortoone-signature", ""),
                              request.headers.get("idempotency-key", "").strip())
    except (HookDamaged, OSError):
        return _hook_answer(503, "unavailable", "暂时收不了")
    if refused is not None:
        outcome, status = refused
        words = {"method": "这个地址不接受这种请求", "too_large": "内容太大", "bad_signature": "签名不对",
                 "rate_limited": "调用太频繁，请稍后再试", "duplicate": "这次调用之前收到过，没有再运行"}
        return _hook_answer(status, outcome, words[outcome])
    call = uuid.uuid4().hex[:16]
    try:
        run = Routines(root).run_now(routine_id, owner="webhook",
                                     hook={"call": call, "data": data.decode("utf-8", "replace"), "test": False})
    except RoutineRunRejected as error:
        if error.reason in ("running", "awaiting_review"):
            hooks.record(routine_id, "rate_limited", 429, len(data), None, False)
            return _hook_answer(429, "rate_limited", str(error))
        return _hook_answer(409, "not_started", str(error))
    except (ValueError, OSError) as error:
        return _hook_answer(409, "not_started", str(error))
    hooks.record(routine_id, "accepted", 202, len(data), run, False)
    return _hook_answer(202, "accepted", "收到了，例行工作开始运行", runId=run)


@router.get(_ORG + "/routines/proposals/review")
async def routine_proposal_reviews(org_id: str, request: Request):
    root = _pkg()._root(org_id)
    if not member_auth.principal(request, root).is_owner or not app_staff.owner_proof(request):
        return _error(403, "forbidden", "核对例行工作提议需要已认证的所有者")

    def read():
        from src.workflow.staff.roles import unattended_role
        from src.workflow.members.registry import MemberRegistry
        from src.workflow.staff.approvals import StaffApprovals
        members = MemberRegistry(root).snapshot()["members"]
        proposals = []
        from_ui = app_prefs.ui_routine_proposals(root)
        for item in StaffApprovals(root).pending_routine_reviews():
            if not item["snapshot"].get("initiator") and item["id"] not in from_ui:
                continue                     # 助理替主人提的不在这里核对
            snapshot = item["snapshot"]
            data = snapshot["data"]
            grants = unattended_role(snapshot["role_snapshot"])["grants"]      # 给主人看的是真正会跑的权限
            submitter = members.get(snapshot.get("initiator") or "")
            proposals.append({**_routine_proposal_row(item),
                              "submitterName": submitter["name"] if submitter else None, "reason": item["reason"],
                              "prompt": data["prompt"], "acceptance": data["acceptance"],
                              "delivery": data["delivery"], "tokenBudget": data["token_budget"],
                              "enabled": data["enabled"],
                              "operations": grants["operations"], "tools": grants["tools"],
                              "proof": {key: item[key] for key in ("digest", "nonce", "round", "instance")}})
        return JSONResponse({"proposals": proposals}, headers={"Cache-Control": "no-store"})

    try:
        return await asyncio.to_thread(read)
    except (ValueError, OSError):
        return _error(409, "unavailable", "暂时无法读取例行工作提议")


class _RoutineProposalDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    approve: bool
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    nonce: str = Field(min_length=1, max_length=64)
    round: int = Field(ge=1)
    instance: str = Field(min_length=1, max_length=64)


@router.post(_ORG + "/routines/proposals/{proposal_id}/decision")
async def decide_routine_proposal(org_id: str, proposal_id: str, body: _RoutineProposalDecision, request: Request):
    root = _pkg()._root(org_id)
    if not member_auth.principal(request, root).is_owner or not app_staff.owner_proof(request):
        return _error(403, "forbidden", "审批例行工作提议需要已认证的所有者")

    def decide():
        from src.workflow.staff.approvals import StaffApprovals
        from src.workflow.staff.owner_confirmation import owner_route
        with owner_route(root):
            approvals = StaffApprovals(root)
            if proposal_id in app_prefs.ui_routine_proposals(root):
                item = approvals.decide_routine(proposal_id, body.approve, body.digest, nonce=body.nonce,
                                                round=body.round, instance=body.instance)
            else:
                item = approvals.decide_member_routine(proposal_id, body.approve, body.digest, nonce=body.nonce,
                                                       round=body.round, instance=body.instance)
        return {"id": item["id"], "status": item["status"]}

    try:
        return await asyncio.to_thread(decide)
    except LookupError as error:
        return _error(404, "not_found", str(error))
    except (ValueError, OSError) as error:
        return _error(409, "conflict", str(error))


@router.get(_ORG + "/skills", member=member_auth.empty({'skills': []}))
async def skills(org_id: str):
    root = _pkg()._root(org_id)
    return _listing(lambda: {"skills": [{k: v for k, v in skill.items() if k != "enabled"}
                                        for skill in views.skills(root)]})


@router.get(_ORG + "/agents/{agent_id}/skills", member=member_auth.empty({'skills': []}))
async def agent_skills(org_id: str, agent_id: str):
    """个人技能只给主助理用；专员按岗位装配，不在这里。"""
    if not _known_agent(org_id, agent_id):
        return _error(404, "not_found", "没有这个角色")
    root = _pkg()._root(org_id)
    return _listing(lambda: {"skills": views.skills(root) if agent_id == views.main_agent_id(root) else []})


@router.get(_ORG + "/team-memories", member=member_auth.ALLOW)
async def team_memories(org_id: str, request: Request):
    """团队记忆：所有 agent 都读的那一份，所有者和成员都能看（内容本来就会出现在所有 agent 的回答里）。"""
    from src.memory import team_memory
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    can_change = who.is_owner or "review_memory" in app_members.permission_keys(root, who)
    try:
        rows = await asyncio.to_thread(team_memory.items, root)
    except team_memory.TeamMemoryError as error:
        return _error(409, "unavailable", str(error))
    return {"memories": [views.team_memory_view(root, row, can_change=can_change, owner=who.is_owner)
                         for row in rows if not row.get("archived")]}


@router.post(_ORG + "/memories/{memory_id}/team")
async def share_memory(org_id: str, memory_id: str, request: Request):
    """把所有者自己的一条记忆设成团队记忆（所有 agent 都会知道）。只有所有者能做。"""
    from src.memory import team_memory
    root = _pkg()._root(org_id)
    if not member_auth.principal(request, root).is_owner or not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "设成团队记忆需要已认证的所有者")

    def run():
        mine = next((m for m in views.memories(root, views.main_agent_id(root))
                     if m["id"] == memory_id and not m["archived"]), None)
        if mine is None:
            return None
        item = team_memory.share(root, memory_id, mine["text"], views.owner_id(root))
        return views.team_memory_view(root, item, can_change=True, owner=True)
    try:
        result = await asyncio.to_thread(run)
    except team_memory.TeamMemoryError as error:
        return _error(409, "team_memory.unavailable", str(error))
    return result if result is not None else _error(404, "not_found", "没有这条记忆")


async def _patch_team_memory(request: Request, root: str, memory_id: str, body: Dict[str, Any]):
    """团队记忆：所有者可以改文字、移除、恢复；有「审核 agent 记住的东西」权限的成员只能移除、恢复，
    这样进系统提示的文字都出自所有者。"""
    from src.memory import team_memory
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if who.is_owner and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", _NEEDS_OWNER)
    if not who.is_owner and "review_memory" not in app_members.permission_keys(root, who):
        return _error(403, "forbidden", "需要「审核 agent 记住的东西」权限")
    if set(body) == {"archived"} and type(body["archived"]) is bool:
        change = lambda: team_memory.set_archived(root, memory_id, body["archived"])  # noqa: E731
    elif set(body) == {"text"} and isinstance(body["text"], str):
        if not who.is_owner:
            return _error(403, "forbidden", "团队记忆的文字只有所有者能改")
        change = lambda: team_memory.edit(root, memory_id, body["text"], views.owner_id(root))  # noqa: E731
    else:
        return _error(400, "unsupported", "团队记忆只能改文字、移除或恢复")
    try:
        item = await asyncio.to_thread(change)
    except LookupError:
        return _error(404, "not_found", "没有这条团队记忆")
    except team_memory.TeamMemoryError as error:
        return _error(400, "invalid", str(error))
    return views.team_memory_view(root, item, can_change=True, owner=who.is_owner)


@router.patch(_ORG + "/memories/{memory_id}", member=member_auth.ALLOW)
async def patch_memory(org_id: str, memory_id: str, body: Dict[str, Any], request: Request):
    """只接归档与恢复。改写内容、置顶、确认没有对应能力：拒绝，而不是假装改了。团队记忆另有规矩。"""
    root = _pkg()._root(org_id)
    if memory_id.startswith("team-"):
        return await _patch_team_memory(request, root, memory_id, body)
    if not member_auth.principal(request, root).is_owner:
        return _error(403, "forbidden", "只有所有者能改自己的记忆")
    if set(body) != {"archived"} or type(body["archived"]) is not bool:
        return _error(400, "unsupported", "这里只能归档或恢复记忆")
    try:
        memory = await asyncio.to_thread(views.set_memory_archived, root, memory_id, body["archived"])
    except (ValueError, OSError) as error:
        return _error(409, "unavailable", str(error))
    return memory if memory is not None else _error(404, "not_found", "没有这条记忆")


def _routine_write(root: str, routine_id: str, **change):
    if not views.owner_connection():
        return _error(403, "forbidden", "例行工作的启停与删除需要已认证的主人连接")
    try:
        return views.control_routine(root, routine_id, **change)
    except LookupError:
        return _error(404, "not_found", "没有这条例行工作")
    except (ValueError, OSError) as error:
        return _error(409, "conflict", str(error))


@router.patch(_ORG + "/routines/{routine_id}", member=member_auth.ALLOW,
              route_class_override=_admin("roles.manage_routines", "routine.updated"))
async def patch_routine(org_id: str, routine_id: str, body: Dict[str, Any], request: Request):
    """只接启用与停用。改名、改排期、改交代的话要经主助理提议、主人批准，不能从这里直接改。"""
    root = _pkg()._root(org_id)
    _, refused = await asyncio.to_thread(_routine_actor, request, root, routine_id)
    if refused is not None:
        return refused
    if set(body) != {"active"} or type(body["active"]) is not bool:
        return _error(400, "unsupported", "这里只能启用或停用；其它修改请交给助理提议")
    return await asyncio.to_thread(_routine_write, root, routine_id, enabled=body["active"])


@router.delete(_ORG + "/routines/{routine_id}", member=member_auth.ALLOW,
              route_class_override=_admin("roles.manage_routines", "routine.deleted"))
async def delete_routine(org_id: str, routine_id: str, request: Request):
    root = _pkg()._root(org_id)
    _, refused = await asyncio.to_thread(_routine_actor, request, root, routine_id)
    if refused is not None:
        return refused
    result = await asyncio.to_thread(_routine_write, root, routine_id, retire=True)
    return result if isinstance(result, JSONResponse) else Response(status_code=204)


class _StopRoutine(BaseModel):
    model_config = ConfigDict(extra="forbid")


@router.post(_ORG + "/routines/{routine_id}/stop", member=member_auth.ALLOW,
              route_class_override=_admin("roles.manage_routines", "routine.stopped"))
async def stop_routine(org_id: str, routine_id: str, body: _StopRoutine, request: Request):
    root = _pkg()._root(org_id)
    _, refused = await asyncio.to_thread(_routine_actor, request, root, routine_id)
    if refused is not None:
        return refused
    try:
        if not app_staff.stop_routine(root, routine_id):
            return _error(409, "routine.not_running", "这条例行工作没有正在执行的任务")
        row = await asyncio.to_thread(_routine_row, root, routine_id)
        return row if row is not None else _error(404, "not_found", "没有这条例行工作")
    except LookupError:
        return _error(404, "not_found", "没有这条例行工作")
    except (ValueError, OSError) as error:
        return _error(409, "conflict", str(error))


def _routine_takeover(root: str, routine_id: str, request: Request, approval: Optional[str]):
    from src.gateway.main_conversation import main_chat_key
    from src.workflow.staff.owner_confirmation import owner_route
    from src.workflow.staff.routines import Routines
    who = member_auth.principal(request, root)
    if not who.is_owner or not app_staff.owner_proof(request):
        return _error(403, "forbidden", "接手例行工作需要已认证的所有者")
    owner_session = main_chat_key(root)
    if not owner_session:
        return _error(409, "conflict", "所有者尚未登记主要聊天")
    registry = Routines(root)
    try:
        if approval is None:
            return registry.takeover_preview(routine_id, who.id, owner_session)
        with owner_route(root):
            registry.take_over(routine_id, who.id, owner_session, approval)
        return next((row for row in views.routines(root) if row["id"] == routine_id),
                    _error(404, "not_found", "没有这条例行工作"))
    except LookupError:
        return _error(404, "not_found", "没有这条例行工作")
    except (ValueError, OSError) as error:
        return _error(409, "conflict", str(error))


@router.get(_ORG + "/routines/{routine_id}/take-over")
async def routine_takeover_preview(org_id: str, routine_id: str, request: Request):
    return await asyncio.to_thread(_routine_takeover, _pkg()._root(org_id), routine_id, request, None)


@router.post(_ORG + "/routines/{routine_id}/take-over")
async def routine_takeover_confirm(org_id: str, routine_id: str, body: Dict[str, Any], request: Request):
    root = _pkg()._root(org_id)
    approval = body.get("digest")
    if set(body) != {"digest"} or not isinstance(approval, str) or len(approval) != 64:
        return _error(400, "invalid", "请先核对这条例行工作的接手内容")
    return await asyncio.to_thread(_routine_takeover, root, routine_id, request, approval)


@router.get(_ORG + "/skills/{skill_id}")
async def skill(org_id: str, skill_id: str, request: Request):
    root = _pkg()._root(org_id)
    try:
        detail = await asyncio.to_thread(views.skill_detail, root, skill_id,
                                         owner_verified=app_staff.owner_proof(request))
    except PermissionError as error:
        return _error(403, "owner_proof_required", str(error))
    return detail if detail is not None else _error(404, "not_found", "没有这条技能")


async def _skill_write(request: Request, org_id: str, action):
    from src.workflow.workbench.skill_import import SkillImportError
    from src.workflow.workbench.personal_skills import SkillConflict
    root = _pkg()._root(org_id)
    refused = await _owner_write(request, root, "技能")
    if refused:
        return refused
    try:
        return await asyncio.to_thread(action, root)
    except SkillImportError as error:
        return _error(error.status, error.code, str(error))
    except SkillConflict as error:
        return _error(409, "conflict", str(error))
    except ValueError as error:
        return _error(400, "invalid", str(error))
    except OSError:
        return _error(409, "unavailable", "个人技能无法保存，请检查存储权限")


@router.post(_ORG + "/skills")
async def create_skill(org_id: str, body: Dict[str, Any], request: Request):
    """主人写一条新技能。只是给主助理的说明，不执行脚本、不增加工具权限。"""
    return await _skill_write(request, org_id, lambda root: views.create_skill(root, body))


async def _skill_upload_body(request: Request) -> dict:
    from src.workflow.workbench.skill_import import MAX_IMPORT_BODY, SkillImportError

    oversized = SkillImportError("本地技能 ZIP 最大 128 KiB", status=413, code="skill.local_upload_too_large")
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise SkillImportError("技能导入需要 JSON 正文", status=415)
    try:
        declared = int(request.headers.get("content-length", "0"))
    except ValueError as error:
        raise SkillImportError("无效的正文长度") from error
    if declared < 0:
        raise SkillImportError("无效的正文长度")
    if declared > MAX_IMPORT_BODY:
        raise oversized
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_IMPORT_BODY:
            raise oversized
        raw.extend(chunk)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError) as error:
        raise SkillImportError("技能导入 JSON 无效") from error
    if not isinstance(body, dict):
        raise SkillImportError("技能导入需要 JSON 对象")
    return body


@router.post(_ORG + "/skills/import")
async def import_skill(org_id: str, request: Request):
    """上传私人技能 ZIP，启用沿用原有正文审阅与版本核对。"""
    from src.workflow.workbench.skill_import import SkillImportError

    root = _pkg()._root(org_id)
    if not member_auth.principal(request, root).is_owner or not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "导入个人技能需要已认证的同源所有者会话")
    try:
        body = await _skill_upload_body(request)
    except SkillImportError as error:
        return _error(error.status, error.code, str(error))
    return await _skill_write(request, org_id, lambda root: views.import_skill(root, body))


@router.patch(_ORG + "/skills/{skill_id}")
async def update_skill(org_id: str, skill_id: str, body: Dict[str, Any], request: Request):
    result = await _skill_write(request, org_id, lambda root: views.update_skill(root, skill_id, body))
    return _error(404, "not_found", "没有这条技能") if result is None else result


@router.delete(_ORG + "/skills/{skill_id}", status_code=204)
async def delete_skill(org_id: str, skill_id: str, request: Request):
    result = await _skill_write(request, org_id, lambda root: views.remove_skill(root, skill_id))
    if isinstance(result, JSONResponse):
        return result
    return Response(status_code=204) if result else _error(404, "not_found", "没有这条技能")


async def _skill_without_source(request: Request, org_id: str, skill_id: str, code: str, message: str):
    root = _pkg()._root(org_id)
    refused = await _owner_write(request, root, "技能")
    if refused:
        return refused
    # 只看在不在列表里：不读正文，也就不会把这一版记成「主人看过」（启用只认看过的版本）
    known = {row["id"] for row in await asyncio.to_thread(views.skills, root)}
    if skill_id not in known:
        return _error(404, "not_found", "没有这条技能")
    return _error(409, code, message)


_NO_SOURCE = "这条技能是手写或上传的，没有可以重新读取的网址来源"


@router.post(_ORG + "/skills/{skill_id}/reimport")
async def reimport_skill(org_id: str, skill_id: str, request: Request):
    return await _skill_without_source(request, org_id, skill_id, "skill.no_source", _NO_SOURCE + "；要更新请重新上传")


@router.post(_ORG + "/skills/{skill_id}/update")
@router.post(_ORG + "/skills/{skill_id}/update/approve")
@router.post(_ORG + "/skills/{skill_id}/update/dismiss")
@router.post(_ORG + "/skills/{skill_id}/update/reopen")
@router.post(_ORG + "/skills/{skill_id}/update/undo")
async def skill_source_update(org_id: str, skill_id: str, request: Request):
    return await _skill_without_source(request, org_id, skill_id, "skill.no_source", _NO_SOURCE + "，也就没有待处理的更新")


@router.post(_ORG + "/skills/{skill_id}/revert")
async def revert_skill(org_id: str, skill_id: str, request: Request):
    return await _skill_without_source(request, org_id, skill_id, "skill.nothing_to_revert",
                                       "agent 不会自己改技能，这条技能没有 agent 的改动可以撤回")


@router.post(_ORG + "/skills/{skill_id}/restore")
async def restore_skill(org_id: str, skill_id: str, request: Request):
    return await _skill_without_source(request, org_id, skill_id, "skill.not_archived",
                                       "这条技能没有被归档，不需要还原")
