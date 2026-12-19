"""角色名册、私聊与团队频道消息、GIF 与语音消息路由。"""
from __future__ import annotations

import asyncio
import hashlib
import os
import sqlite3
from typing import Annotated, Any, Dict, Literal
from fastapi import Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from src.web import app_channel_agents
from src.web import app_issue_chat
from src.web import app_views as views
from src.web import app_member_assistant
from src.web import app_channels, app_gifs, app_members, app_staff, app_voice, member_auth
from src.web.app_bridge import MessageNotAccepted, NoModel
from src.workflow.members.channel_history import REACTION_MAX_LENGTH
from src.workflow.members.channels import is_team_channel
from src.workflow.members.direct_messages import is_person_dm
from src.workflow.members.registry import Damaged, Refused
from ._common import (
    _record_admin_action,
    _NEEDS_OWNER,
    _NOT_MEMBER,
    _ORG,
    _THREAD,
    _PersonalCodexModel,
    _admin,
    _manager,
    _member_may,
    _member_reauth_refusal,
    _check_codex_choice,
    _personal_codex_catalog,
    _personal_codex_member,
    _as_member,
    _channel_agent,
    _channel_member_handle,
    _codex_channel,
    _error,
    _issue_chat_call,
    _lifecycle,
    _local_personal_codex_owner,
    _main_channel,
    _member_channel,
    _members_call,
    _no_store,
    _note_goal_message,
    _open_codex_dm,
    _person_dm_call,
    _person_dm_empty,
    _pkg,
    _staff_actions,
    _staff_proposal_approvals,
    _staff_read,
    _team_call,
    _team_receipt,
    _team_response,
    _via_bridge,
    _who,
)

router = member_auth.MemberAPIRouter()


# ── 角色 ─────────────────────────────────────────────────────────────────────

async def _visible_ids(request: Request, root: str):
    """调用人看得到在线状态的 agent id；所有者和持有「看到所有 agent」的成员是 None（全部）。
    成员不在册时抛 PermissionError。只用于在线状态和 AI 可用状态，不用于能不能对话。"""
    who = _who(request, root)
    if who is None:
        raise PermissionError(_NOT_MEMBER)
    if who.is_owner or _member_may(request, root, who, "roles.view_all"):
        return None
    return {agent["id"] for agent in await asyncio.to_thread(app_members.member_agents, root, who)}


@router.get(_ORG + "/agents", member=member_auth.ALLOW)
async def agents(org_id: str, request: Request):
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    return await _members_call(lambda: {"agents": app_members.roster(root, who)})


@router.get(_ORG + "/agent-status", member=member_auth.ALLOW)
async def agent_status(org_id: str, request: Request):
    root = _pkg()._root(org_id)
    try:
        shown = await _visible_ids(request, root)
    except PermissionError as error:
        return _error(403, "forbidden", str(error))
    return {"agents": [row for row in views.agent_statuses(root) if shown is None or row["agentId"] in shown]}


@router.get(_ORG + "/team", member=member_auth.ALLOW)
async def agent_team_directory(org_id: str, request: Request, response: Response):
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    owner_activity = who.is_owner and app_staff.owner_proof(request)
    sees_all = who.is_member and _member_may(request, root, who, "roles.view_all")
    bridge = _pkg().existing_bridge(root) if owner_activity or sees_all else None
    main_running = bridge is not None and any(run["status"] == "running" for run in bridge.active_runs())
    response.headers["Cache-Control"] = "no-store"
    return await _members_call(lambda: app_members.team_directory(
        root, who, activity=who.is_member or owner_activity, main_running=main_running, sees_all=sees_all))


class _AgentLineChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    agentId: str = Field(min_length=1, max_length=128)
    reportsToAgentId: str | None = Field(min_length=1, max_length=128)


class _TeamLinesChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    changes: list[_AgentLineChange] = Field(max_length=500)


@router.put(_ORG + "/agent-lines", member=member_auth.ALLOW,
            route_class_override=_admin("roles.manage_all", "agent.reports_to_changed"))
async def set_agent_lines(org_id: str, body: _TeamLinesChange, request: Request, response: Response):
    """管理所有 agent 的成员（ADR-039 第 2 步 5b）只能连他名册里的团队 agent；所有者的主助理不在其中。"""
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    changes = [row.model_dump() for row in body.changes]
    if not who.is_member:
        if not app_staff.owner_proof(request):
            return _error(403, "owner_proof_required", "设置团队图的汇报关系需要已认证的所有者")
    elif not _member_may(request, root, who, "roles.manage_all"):
        return _error(403, "forbidden", "设置汇报关系要有「管理所有 agent」权限")
    else:
        seen = {row["id"] for row in await asyncio.to_thread(app_members.member_agents, root, who)}
        if any(row["agentId"] not in seen or row["reportsToAgentId"] not in (None, *seen) for row in changes):
            return _error(403, "agent_lines.owner_only", "只能连你名册里的团队 agent")
    response.headers["Cache-Control"] = "no-store"
    return await _members_call(lambda: app_members.set_agent_lines(root, changes))


@router.get(_ORG + "/ai-status", member=member_auth.ALLOW)
async def ai_status(org_id: str, request: Request):
    root = _pkg()._root(org_id)
    try:
        shown = await _visible_ids(request, root)
    except PermissionError as error:
        return _error(403, "forbidden", str(error))
    return await asyncio.to_thread(views.ai_status, root, shown)


# ── 私聊与消息 ────────────────────────────────────────────────────────────────

@router.get(_ORG + "/dms", member=member_auth.ALLOW)
async def dms(org_id: str, request: Request):
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if who.is_owner and not app_staff.owner_proof(request):
        return {"dms": [views.main_dm(root)]}

    def listing(direct, actor):
        existing = [views.main_dm(root)] if actor.is_owner else app_members.member_dms(root, actor)
        return {"dms": existing + direct.list(actor)}

    return await _person_dm_call(request, org_id, listing)


class _OpenDm(BaseModel):
    agentId: str = ""
    userId: str = ""
    sessionId: str | None = Field(default=None, max_length=36)
    agentInbox: StrictBool = False


@router.post(_ORG + "/dms", member=member_auth.ALLOW)
async def open_dm(org_id: str, body: _OpenDm, request: Request):
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if body.agentInbox:
        if body.sessionId is not None or body.userId or not body.agentId:
            return _error(400, "invalid", "请选择一个 Codex 智能体")
        if not _local_personal_codex_owner(root, request):
            return _error(403, "local_owner_required", "请在运行 Codex 的 Mac 上打开本机工作区")
        from ._common import _personal_codex_member

        def inbox():
            member, _ = _personal_codex_member(root, body.agentId)
            dm = views.member_dm(root, member["id"])
            channel_id = f"codex-inbox-{body.agentId}"
            return _no_store({"channelId": channel_id, "dm": {**dm, "channelId": channel_id}, "agentInbox": True})

        return await _lifecycle(request, inbox)
    if body.sessionId is not None and (not who.is_owner or not _local_personal_codex_owner(root, request)):
        return _error(403, "local_owner_required", "请在运行 Codex 的 Mac 上打开本机工作区")
    if body.userId:
        if body.agentId or body.sessionId is not None:
            return _error(400, "invalid", "请选择一个私聊对象")

        def open_person(direct, actor):
            dm = direct.open(actor, body.userId)
            return {"channelId": dm["channelId"], "dm": dm}

        return await _person_dm_call(request, org_id, open_person)
    if not who.is_owner:
        dm = next((row for row in await asyncio.to_thread(app_members.member_dms, root, who)
                   if row["with"]["id"] == body.agentId), None)
        if dm is None:
            return _error(404, "not_found", "没有这个角色")
        return {"channelId": dm["channelId"], "dm": dm}
    if body.sessionId is not None:
        return await _lifecycle(request, lambda: _open_codex_dm(root, body.agentId, body.sessionId))
    if body.agentId == views.main_agent_id(root):
        dm = views.main_dm(root)
    else:
        member_id = views.member_for_channel(root, views.dm_channel_id(body.agentId))
        if member_id is None:
            return _error(404, "not_found", "没有这个角色")
        dm = views.member_dm(root, member_id)
        if dm["with"].get("personalCodex") and _local_personal_codex_owner(root, request):
            return await _lifecycle(request, lambda: _open_codex_dm(root, body.agentId))
    return {"channelId": dm["channelId"], "dm": dm}


class _TeamChannelChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    topic: str | None = None
    visibility: str | None = None
    audienceRoleIds: list[str] | None = Field(default=None, max_length=64)
    autoContinue: StrictBool | None = None


class _TeamChannelCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    topic: str = ""
    visibility: str = "public"
    audienceRoleIds: list[str] = Field(default_factory=list, max_length=64)
    userIds: list[str] = Field(default_factory=list, max_length=500)
    agentIds: list[str] = Field(default_factory=list, max_length=500)
    categoryId: str | None = None
    localOnly: StrictBool = False


class _CategoryName(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str


class _CategoryCreate(_CategoryName):
    channelIds: list[str] = Field(default_factory=list, max_length=500)


class _CategoryPlacement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    beforeCategoryId: str | None


class _ChannelPlacement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    categoryId: str | None
    beforeChannelId: str | None = None


class _ChannelPerson(BaseModel):
    model_config = ConfigDict(extra="forbid")
    userId: str | None = None
    agentId: str | None = None


class _ChannelOverrideTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: str
    id: str


class _ChannelOverride(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: _ChannelOverrideTarget
    allow: list[str] = Field(max_length=3)
    deny: list[str] = Field(max_length=3)


@router.get(_ORG + "/channels", member=member_auth.ALLOW)
async def list_team_channels(org_id: str, request: Request):
    return await _team_call(request, org_id, lambda service, actor: {"channels": service.list(actor)},
                            empty_listing={"channels": []})


@router.get(_ORG + "/archived-channels", member=member_auth.ALLOW)
async def list_archived_team_channels(org_id: str, request: Request):
    return await _team_call(request, org_id, lambda service, actor: {"channels": service.list(actor, archived=True)},
                            empty_listing={"channels": []})


@router.get(_ORG + "/channel-categories", member=member_auth.ALLOW)
async def list_channel_categories(org_id: str, request: Request):
    return await _team_call(request, org_id, lambda service, actor: {"categories": service.list_categories(actor)},
                            empty_listing={"categories": []})


@router.post(_ORG + "/channel-categories", status_code=201, member=member_auth.ALLOW)
async def create_channel_category(org_id: str, body: _CategoryCreate, request: Request):
    return await _team_call(request, org_id, lambda service, actor:
                            service.create_category(actor, body.name, body.channelIds))


@router.patch(_ORG + "/channel-categories/{category_id}", member=member_auth.ALLOW_CATEGORY)
async def rename_channel_category(org_id: str, category_id: str, body: _CategoryName, request: Request):
    return await _team_call(request, org_id, lambda service, actor:
                            service.rename_category(actor, category_id, body.name))


@router.delete(_ORG + "/channel-categories/{category_id}", status_code=204, member=member_auth.ALLOW_CATEGORY)
async def delete_channel_category(org_id: str, category_id: str, request: Request):
    return await _team_call(request, org_id, lambda service, actor:
                            _team_receipt(lambda: service.delete_category(actor, category_id)))


@router.put(_ORG + "/channel-categories/{category_id}/place", status_code=204, member=member_auth.ALLOW_CATEGORY)
async def place_channel_category(org_id: str, category_id: str, body: _CategoryPlacement, request: Request):
    return await _team_call(request, org_id, lambda service, actor:
                            _team_receipt(lambda: service.place_category(actor, category_id, body.beforeCategoryId)))


@router.post(_ORG + "/channels", status_code=201, member=member_auth.ALLOW)
async def create_team_channel(org_id: str, body: _TeamChannelCreate, request: Request):
    def create(service, actor):
        staff_ids = []
        if body.agentIds:
            if not actor.is_owner:
                raise Refused("只有所有者能把 agent 放进或移出频道")
            if len(set(body.agentIds)) != len(body.agentIds):
                return _error(422, "invalid", "初始智能体不能重复")
            root = _pkg()._root(org_id)
            agents_by_id = {row["id"]: row for row in app_channels.channel_agents(root).values()}
            for agent_id in body.agentIds:
                staff_id, refused = _channel_agent(root, agent_id, agents_by_id=agents_by_id, include_main=True)
                if refused is not None:
                    return refused
                staff_ids.append(staff_id)
            if body.localOnly:
                app_channels.require_local_agents(root, staff_ids)
        return service.create(actor, body.name, body.topic, body.visibility, body.audienceRoleIds, body.userIds,
                              category_id=body.categoryId, initial_agents=staff_ids, local_only=body.localOnly)

    return await _team_call(request, org_id, create)


@router.put(_ORG + "/channels/{channel_id}/place", status_code=204, member=member_auth.ALLOW_TEAM_CHANNEL)
async def place_team_channel(org_id: str, channel_id: str, body: _ChannelPlacement, request: Request):
    return _team_response(await _team_call(request, org_id, lambda service, actor:
        _team_receipt(lambda: service.place_channel(actor, channel_id, body.categoryId, body.beforeChannelId)),
        channel_id=channel_id))


@router.patch(_ORG + "/channels/{channel_id}", member=member_auth.ALLOW_TEAM_CHANNEL)
async def update_team_channel(org_id: str, channel_id: str, body: _TeamChannelChange, request: Request):
    change = body.model_dump(exclude_none=True)
    response = _team_response(await _team_call(request, org_id, lambda service, actor: service.update(
        actor, channel_id, change, member_relay=not app_members.admin_blocked(actor)) or Response(status_code=204),
        channel_id=channel_id))
    done = not isinstance(response, Response) or 200 <= response.status_code < 300
    if "autoContinue" in change and done:       # 开关自动接力是管理动作（ADR-039 第 7 批）
        await asyncio.to_thread(_record_admin_action, request, "chat.manage_channels", "channel.changed",
                                _ORG + "/channels/{channel_id}")
    return response


@router.get(_ORG + "/channels/{channel_id}/card", member=member_auth.ALLOW_TEAM_CHANNEL)
async def team_channel_card(org_id: str, channel_id: str, request: Request):
    return _team_response(await _team_call(request, org_id, lambda service, actor: service.card(
        actor, channel_id, agents=app_channels.channel_agents(_pkg()._root(org_id), include_main=True)), channel_id=channel_id))


@router.delete(_ORG + "/channels/{channel_id}", status_code=204, member=member_auth.ALLOW_TEAM_CHANNEL)
@router.post(_ORG + "/channels/{channel_id}/unarchive", status_code=204, member=member_auth.ALLOW_TEAM_CHANNEL)
async def archive_team_channel(org_id: str, channel_id: str, request: Request):
    return _team_response(await _team_call(request, org_id, lambda service, actor:
        _team_receipt(lambda: service.archive(actor, channel_id, request.method == "DELETE")), channel_id=channel_id))


class _ChannelDelete(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, max_length=200)


@router.post(_ORG + "/channels/{channel_id}/delete", status_code=204)
async def delete_team_channel(org_id: str, channel_id: str, body: _ChannelDelete, request: Request):
    """所有者永久删掉一个频道：消息、话题、话题上的 Mission、投票卡一起删，找不回来。要打一遍频道名确认；
    频道里还有 agent 在做事时拒绝。删之前先写一条持久审计。"""
    from src.gateway.audit import append_audit
    root = _pkg()._root(org_id)

    def delete(service, actor):
        if not actor.is_owner:
            return _error(403, "forbidden", "删除频道只有所有者能做")
        busy = bool(app_channel_agents.runs(root, channel_id))
        try:
            service.delete(actor, channel_id, body.name, busy=busy, dry_run=True)
        except ValueError as error:
            return _error(409, "channel.delete_refused", str(error))
        if not append_audit(root, {"category": "decision", "decision": "allowed", "decision_source": "user",
                                   "operation": "永久删除团队频道", "operation_kind": "irreversible",
                                   "channel": channel_id}, durable=True):
            return _error(503, "audit_unavailable", "审计未能保存，没有删除")
        try:
            service.delete(actor, channel_id, body.name, busy=busy)
        except ValueError as error:
            return _error(409, "channel.delete_refused", str(error))
        return Response(status_code=204)

    return _team_response(await _team_call(request, org_id, delete, channel_id=channel_id))


@router.get(_ORG + "/channels/{channel_id}/consultations", member=member_auth.ALLOW_TEAM_CHANNEL)
async def channel_consultations(org_id: str, channel_id: str, request: Request):
    """agent 之间互相咨询还没有：能读这个频道的人看到空列表。"""
    def read(service, actor):
        if not service.can_read(actor, channel_id):
            raise LookupError("没有这个频道")
        return {"consultations": []}

    return _team_response(await _team_call(request, org_id, read, channel_id=channel_id))


@router.get(_ORG + "/channels/{channel_id}/consultations/{consultation_id}", member=member_auth.ALLOW_TEAM_CHANNEL)
async def channel_consultation(org_id: str, channel_id: str, consultation_id: str, request: Request):
    def read(service, actor):
        if not service.can_read(actor, channel_id):
            raise LookupError("没有这个频道")
        raise LookupError("没有这次咨询")

    return _team_response(await _team_call(request, org_id, read, channel_id=channel_id))


@router.get(_ORG + "/channels/{channel_id}/follow-ups", member=member_auth.ALLOW_TEAM_CHANNEL)
async def channel_follow_ups(org_id: str, channel_id: str, request: Request):
    """agent 约好之后回来跟进（回传）还没有：空列表。"""
    def read(service, actor):
        if not service.can_read(actor, channel_id):
            raise LookupError("没有这个频道")
        return {"followUps": []}

    return _team_response(await _team_call(request, org_id, read, channel_id=channel_id))


@router.post(_ORG + "/channels/{channel_id}/join", status_code=204, member=member_auth.ALLOW_TEAM_CHANNEL)
@router.post(_ORG + "/channels/{channel_id}/leave", status_code=204, member=member_auth.ALLOW_TEAM_CHANNEL)
async def join_team_channel(org_id: str, channel_id: str, request: Request):
    return _team_response(await _team_call(request, org_id, lambda service, actor:
        _team_receipt(lambda: service.join(actor, channel_id, request.url.path.endswith("/join"))), channel_id=channel_id))


@router.post(_ORG + "/channels/{channel_id}/members", status_code=204, member=member_auth.ALLOW_TEAM_CHANNEL)
async def add_team_channel_member(org_id: str, channel_id: str, body: _ChannelPerson, request: Request):
    if (body.userId is None) == (body.agentId is None):
        return _error(422, "invalid", "要么加一个人（userId），要么加一个 agent（agentId）")
    if body.agentId is None:
        return _team_response(await _team_call(request, org_id, lambda service, actor:
            _team_receipt(lambda: service.set_person(actor, channel_id, body.userId, True)), channel_id=channel_id))
    if not is_team_channel(channel_id):
        return _error(404, "not_found", "没有这个频道")
    staff, refused = await asyncio.to_thread(_channel_agent, _pkg()._root(org_id), body.agentId, include_main=True)
    if refused is not None:
        return refused

    def add(service, actor):
        if service.includes_local_channel(actor, [channel_id]):
            app_channels.require_local_agents(service.registry.root, [staff])
        return _team_receipt(lambda: service.set_agent(actor, channel_id, staff, True))

    return _team_response(await _team_call(request, org_id, add, channel_id=channel_id))


@router.delete(_ORG + "/channels/{channel_id}/members/agents/{agent_id}", status_code=204)
async def remove_team_channel_agent(org_id: str, channel_id: str, agent_id: str, request: Request):
    staff = await asyncio.to_thread(_channel_member_handle, _pkg()._root(org_id), agent_id)
    if staff is None:
        return _error(404, "not_found", "没有这个 agent")
    return _team_response(await _team_call(request, org_id, lambda service, actor:
        _team_receipt(lambda: service.set_agent(actor, channel_id, staff, False)), channel_id=channel_id))


@router.delete(_ORG + "/channels/{channel_id}/members/people/{person_id}", status_code=204, member=member_auth.ALLOW_TEAM_CHANNEL)
async def remove_team_channel_member(org_id: str, channel_id: str, person_id: str, request: Request):
    return _team_response(await _team_call(request, org_id, lambda service, actor:
        _team_receipt(lambda: service.set_person(actor, channel_id, person_id, False)), channel_id=channel_id))


@router.get(_ORG + "/channels/{channel_id}/roster", member=member_auth.ALLOW_TEAM_CHANNEL)
async def team_channel_roster(org_id: str, channel_id: str, request: Request):
    return _team_response(await _team_call(request, org_id, lambda service, actor:
        {"members": service.roster(actor, channel_id, agents=app_channels.channel_agents(_pkg()._root(org_id), include_main=True))},
        channel_id=channel_id))


@router.get(_ORG + "/channels/{channel_id}/permissions", member=member_auth.ALLOW_TEAM_CHANNEL)
async def team_channel_permissions(org_id: str, channel_id: str, request: Request):
    return _team_response(await _team_call(request, org_id, lambda service, actor:
        {"overrides": service.overrides(actor, channel_id)}, channel_id=channel_id))


@router.put(_ORG + "/channels/{channel_id}/permissions", member=member_auth.ALLOW_TEAM_CHANNEL)
async def set_team_channel_permission(org_id: str, channel_id: str, body: _ChannelOverride, request: Request):
    if body.target.type not in ("person", "role"):
        return _error(400, "invalid", "频道权限例外的对象必须是成员或身份组")
    return _team_response(await _team_call(request, org_id, lambda service, actor:
        service.set_override(actor, channel_id, body.target.model_dump(), body.allow, body.deny)
        or Response(status_code=204), channel_id=channel_id))


@router.post(_ORG + "/channels/{channel_id}/read", status_code=204, member=member_auth.ALLOW_TEAM_OR_DM)
async def mark_team_channel_read(org_id: str, channel_id: str, request: Request):
    if is_person_dm(channel_id):
        return await _person_dm_call(request, org_id, lambda direct, actor:
                                     _team_receipt(lambda: direct.mark_read(actor, channel_id)))
    return _team_response(await _team_call(request, org_id, lambda service, actor:
        _team_receipt(lambda: service.read(actor, channel_id)), channel_id=channel_id))


@router.get(_ORG + "/channels/{channel_id}/reads", member=member_auth.ALLOW_PERSON_DM)
async def direct_message_reads(org_id: str, channel_id: str, request: Request):
    if not is_person_dm(channel_id):
        return _error(404, "not_found", "没有这个私聊")
    return await _person_dm_call(request, org_id, lambda direct, actor: {"reads": direct.reads(actor, channel_id)})


class _ChannelMuteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


@router.put(_ORG + "/channels/{channel_id}/mute", status_code=204, member=member_auth.ALLOW_TEAM_CHANNEL)
@router.delete(_ORG + "/channels/{channel_id}/mute", status_code=204, member=member_auth.ALLOW_TEAM_CHANNEL)
async def mute_team_channel(org_id: str, channel_id: str, request: Request, body: _ChannelMuteBody | None = None):
    return _team_response(await _team_call(request, org_id, lambda service, actor:
        _team_receipt(lambda: service.set_muted(actor, channel_id, request.method == "PUT")), channel_id=channel_id))


@router.get(_ORG + "/refs/{ref_id}", member=member_auth.ALLOW)
async def id_ref(org_id: str, ref_id: str, request: Request):
    """文字里的内部编号显示成小标签：看板任务、频道消息、制品。每一种都按它原有的可见性核对，
    看不到的和不存在的一律 404（不说是哪一种）。"""
    from src.web import app_board
    from src.workflow.board.store import Board, NotFound
    from src.workflow.members.registry import Damaged, Missing, Refused
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if who.is_owner and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", _NEEDS_OWNER)
    if not 1 <= len(ref_id) <= 128:
        return _error(404, "not_found", "没有这个编号")

    def resolve():
        try:
            issue = Board(root).issue(ref_id)
            if app_board.can_see(issue, who):
                return {"kind": "task", "id": issue["id"], "number": issue["number"], "title": issue["title"]}
        except (NotFound, ValueError, OSError):
            pass
        try:
            card = app_channels.channels(root).message_details(
                who, ref_id, load_agents=lambda: app_channels.channel_agents(root, include_main=True))
            return {"kind": "message", "message": card}
        except (Missing, Refused, Damaged, LookupError, ValueError, OSError):
            pass
        if who.is_owner:
            try:
                found = views.artifact(root, ref_id, None)
            except (OSError, ValueError):
                found = None
            if found is not None:
                return {"kind": "file", "id": found["id"], "title": found.get("title") or found["id"],
                        "artifactKind": found.get("kind") or "file", "fileName": None, "contentType": None}
        return None

    found = await asyncio.to_thread(resolve)
    if found is None:
        return _error(404, "not_found", "没有这个编号")
    return JSONResponse(found, headers={"Cache-Control": "no-store"})


@router.get(_ORG + "/messages/{message_id}/card", member=member_auth.ALLOW)
async def team_message_card(org_id: str, message_id: str, request: Request):
    return await _team_call(request, org_id, lambda service, actor: service.message_details(
        actor, message_id, load_agents=lambda: app_channels.channel_agents(_pkg()._root(org_id), include_main=True)))


class _MessageReaction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reaction: str = Field(min_length=1, max_length=REACTION_MAX_LENGTH)


@router.get(_ORG + "/messages/{message_id}/reactions", member=member_auth.ALLOW)
async def team_message_reactions(org_id: str, message_id: str, request: Request):
    return await _team_call(request, org_id, lambda service, actor:
        {"reactions": service.message_reactions(actor, message_id)})


@router.post(_ORG + "/messages/{message_id}/reactions", member=member_auth.ALLOW)
async def add_team_message_reaction(org_id: str, message_id: str, body: _MessageReaction, request: Request):
    return await _team_call(request, org_id, lambda service, actor:
        {"reactions": service.message_reactions(actor, message_id, reaction=body.reaction)})


@router.delete(_ORG + "/messages/{message_id}/reactions", member=member_auth.ALLOW)
async def remove_team_message_reaction(org_id: str, message_id: str, request: Request,
                                       reaction: str = Query(min_length=1, max_length=REACTION_MAX_LENGTH)):
    return await _team_call(request, org_id, lambda service, actor:
        {"reactions": service.message_reactions(actor, message_id, reaction=reaction, enabled=False)})


@router.get(_ORG + "/threads", member=member_auth.ALLOW)
async def list_team_threads(org_id: str, request: Request, tab: str = "all", channelId: str = "",  # noqa: N803
                            agentId: str = "", needsYou: bool = False, mine: bool = False,  # noqa: N803
                            q: str = Query(default="", max_length=512),
                            cursor: str = Query(default="", max_length=64), limit: int = 100):
    return await _team_call(request, org_id, lambda service, actor: service.organization_threads(
        actor, tab=tab, channel_id=channelId, agent_id=agentId, needs_you=needsYou, mine=mine, query=q, cursor=cursor,
        limit=limit), empty_listing={"threads": [], "nextCursor": None})


@router.get(_THREAD, member=member_auth.ALLOW)
async def team_thread_detail(org_id: str, thread_id: str, request: Request):
    if app_issue_chat.is_thread(thread_id):
        return await _issue_chat_call(request, org_id, lambda chat, actor: chat.thread(actor, thread_id))
    return await _team_call(request, org_id, lambda service, actor: service.message_details(actor, thread_id, thread=True))


_ThreadMessageId = Annotated[str, Field(min_length=1, max_length=64)]


class _ThreadCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    channelId: _ThreadMessageId
    contextChannelId: _ThreadMessageId | None = None
    firstMessageId: _ThreadMessageId
    lastMessageId: _ThreadMessageId
    excludedMessageIds: list[_ThreadMessageId] = Field(default_factory=list, max_length=200)
    title: str | None = Field(default=None, max_length=200)


@router.post(_ORG + "/threads", status_code=201, member=member_auth.ALLOW)
async def create_team_thread(org_id: str, body: _ThreadCreate, request: Request):
    return _team_response(await _team_call(
        request, org_id, lambda service, actor: service.create_thread_range(
            actor, body.channelId, body.contextChannelId, body.firstMessageId, body.lastMessageId,
            body.excludedMessageIds, body.title), channel_id=body.channelId,
    ))


class _ThreadPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    firstMessageId: _ThreadMessageId | None = None
    lastMessageId: _ThreadMessageId | None = None
    excludedMessageIds: list[_ThreadMessageId] | None = Field(default=None, max_length=200)
    title: str | None = Field(default=None, max_length=200)


@router.patch(_THREAD, member=member_auth.ALLOW)
async def rename_team_thread(org_id: str, thread_id: str, body: _ThreadPatch, request: Request):
    patch = body.model_dump(exclude_unset=True, exclude={"title"})
    if patch:
        if None in patch.values():
            return _error(422, "invalid", "选段起点、终点和排除项不能为 null")
        return await _team_call(request, org_id, lambda service, actor: service.update_thread_range(
            actor, thread_id, patch, title=body.title, set_title="title" in body.model_fields_set))
    if "title" not in body.model_fields_set:
        return _error(422, "invalid", "需要话题标题或频道选段")
    return await _team_call(request, org_id, lambda service, actor:
                            service.change_thread(actor, thread_id, "title", title=body.title))


@router.delete(_THREAD, status_code=204, member=member_auth.ALLOW)
async def undo_team_thread_range(org_id: str, thread_id: str, request: Request):
    return await _team_call(request, org_id, lambda service, actor:
                            _team_receipt(lambda: service.remove_thread_range(actor, thread_id)))


class _ThreadAction(BaseModel):
    model_config = ConfigDict(extra="forbid")


@router.post(_THREAD + "/move", member=member_auth.ALLOW)
@router.post(_THREAD + "/return", member=member_auth.ALLOW)
@router.post(_THREAD + "/close", member=member_auth.ALLOW)
@router.post(_THREAD + "/reopen", member=member_auth.ALLOW)
@router.post(_THREAD + "/archive", member=member_auth.ALLOW)
@router.post(_THREAD + "/unarchive", member=member_auth.ALLOW)
async def act_team_thread(org_id: str, thread_id: str, request: Request, body: _ThreadAction | None = None):
    action = request.url.path.rsplit("/", 1)[1]
    return await _team_call(request, org_id, lambda service, actor: service.change_thread(actor, thread_id, action))


@router.put(_THREAD + "/follow", member=member_auth.ALLOW)
@router.delete(_THREAD + "/follow", member=member_auth.ALLOW)
async def follow_team_thread(org_id: str, thread_id: str, request: Request, body: _ThreadAction | None = None):
    return await _team_call(request, org_id, lambda service, actor:
                            service.set_thread_follow(actor, thread_id, request.method == "PUT"))


@router.post(_THREAD + "/read", status_code=204, member=member_auth.ALLOW)
async def mark_team_thread_read(org_id: str, thread_id: str, request: Request):
    if app_issue_chat.is_thread(thread_id):
        return await _issue_chat_call(request, org_id, lambda chat, actor:
                                      _team_receipt(lambda: chat.mark_read(actor, thread_id)))
    return await _team_call(request, org_id, lambda service, actor:
                            _team_receipt(lambda: service.mark_thread_read(actor, thread_id)))


@router.get(_ORG + "/channels/{channel_id}/members", member=member_auth.ALLOW)
async def channel_members(org_id: str, channel_id: str, request: Request):
    codex = await _codex_channel(org_id, channel_id, request)
    if isinstance(codex, Response):
        return codex
    if codex:
        root, member, _ = codex
        return _no_store({"members": [{"type": "person", "id": views.owner_id(root)},
                                      {"type": "agent", "id": views.member_agent_id(root, member)}]})
    if app_issue_chat.is_channel(channel_id):
        return await _issue_chat_call(request, org_id, lambda chat, actor: {
            "members": chat.members(actor, channel_id)})
    if is_person_dm(channel_id):
        return await _person_dm_call(request, org_id, lambda direct, actor:
                                     {"members": direct.roster(actor, channel_id)})
    team = await _team_call(request, org_id, lambda service, actor: {"members": [
        {"type": person["type"], "id": person["id"]}
        for person in service.roster(actor, channel_id, agents=app_channels.channel_agents(_pkg()._root(org_id), include_main=True))]},
        channel_id=channel_id)
    if team is not None:
        return team
    answer = await _as_member(request, org_id, channel_id, lambda root, staff, who: {"members": [
        {"type": "person", "id": who.id}, {"type": "agent", "id": views.member_agent_id(root, staff)}]})
    if answer is not None:
        return answer
    root = _main_channel(org_id, channel_id)
    member = _member_channel(org_id, channel_id) if root is None else None
    if member:
        return {"members": [{"type": "person", "id": views.owner_id(member[0])},
                            {"type": "agent", "id": views.member_agent_id(*member)}]}
    if root is None:
        return _error(404, "not_found", "没有这个对话")
    return {"members": views.channel_members(root)}


def _own_assistant(request: Request, org_id: str, channel_id: str):
    """调用人是成员、这条私聊是他自己的私人助理时给 (家, 调用人)；否则 None（ADR-032）。"""
    root = _pkg()._root(org_id)
    who = _who(request, root)
    return (root, who) if app_member_assistant.is_own_channel(root, who, channel_id) else None


async def _own_assistant_call(action):
    from src.workflow.members.personal_space import SpaceUnavailable
    try:
        return await action()
    except app_member_assistant.Unavailable as error:
        return _error(409, "unavailable", str(error))
    except (SpaceUnavailable, OSError):
        return _error(409, "unavailable", "你的个人空间暂时读不出来")


@router.get(_ORG + "/channels/{channel_id}/messages", member=member_auth.ALLOW)
async def channel_messages(org_id: str, channel_id: str, request: Request, before: str = "", limit: int = 100,
                           threadId: str = "",  # noqa: N803 —— 界面的查询参数名
                           anchor: str = Query(default="", max_length=128)):
    if anchor:
        team = await _team_call(request, org_id, lambda service, actor: _no_store({"messages": [
            service.anchored_message(actor, channel_id, anchor, thread=threadId or None)]}), channel_id=channel_id)
        return team if team is not None else _error(404, "not_found", "没有这条消息")
    codex = await _codex_channel(org_id, channel_id, request)
    if isinstance(codex, Response):
        return codex
    if codex:
        root, member, session_id = codex
        return await _lifecycle(request, lambda: _no_store({"messages": [] if threadId else views.member_messages(
            root, member, before=before, limit=limit, codex_session=session_id)}))
    own = _own_assistant(request, org_id, channel_id)
    if own:
        async def read():
            rows = [] if threadId else await asyncio.to_thread(
                app_member_assistant.messages, own[0], own[1].id, before=before, limit=limit)
            return _no_store({"messages": rows})
        return await _own_assistant_call(read)
    if app_issue_chat.is_channel(channel_id):
        return await _issue_chat_call(request, org_id, lambda chat, actor: {
            "messages": chat.messages(actor, channel_id, before=before, limit=limit, thread=threadId or None)})
    if is_person_dm(channel_id):
        if threadId:
            return await _person_dm_call(request, org_id, lambda direct, actor:
                                         _person_dm_empty(direct, actor, channel_id, {"messages": []}))
        return await _person_dm_call(request, org_id, lambda direct, actor:
                                     {"messages": direct.messages(actor, channel_id, before=before, limit=limit)})
    team = await _team_call(request, org_id, lambda service, actor: {"messages": service.messages(
        actor, channel_id, before=before, limit=limit, thread=threadId or None)}, channel_id=channel_id)
    if team is not None:
        return team
    answer = await _as_member(request, org_id, channel_id, lambda root, staff, who: {
        "messages": [] if threadId else views.member_messages(root, staff, before=before, limit=limit,
                                                              viewer=who.id)})
    if answer is not None:
        return answer
    root = _main_channel(org_id, channel_id)
    member = _member_channel(org_id, channel_id) if root is None else None
    if member:
        if not app_staff.owner_proof(request):
            return _error(403, "owner_proof_required", _NEEDS_OWNER)
        if threadId:
            return {"messages": []}
        return _staff_read(lambda: {"messages": views.member_messages(*member, before=before, limit=limit)})
    if root is None:
        return _error(404, "not_found", "没有这个对话")
    if threadId:
        return {"messages": []}
    messages = views.main_messages(root, before=before, limit=limit)
    if app_staff.owner_proof(request):
        messages = await asyncio.to_thread(views.with_proposal_cards, root, messages, latest=not before)
    bridge = _pkg().existing_bridge(root)
    if bridge is not None and not before:
        messages += [views.approval_card(root, item) for item in reversed(bridge.pending_confirmations())]
    return {"messages": messages}


class _ChannelRecommendationDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=4000)


@router.post(_ORG + "/channels/{channel_id}/recommendation", member=member_auth.ALLOW_TEAM_CHANNEL)
async def preview_channel_recommendation(org_id: str, channel_id: str, body: _ChannelRecommendationDraft, request: Request):
    from src.web import app_channel_dispatch, app_channel_recommendations, app_credentials
    from src.workflow.members.recommendation_scope import ScopeChanged, suggestion_source

    text = body.text.strip()
    if not text or "\0" in text or "@" in text or "＠" in text or text.startswith("/"):
        return _error(400, "invalid", "请使用未提及成员或智能体的普通文字草稿")
    root = _pkg()._root(org_id)

    def resolve(service, actor):
        roster = app_channel_recommendations.candidates_in_channel(root, service, actor, channel_id, text)
        try:
            source = suggestion_source(service, actor, channel_id, text)
        except ScopeChanged as error:
            return JSONResponse({"kind": "clarify", "reason": str(error), "humanReview": True},
                                headers={"Cache-Control": "no-store"})
        return actor, roster, source

    inputs = _team_response(await _team_call(request, org_id, resolve, channel_id=channel_id))
    if isinstance(inputs, Response):
        return inputs
    actor, (candidates, owner_id), source = inputs
    try:
        backup_key = await asyncio.to_thread(app_credentials.decisions_backup_key, root)
    except app_credentials.CredentialError:
        backup_key = None
    try:
        recommendation = await app_channel_recommendations.recommend_channel_assignee(
            text, candidates, authoritative_owner_id=owner_id, decisions_api_key=backup_key)
    except app_channel_recommendations.RecommendationUnavailable:
        return _error(503, "unavailable", "暂时无法生成接手建议")
    token = app_channel_dispatch.preview_token(
        org_id, channel_id, actor, text, owner_id, recommendation, source=source)
    if token is not None:
        recommendation["confirmationToken"] = token
    return JSONResponse(recommendation, headers={"Cache-Control": "no-store"})


class _ChannelRecommendationConfirm(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    confirmationToken: str = Field(min_length=1, max_length=32000)


@router.post(_ORG + "/channels/{channel_id}/recommendation/confirm", member=member_auth.ALLOW_TEAM_CHANNEL)
async def confirm_channel_recommendation(org_id: str, channel_id: str, body: _ChannelRecommendationConfirm, request: Request):
    from src.web import app_channel_dispatch

    def resolve(service, actor):
        service.require_standard_processing(actor, channel_id)
        service.roster(actor, channel_id)
        return service, actor

    root = _pkg()._root(org_id)
    access = _team_response(await _team_call(request, org_id, resolve, channel_id=channel_id))
    if isinstance(access, Response):
        return access
    service, actor = access
    try:
        plan = app_channel_dispatch.open_confirmation(body.confirmationToken, org_id, channel_id, actor)
        receipt = await app_channel_dispatch.confirm(root, service, actor, plan)
    except app_channel_dispatch.DispatchError as error:
        return _error(error.status, error.code, str(error))
    except (Refused, PermissionError) as error:
        return _error(403, "forbidden", str(error))
    except LookupError:
        return _error(404, "not_found", "没有这条接手建议")
    except (Damaged, OSError, sqlite3.Error, ValueError):
        return _error(503, "unavailable", "暂时无法派发，请重试同一条建议")
    return JSONResponse(receipt, headers={"Cache-Control": "no-store"})


class _PersonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    personId: str = Field(min_length=1, max_length=120)
    kind: Literal["help", "decision"]
    workRef: str | None = Field(default=None, min_length=1, max_length=120)


class _ChannelCodexOverride(_PersonalCodexModel):
    agentId: str = Field(min_length=1, max_length=128)


class _Post(BaseModel):
    model_config = ConfigDict(extra="allow")
    body: str = ""
    clientId: str | None = None
    threadId: str | None = None
    replyTo: str | None = None
    openThread: bool = False
    personRequests: list[_PersonRequest] = Field(default_factory=list, max_length=1)
    expectedControlEpoch: int | None = Field(default=None, strict=True, ge=0, le=2**53 - 1)
    codexOverride: _ChannelCodexOverride | None = None


def _over_message_limit(length: int, limit: int) -> JSONResponse:
    return JSONResponse({"error": {"code": "message.too_long", "message": f"每条消息最多 {limit} 字",
                                    "params": {"length": length, "max": limit}}}, status_code=413)


async def _attachment_conversation(request: Request, org_id: str, channel_id: str, *, post: bool):
    """频道附件的那道门（见 app_channel_files）：返回当前的人，或拒绝的应答。

    只认团队频道和成员私信。发要能在这里发言；取要读得到这里。看不到这个对话的一律 404。"""
    team = is_team_channel(channel_id)
    if not team and not is_person_dm(channel_id):
        return _error(404, "not_found", "没有这个对话")
    root = _pkg()._root(org_id)

    def check(service, actor):
        target = service if team else app_channels.person_dms(root)
        if not target.can_read(actor, channel_id):
            raise LookupError("没有这个对话")
        if post and not target.can_post(actor, channel_id):
            raise Refused("你不能在这里发附件")
        return actor

    return await _team_call(request, org_id, check)


@router.post(_ORG + "/channels/{channel_id}/attachments", status_code=201, member=member_auth.ALLOW_TEAM_OR_DM)
async def upload_channel_attachment(org_id: str, channel_id: str, request: Request):
    """往频道或成员私信里传一个附件：能在这里发言、并且持有「上传文件」。

    手机经网关来的也走这里：在频道里发文件和发消息一样是日常聊天，所以不按 _member_may 拦手机桥。"""
    from src.web import app_channel_files as files
    from src.workflow.members.channel_attachments import ChannelAttachmentQuotaError, ChannelAttachments

    actor = await _attachment_conversation(request, org_id, channel_id, post=True)
    if isinstance(actor, Response):
        return actor
    root = _pkg()._root(org_id)
    if not app_members.may(root, actor, "material.upload"):
        return _error(403, "forbidden", "发附件需要「上传文件」权限")
    try:
        filename, title, mime, data = await files.read_upload(request)
        saved = await asyncio.to_thread(
            ChannelAttachments(root).save, channel_id=channel_id, uploader_id=actor.id,
            filename=filename, title=title, mime_type=mime, data=data)
    except files.AttachmentError as error:
        return _error(error.status, error.code, str(error))
    except ChannelAttachmentQuotaError as error:
        return _error(413, "quota_exceeded", str(error))
    except ValueError as error:
        return _error(400, "invalid_attachment", str(error))
    except OSError:
        return _error(503, "storage_unavailable", "暂时无法保存附件")
    return JSONResponse(files.described(saved), status_code=201, headers={"Cache-Control": "no-store"})


@router.get(_ORG + "/channels/{channel_id}/attachments/{attachment_id}", member=member_auth.ALLOW_TEAM_OR_DM)
async def channel_attachment(org_id: str, channel_id: str, attachment_id: str, request: Request):
    """取一个附件：读得到这个对话，并且附件就是传在这个对话里的。"""
    from src.web import app_channel_files as files
    from src.workflow.members.channel_attachments import ChannelAttachments

    actor = await _attachment_conversation(request, org_id, channel_id, post=False)
    if isinstance(actor, Response):
        return actor
    try:
        loaded = await asyncio.to_thread(ChannelAttachments(_pkg()._root(org_id)).read_bytes, attachment_id)
    except (OSError, ValueError):
        return _error(503, "storage_unavailable", "暂时无法读取附件")
    if loaded is None or loaded[0].get("channel_id") != channel_id:
        return _error(404, "not_found", "没有这个附件")
    return files.file_response(*loaded)


@router.post(_ORG + "/channels/{channel_id}/messages", member=member_auth.ALLOW)
async def post_message(org_id: str, channel_id: str, body: _Post, request: Request):
    """主人在私聊里发一条：交给主要聊天开一个回合（前面还有回合就排队）。应答是这条消息本身，
    助理的回复之后经实时连接或下一次读取出现。"""
    expected_author = request.headers.get("x-vortoone-expected-author-id")
    if expected_author is not None:
        caller = _who(request, _pkg()._root(org_id))
        if caller is None or caller.id != expected_author:
            return _error(409, "message.account_changed", "登录账号已经更换，请切回原账号再处理待发消息")
    choice = body.codexOverride
    if choice is not None:
        if not _local_personal_codex_owner(_pkg()._root(org_id), request):
            return _error(403, "local_owner_required", "只有本机所有者可以选择本次 Codex 模型")
        if not is_team_channel(channel_id) or body.personRequests:
            return _error(400, "invalid", "本次模型只适用于频道里直接 @ 个人 Codex 的消息")
    if body.personRequests and not is_team_channel(channel_id):
        return _error(400, "invalid", "只有团队频道支持成员请求")
    codex = await _codex_channel(org_id, channel_id, request)
    if isinstance(codex, Response):
        return codex
    if body.expectedControlEpoch is not None and not codex:
        return _error(422, "invalid", "这个对话没有实时 Codex 控制版本")
    own = None if codex else _own_assistant(request, org_id, channel_id)
    if own:
        text = body.body.strip()
        if body.model_extra or body.threadId or body.openThread:
            return _error(422, "message.media_off", "和你的助理私聊目前只支持文字")
        if not text:
            return _error(400, "empty_message", "消息不能为空")
        if len(text) > views.CHAT_MESSAGE_MAX_LENGTH:
            return _over_message_limit(len(text), views.CHAT_MESSAGE_MAX_LENGTH)
        with app_members.member_admin_scope(_via_bridge(request)):
            return await _own_assistant_call(lambda: app_member_assistant.post(
                own[0], own[1].id, text, (body.clientId or "")[:120] or None))
    team_channel = is_team_channel(channel_id)
    person_dm = is_person_dm(channel_id)
    task_channel = app_issue_chat.is_channel(channel_id)
    human_channel = team_channel or person_dm or task_channel
    root = None if human_channel else _main_channel(org_id, channel_id)
    member = codex[:2] if codex else (_member_channel(org_id, channel_id) if root is None and not human_channel else None)
    if not human_channel and root is None and member is None:
        return _error(404, "not_found", "没有这个对话")
    text = body.body.strip()
    extra = dict(body.model_extra or {})
    wanted_media = extra.pop("media", None)
    codex_files = extra.get("attachments") if member and extra.get("attachments") not in (None, []) else None
    if not text and not wanted_media and codex_files is None:
        return _error(400, "empty_message", "消息不能为空")
    if member is None and len(text) > views.CHAT_MESSAGE_MAX_LENGTH:
        return _over_message_limit(len(text), views.CHAT_MESSAGE_MAX_LENGTH)
    client_id = (body.clientId or "")[:120] or None
    if task_channel:
        if set(extra) - {"attachments", "steer"}:
            return _error(400, "invalid", "任务消息包含不认识的字段")
        if (wanted_media is not None or extra.get("attachments") not in (None, [])
                or extra.get("steer") is not None or body.openThread):
            return _error(422, "message.media_off", "任务对话目前支持文字和同一话题的引用")
        return await _issue_chat_call(request, org_id, lambda chat, actor: chat.post(
            actor, channel_id, text, client_id=client_id, thread_id=body.threadId, reply_to=body.replyTo))
    if person_dm:
        if wanted_media is not None or extra or body.threadId or body.openThread:
            return _error(422, "message.media_off", "成员私聊支持文字和同一对话中的引用")
        return await _person_dm_call(request, org_id, lambda direct, actor:
                                     direct.send(actor, channel_id, text, client_id=client_id, reply_to=body.replyTo))
    if wanted_media and not team_channel:
        # GIF 只在人和人的团队频道里：发给 agent 的私聊不带图片（不进模型上下文）
        return _error(422, "message.media_off", "这里不能发 GIF")
    if team_channel:
        if any(value for value in extra.values()):
            return _error(400, "invalid", "团队频道目前支持文字、GIF、引用和线程回复")
        media = None
        if wanted_media:
            allowed = await _team_call(request, org_id, lambda service, actor:
                                       service.require_standard_processing(actor, channel_id))
            if isinstance(allowed, Response):
                return allowed
            media = await _gif_for_message(org_id, wanted_media)
            if isinstance(media, JSONResponse):
                return media
        def post(service, actor):
            digest = None
            if choice is not None:
                workspace = _pkg()._root(org_id)
                member, _ = _personal_codex_member(workspace, choice.agentId)
                if (not actor.is_owner or actor.id != views.owner_id(workspace)
                        or app_channel_agents.mentioned(workspace, service, actor, channel_id, text) != [member["id"]]):
                    raise ValueError("请在本频道只 @ 要使用本次模型的个人 Codex")
                app_channel_agents.check_can_call(workspace, service, actor, channel_id, member["id"])
                _check_codex_choice(choice, _personal_codex_catalog())
                # Pin the exact selection for clientId retries without putting model settings into shared chat.
                digest = hashlib.sha256(choice.model_dump_json().encode()).hexdigest()
            posted, created, local = service.post_with_receipt(
                actor, channel_id, text, client_id=client_id, thread=body.threadId or None,
                reply_to=body.replyTo or None, opened=bool(body.threadId and body.openThread), media=media,
                codex_choice_digest=digest, include_processing_policy=True,
                person_request=body.personRequests[0].model_dump(exclude_none=True) if body.personRequests else None)
            return posted, created, (service, actor) if local else None

        receipt = await _team_call(request, org_id, post)
        if not isinstance(receipt, tuple):
            return receipt
        posted, created, local = receipt
        if local:
            # Do not enter the normal dispatch path, including its main chat bootstrap.
            if created and "@" in text:
                from starlette.background import BackgroundTask
                from src.web.app_local_channel import answer

                return JSONResponse(posted, background=BackgroundTask(answer, *local, channel_id, posted))
            return posted
        driving = None
        if posted.get("threadId"):
            driving = await _note_goal_message(request, org_id, posted, wake=created and not body.personRequests)
        if "@" in text:
            await _pkg()._call_channel_agents(request, org_id, channel_id, posted, replayed=not created, skip=driving,
                                              codex_override=choice.model_dump() if choice else None)
        return posted
    if body.threadId:
        return _error(400, "threads_unsupported", "这里还不支持在话题里回复")
    if codex_files is None and not codex:
        def member_post(root, staff, who):
            if len(text) > views.STAFF_DM_MESSAGE_MAX_LENGTH:
                return _over_message_limit(len(text), views.STAFF_DM_MESSAGE_MAX_LENGTH)
            return app_members.member_send(root, who, staff, text, client_id)

        answer = await _as_member(request, org_id, channel_id,
                                  member_post, dispatch=True)
        if answer is not None:
            return answer
    if member:
        if len(text) > views.STAFF_DM_MESSAGE_MAX_LENGTH:
            return _over_message_limit(len(text), views.STAFF_DM_MESSAGE_MAX_LENGTH)
        if not app_staff.owner_proof(request):
            return _error(403, "owner_proof_required", _NEEDS_OWNER)
        from src.web.routers.computers import direct_local_request, has_computer_owner_proof
        local_owner = direct_local_request(request) and has_computer_owner_proof(request)
        if codex_files is not None and not local_owner:
            return _error(403, "local_owner_required", "请在运行 Codex 的 Mac 上上传并发送附件")
        if not local_owner:
            from src.workflow.staff.registry import StaffRegistry
            staff = _staff_read(lambda: StaffRegistry(member[0]).member(member[1]))
            if isinstance(staff, JSONResponse):
                return staff
            if staff.get("engine") == "codex":
                return _error(403, "local_owner_required", "请在运行 Codex 的 Mac 上打开本机工作区")
        # 执行池只能在事件循环线程里登记任务（见 _as_member 的 dispatch）
        await _pkg()._dispatch_ready(member[0])
        return _staff_read(lambda: app_staff.send(member[0], member[1], text, client_id, local_owner=local_owner,
                                                codex_session=codex[2] if codex else None,
                                                codex_files=codex_files, codex_epoch=body.expectedControlEpoch))
    from src.gateway.personal_handoff import LOCAL_OWNER_REQUIRED, MAX_TASK_CHARS, command_task
    from src.web.routers.computers import (
        direct_local_request, has_computer_owner_proof, has_local_owner_browser_session, has_owner_browser_session,
    )

    personal_handoff = command_task(text)
    if personal_handoff is not None:
        if (root is None or not direct_local_request(request) or not has_computer_owner_proof(request)
                or not member_auth.principal(request, root).is_owner):
            return _error(403, "local_owner_required", LOCAL_OWNER_REQUIRED)
        handoff, task = personal_handoff
        if not task or len(task) > MAX_TASK_CHARS or body.replyTo or body.openThread or any(extra.values()):
            code = handoff.command[1:].replace("-", "_") + "_task_invalid"
            return _error(422, code, f"请发送 1 至 {MAX_TASK_CHARS} 字的纯文字任务。")

    try:
        return await (await _pkg().main_chat_bridge(root)).post(
            text, client_id, require_receipt=True, file_owner=has_computer_owner_proof(request),
            local_browser=has_local_owner_browser_session(request),
            paired_browser=has_owner_browser_session(request),
            **({"personal_handoff": personal_handoff[0].command} if personal_handoff is not None else {}),
        )
    except NoModel:
        return _error(409, "no_ai", "还没有连接模型，没法回复")
    except MessageNotAccepted:
        if personal_handoff:
            return _error(409, "handoff_unavailable", "本机尚未接受这项交接，请重新检测执行器后再试。")
        return _error(409, "message.not_accepted", "主助理未受理这条消息，请稍后重试")


@router.get(_ORG + "/channels/{channel_id}/active-runs", member=member_auth.ALLOW)
async def channel_active_runs(org_id: str, channel_id: str, request: Request):
    codex = await _codex_channel(org_id, channel_id, request)
    if isinstance(codex, Response):
        return codex
    if codex:
        root, member, session_id = codex
        return await _lifecycle(request, lambda: _no_store({"runs": views.member_runs(
            root, member, codex_session=session_id)}))
    own = _own_assistant(request, org_id, channel_id)
    if own:
        return _no_store({"runs": app_member_assistant.runs(own[0], own[1].id)})
    if app_issue_chat.is_channel(channel_id):
        return await _issue_chat_call(request, org_id, lambda chat, actor: chat.active_runs(actor, channel_id))
    if is_person_dm(channel_id):
        return await _person_dm_call(request, org_id, lambda direct, actor:
                                     _person_dm_empty(direct, actor, channel_id, {"runs": []}))
    def team_runs(service, actor):
        if not service.can_read(actor, channel_id):
            raise LookupError("没有这个频道")
        return {"runs": app_channel_agents.runs(_pkg()._root(org_id), channel_id)}

    team = await _team_call(request, org_id, team_runs, channel_id=channel_id)
    if team is not None:
        return team
    answer = await _as_member(request, org_id, channel_id,
                              lambda root, staff, who: {"runs": views.member_runs(root, staff, viewer=who.id)})
    if answer is not None:
        return answer
    root = _main_channel(org_id, channel_id)
    member = _member_channel(org_id, channel_id) if root is None else None
    if member:
        if not app_staff.owner_proof(request):
            return _error(403, "owner_proof_required", _NEEDS_OWNER)
        return _staff_read(lambda: {"runs": views.member_runs(*member)})
    if root is None:
        return _error(404, "not_found", "没有这个对话")
    bridge = _pkg().existing_bridge(root)
    return _no_store({"runs": bridge.active_runs(private_dm=True) if bridge else []})


@router.get(_ORG + "/active-runs", member=member_auth.empty({'runs': []}))
async def active_runs(org_id: str, request: Request):
    """主要聊天和 agent 此刻在跑的；agent 私聊里的事要所有者证明才列。"""
    from src.web import app_work
    root = _pkg()._root(org_id)
    if not member_auth.principal(request, root).is_owner:
        return {"runs": []}
    bridge, staff = _pkg().existing_bridge(root), app_staff.owner_proof(request)
    main = bridge.active_runs() if bridge else []
    approving = {task.id for task, _card in _staff_actions(root)} if staff else set()
    return {"runs": await asyncio.to_thread(app_work.active_runs, root, main, approving, staff=staff)}


@router.get(_ORG + "/task-manager")
async def task_manager(org_id: str, request: Request, since: str = "", doneToday: str = ""):  # noqa: N803 —— 界面的查询参数名
    from src.web import app_work
    root = _pkg()._root(org_id)
    if not member_auth.principal(request, root).is_owner:
        return _error(403, "forbidden", "任务管理器只有所有者能看")
    try:
        after = app_work.since_time(since)
    except ValueError:
        return _error(400, "invalid", "since 要是 ISO 时间")
    bridge, staff = _pkg().existing_bridge(root), app_staff.owner_proof(request)
    main = bridge.active_runs() if bridge else []
    approving = {task.id for task, _card in _staff_actions(root)} if staff else set()
    view = await asyncio.to_thread(app_work.task_manager, root, main, approving, after, staff=staff,
                                   done_today=doneToday == "true")
    return JSONResponse(view, headers={"Cache-Control": "no-store"})


@router.get(_ORG + "/task-manager/{run_id}/steps")
async def task_manager_steps(org_id: str, run_id: str, request: Request):
    from src.web import app_work

    root = _pkg()._root(org_id)
    if not member_auth.principal(request, root).is_owner or not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "任务步骤只有已认证的所有者能看")
    if len(run_id) > 160:
        return _error(404, "not_found", "没有此回合的任务步骤记录")
    bridge = _pkg().existing_bridge(root)
    running = bridge is not None and any(row["runId"] == run_id for row in bridge.active_runs())
    value = await asyncio.to_thread(app_work.task_steps, root, run_id, running=running)
    if value is None:
        return _error(404, "not_found", "没有此回合的任务步骤记录")
    return JSONResponse(value, headers={"Cache-Control": "no-store"})


@router.get(_ORG + "/waiting")
async def waiting_on_me(org_id: str, request: Request, channelId: str = ""):  # noqa: N803 —— 界面的查询参数名
    """等所有者处理的：审批页里那些，加上问他的问题。"""
    from src.web import app_work
    root = _pkg()._root(org_id)
    if not member_auth.principal(request, root).is_owner:
        return _error(403, "forbidden", "这些待办属于所有者")
    bridge, staff = _pkg().existing_bridge(root), app_staff.owner_proof(request)
    rows = [views.approval(root, item) for item in bridge.pending_confirmations()] if bridge else []
    if staff:
        rows += [views.staff_action_approval(root, task, card) for task, card in _staff_actions(root)]
        rows += await asyncio.to_thread(_staff_proposal_approvals, root)
    view = await asyncio.to_thread(app_work.waiting, root, rows, staff=staff, channel_id=channelId)
    return JSONResponse(view, headers={"Cache-Control": "no-store"})


class _StopReason(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reason: str = Field(min_length=1, max_length=500)


@router.post(_ORG + "/runs/{run_id}/stop-reason", status_code=204)
async def stop_reason(org_id: str, run_id: str, body: _StopReason, request: Request):
    """停下一件事之后说一句为什么（只能一次）：这个人下次再找这个 agent 时，它在「之前的对话」里读得到。"""
    root = _pkg()._root(org_id)
    if not member_auth.principal(request, root).is_owner or not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", _NEEDS_OWNER)
    try:
        if not _local_personal_codex_owner(root, request):
            from src.workflow.tasks.tasks import TaskLedger, is_private_managed_codex
            if is_private_managed_codex(await asyncio.to_thread(TaskLedger(root).load, run_id)):
                return _error(404, "run.not_found", "没有这件事")
        await asyncio.to_thread(app_staff.record_stop_reason, root, run_id, body.reason)
    except LookupError:
        return _error(404, "run.not_found", "没有这件事")
    except (ValueError, OSError) as error:
        return _error(409, "run.stop_reason_refused", str(error))
    return Response(status_code=204)


class _DeviceWait(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["retry", "stop"]


@router.post(_ORG + "/runs/{run_id}/device-wait", status_code=204)
async def device_wait(org_id: str, run_id: str, body: _DeviceWait, request: Request):
    """等某台设备（连接的电脑、手机）回来的事：这里没有，如实说明。"""
    if not member_auth.principal(request, _pkg()._root(org_id)).is_owner or not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", _NEEDS_OWNER)
    return _error(404, "run.not_waiting", "这件事没有在等设备")


@router.post(_ORG + "/runs/{run_id}/cancel", status_code=204)
async def cancel_run(org_id: str, run_id: str, request: Request):
    """「停止」：主要聊天的回合走现有 Desktop 的停止路径；专员手上的事走主人的停止决定。"""
    root = _pkg()._root(org_id)
    if run_id.startswith("task-"):
        if not app_staff.owner_proof(request):
            return _error(403, "owner_proof_required", _NEEDS_OWNER)
        try:
            from src.workflow.tasks.tasks import TaskLedger, is_private_managed_codex
            task = TaskLedger(root).load(run_id)
            if is_private_managed_codex(task):
                if not _local_personal_codex_owner(root, request):
                    return _error(403, "local_owner_required", "请在运行 Codex 的 Mac 上停止这项工作")
                from src.workflow.staff import codex_session_control as controls
                from src.workflow.staff.initiators import require_personal_codex_dispatch
                from src.workflow.staff.registry import StaffRegistry
                from src.scheduling.staff_runner import get_staff_service

                registry = StaffRegistry(root)
                staff = registry.member(task.collaboration["dispatch"]["member"])
                session = require_personal_codex_dispatch(root, task, staff, registry.role(staff["role"]))
                stopped = await controls.control(session).interrupt_task(run_id)
                if not stopped and task.status == "queued":
                    stopped = get_staff_service(root).runner.cancel(run_id)
                return Response(status_code=204) if stopped else _error(409, "run_finished", "这件事已经不在进行")
            stopped = app_staff.stop(root, run_id)
        except (ValueError, OSError) as error:
            return _error(409, "staff_unavailable", str(error))
        return Response(status_code=204) if stopped else _error(409, "run_finished", "这件事已经不在进行")
    bridge = _pkg().existing_bridge(root)
    if bridge is None or not await bridge.stop(run_id):
        return _error(409, "run_finished", "这一轮已经结束")
    return Response(status_code=204)


def _gif_error(error: "app_gifs.GifError") -> JSONResponse:
    return _error(error.status, error.code, str(error))


async def _gif_key_owner(request: Request):
    """第三方服务的 Key（GIPHY、语音）只有所有者能看能改，且要已认证的主人连接。"""
    root = os.getcwd()
    if not member_auth.principal(request, root).is_owner:
        return None, _error(403, "forbidden", "只有所有者能管第三方服务的 Key")
    if not views.owner_connection():
        return None, _error(403, "forbidden", "管第三方服务的 Key 需要已认证的主人连接")
    return root, None


async def _gif_key_admin(request: Request, *, write: bool = False):
    """GIPHY 的 Key：持有「管凭据」（``computers.manage_credentials``）的人能看能改（ADR-039 第 2 步第 4 批），
    成员改之前要 15 分钟内凭密码登录过（P3）。GIF 搜的是大家在选图框里打的词，不碰谁的对话。

    语音的 Key 不在这里：它决定语音消息送到哪里，包括所有者私聊里的，仍只给所有者（``_gif_key_owner``）。"""
    root = os.getcwd()
    if not views.owner_connection():
        return None, _error(403, "forbidden", "管第三方服务的 Key 需要已认证的主人连接")
    who = _manager(request, root, "computers.manage_credentials")
    if who is None:
        return None, _error(403, "forbidden", "管第三方服务的 Key 要有「管凭据」权限")
    if write and (refused := _member_reauth_refusal(request, root, "改第三方服务的 Key")) is not None:
        return None, refused
    return root, None


@router.get("/api/app/gif-key", member=member_auth.ALLOW)
async def gif_key(request: Request):
    root, refused = await _gif_key_admin(request)
    return refused or app_gifs.key_view(root)


@router.put("/api/app/gif-key", member=member_auth.ALLOW,
            route_class_override=_admin("computers.manage_credentials", "secret.updated"))
async def save_gif_key(body: Dict[str, Any], request: Request):
    """先拿这个 Key 向 GIPHY 试一次，能用才存。"""
    root, refused = await _gif_key_admin(request, write=True)
    if refused:
        return refused
    if app_gifs.env_managed():
        return _error(409, "gif.env_key", f"这台服务用环境变量 {app_gifs.ENV_KEY} 的 Key，这里不能改")
    try:
        key = app_gifs.check_key_shape(body.get("apiKey"))
    except ValueError as error:
        return _error(400, "gif.key_invalid", str(error))
    try:
        await app_gifs.verify_key(key)
    except app_gifs.GifError as error:
        return _gif_error(error)
    await asyncio.to_thread(app_gifs.save_key, root, key)
    return app_gifs.key_view(root)


@router.delete("/api/app/gif-key", member=member_auth.ALLOW,
               route_class_override=_admin("computers.manage_credentials", "secret.removed"))
async def remove_gif_key(request: Request):
    root, refused = await _gif_key_admin(request, write=True)
    if refused:
        return refused
    if app_gifs.env_managed():
        return _error(409, "gif.env_key", f"这台服务用环境变量 {app_gifs.ENV_KEY} 的 Key，这里不能改")
    await asyncio.to_thread(app_gifs.remove_key, root)
    return app_gifs.key_view(root)


def _gifs_on(root: str) -> bool:
    settings = views.settings(root)
    return bool(settings["gifsAvailable"] and settings["gifs"])


@router.get(_ORG + "/gifs", member=member_auth.ALLOW)
async def search_gifs(org_id: str, request: Request, q: str = "", category: str = "", offset: int = 0,
                      limit: int = 24, lang: str = ""):
    root = _pkg()._root(org_id)
    if _who(request, root) is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if not _gifs_on(root):
        return _error(422, "gif.off", "这个空间没有开 GIF")
    try:
        return await app_gifs.search(root, q=q, category=category, offset=offset, limit=limit, lang=lang,
                                     rating=views.settings(root)["gifRating"])
    except app_gifs.GifError as error:
        return _gif_error(error)


@router.get(_ORG + "/gifs/{gif_id}/media", member=member_auth.ALLOW_GIF_ID)
async def gif_media(org_id: str, gif_id: str, request: Request, size: str = "full"):
    root = _pkg()._root(org_id)
    if _who(request, root) is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if not app_gifs.available(root):
        return _error(422, "gif.off", "这台服务还没有设置 GIPHY 的 API Key")
    try:
        content, kind = await app_gifs.media(root, gif_id, size)
    except app_gifs.GifError as error:
        return _gif_error(error)
    return Response(content=content, media_type=kind,
                    headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"})


async def _gif_for_message(org_id: str, wanted: Any):
    """界面只给 id；标题和尺寸重新向 GIPHY 查。GIF 关着回 422 message.media_off（合同）。"""
    root = _pkg()._root(org_id)
    if not isinstance(wanted, dict) or wanted.get("kind") != "gif" or set(wanted) != {"kind", "id"} \
            or not isinstance(wanted.get("id"), str):
        return _error(422, "message.media_off", "这里只能发 GIF")
    if not _gifs_on(root):
        return _error(422, "message.media_off", "这个空间没有开 GIF")
    try:
        return await app_gifs.message_media(root, wanted["id"])
    except app_gifs.GifError as error:
        if error.status == 404:
            return _error(422, "message.media_not_found", "GIPHY 上没有这个 GIF")
        return _gif_error(error)


def _voice_error(error: "app_voice.VoiceError") -> JSONResponse:
    return _error(error.status, error.code, str(error))


@router.get("/api/app/speech-key")
async def speech_key(request: Request):
    root, refused = await _gif_key_owner(request)
    return refused or app_voice.settings_view(root)


@router.post("/api/app/speech-key/test")
async def test_speech_key(body: Dict[str, Any], request: Request):
    root, refused = await _gif_key_owner(request)
    if refused:
        return refused
    try:
        return await app_voice.test_settings(root, app_voice.check_input(body, root))
    except app_voice.VoiceError as error:
        return _voice_error(error)


@router.put("/api/app/speech-key")
async def save_speech_key(body: Dict[str, Any], request: Request):
    """保存经过转录验证的设置，兼容旧版客户端的 Key 探测。"""
    root, refused = await _gif_key_owner(request)
    if refused:
        return refused
    try:
        token = body.pop("testToken", None)
        record = app_voice.check_input(body, root)
        if token is not None or record["provider"] == "mimo" or record.get("connectionId") or record.get("model"):
            app_voice.check_test(root, record, token)
        else:
            await app_voice.verify(record)
    except app_voice.VoiceError as error:
        return _voice_error(error)
    await asyncio.to_thread(app_voice.save, root, record)
    return app_voice.settings_view(root)


@router.delete("/api/app/speech-key")
async def remove_speech_key(request: Request, backupProvider: str | None = None):  # noqa: N803
    root, refused = await _gif_key_owner(request)
    if refused:
        return refused
    try:
        await asyncio.to_thread(app_voice.remove, root, backupProvider)
    except app_voice.VoiceError as error:
        return _voice_error(error)
    return app_voice.settings_view(root)


def _voice_on(root: str) -> bool:
    settings = views.settings(root)
    return bool(settings["voiceAvailable"] and settings["voiceMessages"])


@router.get(_ORG + "/voice/allowed", member=member_auth.ALLOW)
async def voice_allowed(org_id: str, request: Request):
    root = _pkg()._root(org_id)
    if _who(request, root) is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    return {"allowed": _voice_on(root)}


async def _upload_body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > _pkg()._MAX_VOICE_BODY:
        raise app_voice.VoiceError(413, "voice.too_large", "录音太大了")
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > _pkg()._MAX_VOICE_BODY:
            raise app_voice.VoiceError(413, "voice.too_large", "录音太大了")
    return body


async def _can_read_team(root: str, who, channel_id: str) -> bool:
    return await asyncio.to_thread(lambda: app_channels.channels(root).can_read(who, channel_id))


@router.post(_ORG + "/channels/{channel_id}/voice", member=member_auth.ALLOW_TEAM_CHANNEL)
async def send_voice(org_id: str, channel_id: str, request: Request):
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if not _voice_on(root):
        return _error(422, "voice.off", "这个空间没有开语音消息")
    team = is_team_channel(channel_id)
    main = not team and _main_channel(org_id, channel_id) is not None
    if not team and not main:
        return _error(422, "voice.off_here", "这里不能发语音")
    if main:
        if not who.is_owner:
            return _error(403, "forbidden", "只有所有者能和主助理说话")
    else:
        if who.is_owner and not app_staff.owner_proof(request):
            return _error(403, "owner_proof_required", "团队频道需要已认证的同源会话")
        if not await _can_read_team(root, who, channel_id):
            return _error(404, "not_found", "没有这个频道")
        allowed = await _team_call(request, org_id, lambda service, actor:
                                   service.require_standard_processing(actor, channel_id))
        if isinstance(allowed, Response):
            return allowed
    try:
        fields, upload = app_voice.parse_form(request.headers.get("content-type", ""), await _upload_body(request))
        wanted = app_voice.check_fields(fields)
        if upload is None or not upload[0]:
            raise app_voice.VoiceError(400, "invalid", "没有录音文件")
        kind = app_voice.sniff(upload[0])
        if kind is None:
            raise app_voice.VoiceError(400, "voice.format", "认不出这个录音的格式")
    except app_voice.VoiceError as error:
        return _voice_error(error)
    if main and wanted["threadId"]:
        return _error(400, "threads_unsupported", "这里还不支持在话题里回复")
    try:
        with app_voice.sending(root, channel_id, who.id, wanted["clientId"]):
            return await _deliver_voice(request, root, org_id, channel_id, who.id, wanted, upload[0], kind,
                                        team=team)
    except app_voice.VoiceError as error:
        return _voice_error(error)
    except OSError:
        return _error(409, "voice.not_sent", "暂时保存不了语音，请稍后重试")


async def _deliver_voice(request, root, org_id, channel_id, author, wanted, audio, kind, *, team):
    from src.gateway.main_conversation import main_model_available

    client = wanted["clientId"]
    if team:
        receipt = _team_response(await _team_call(request, org_id, lambda service, actor: service.voice_receipt(
            actor, channel_id, wanted["threadId"], wanted["replyTo"], client), channel_id=channel_id))
        if isinstance(receipt, Response) or receipt:
            return receipt
    else:
        previous = await asyncio.to_thread(
            app_voice.find_sent_main_clip, root, channel=channel_id, author=author, client=client,
            message_exists=lambda mid: views.main_saved_message(root, mid) is not None)
        if previous is not None:
            return {"clipId": previous["id"]}
        if not views.model_connected() and not main_model_available(root):
            return _error(409, "no_ai", "还没有连接模型，没法回复")

    no_words = False
    cache_key = app_voice.transcript_key(root, channel_id, author, client, audio, wanted["language"]) if not team else None
    try:
        text = app_voice.recent_transcript(cache_key) if cache_key is not None else None
        if text is None:
            text = await app_voice.transcribe(root, audio, kind, wanted["language"])
            if cache_key is not None and text:
                app_voice.remember_transcript(cache_key, text)
    except app_voice.VoiceError as error:
        if not team:
            return _voice_error(error)
        text, no_words = "", True
    if not text and not no_words:
        return _error(422, "voice.silent", "没听到说话")

    record = await asyncio.to_thread(app_voice.store_clip, root, audio, kind, channel=channel_id,
                                     scope="team" if team else "main", author=author, client=client)
    meta = app_voice.voice_meta(record, wanted, no_words=no_words)
    if team:
        answer = await _team_call(request, org_id, lambda service, actor: service.post(
            actor, channel_id, text, client_id=wanted["clientId"], thread=wanted["threadId"],
            reply_to=wanted["replyTo"], media={"kind": "voice", **meta}))
        if isinstance(answer, JSONResponse):
            await asyncio.to_thread(app_voice.drop_clip, root, record["id"])
            return answer
        return {"clipId": record["id"]}
    import uuid
    rid = uuid.uuid4().hex
    message_id = views.message_id(rid, "user")
    try:
        await asyncio.to_thread(app_voice.remember_main_voice, root, message_id, meta)
    except OSError:
        await asyncio.to_thread(app_voice.drop_clip, root, record["id"])
        raise
    try:
        from src.web.routers.computers import (
            has_computer_owner_proof, has_local_owner_browser_session, has_owner_browser_session,
        )
        await (await _pkg().main_chat_bridge(root)).post(
            text, client, rid=rid, require_receipt=True, file_owner=has_computer_owner_proof(request),
            local_browser=has_local_owner_browser_session(request),
            paired_browser=has_owner_browser_session(request))
    except (NoModel, MessageNotAccepted) as error:
        await asyncio.to_thread(app_voice.drop_clip, root, record["id"])
        await asyncio.to_thread(app_voice.remember_main_voice, root, message_id, None)
        if isinstance(error, NoModel):
            return _error(409, "no_ai", "还没有连接模型，没法回复")
        return _error(409, "voice.not_sent", "主助理暂时无法接收语音，请稍后重试")
    try:
        await asyncio.to_thread(app_voice.mark_clip_sent, root, record)
    except OSError:
        # The accepted message is also a receipt if saving the replay flag fails.
        pass
    if cache_key is not None:
        app_voice.forget_transcript(cache_key)
    return {"clipId": record["id"]}


@router.get(_ORG + "/voice/{clip_id}/audio", member=member_auth.ALLOW_VOICE_CLIP_ID)
async def voice_audio(org_id: str, clip_id: str, request: Request):
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    record = await asyncio.to_thread(app_voice.clip, root, clip_id)
    if record is None:
        return _error(404, "not_found", "没有这段录音")
    if record.get("scope") == "main":
        allowed = who.is_owner
    else:
        allowed = await _can_read_team(root, who, str(record.get("channel") or ""))
    if not allowed:
        return _error(404, "not_found", "没有这段录音")
    if app_voice.expired(record):
        return _error(410, "voice.expired", "这段录音已经过期")
    content = await asyncio.to_thread(app_voice.audio, root, record)
    if content is None:
        return _error(410, "voice.expired", "这段录音已经不在了")
    return Response(content=content, media_type=record["contentType"],
                    headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"})
