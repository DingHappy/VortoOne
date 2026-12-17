"""新建 agent 页面、agent 详情状态、agent 生命周期与聊天新建 agent 提议卡片路由。"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from contextlib import suppress
from typing import Any, Dict, Literal, Optional
from uuid import UUID
from fastapi import Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from src.web import app_artifact_upload
from src.web import app_views as views
from src.web import app_members, app_staff, member_auth
from src.workflow.members.channels import is_team_channel
from src.workflow.members.registry import MemberRegistry, Refused, is_member_id
from ._common import (
    ADMIN_AUDIT_EVENT,
    _AUTO_REPLY_OFF,
    _AgentChannels,
    _NOT_MEMBER,
    _ORG,
    _PersonalCodexModel,
    _admin,
    _check_codex_choice,
    _personal_codex_catalog,
    _body,
    _channel_agent,
    _channel_member_handle,
    _error,
    _known_agent,
    _lifecycle,
    _local_personal_codex_owner,
    _member_may,
    _members_call,
    _no_store,
    _personal_codex_member,
    _personal_codex_sessions,
    _pkg,
    _staff_of,
    _team_call,
    _via_bridge,
    _who,
)

router = member_auth.MemberAPIRouter()


# ── 新建 agent 页面要的几项 ───────────────────────────────────────────────────

@router.get(_ORG + "/agent-setup")
async def new_agent_setup(org_id: str):
    """新 agent 从哪套 AI 设置开始：这里不存上一次的设置，新 agent 都用默认模型，所以是 null。"""
    _pkg()._root(org_id)
    return {"setup": None}


@router.post(_ORG + "/agent-setup")
async def apply_agent_setup(org_id: str):
    """给一批 agent 换 AI：和 agent 的「大脑」页一样，换模型要经提议核对，这里不直接改。"""
    _pkg()._root(org_id)
    return _error(409, "agent_setup.by_proposal", "给 agent 换模型要经提议、在审批里批准，请让助理提议")


@router.get(_ORG + "/credentials/platform")
async def platform_key(org_id: str):
    """平台有没有现成的模型可用（不用自己填 Key）：就是这台服务有没有接上模型。"""
    _pkg()._root(org_id)
    return {"available": bool(views.model_connected())}


@router.post(_ORG + "/agents/{agent_id}/audience/mail-loss")
async def agent_mail_loss(org_id: str, agent_id: str):
    """改 agent 服务谁时会失去哪些人的邮箱：这里 agent 不接邮箱，所以没有。"""
    if _agent(org_id, agent_id) is None:
        return _error(404, "not_found", "没有这个角色")
    return {"mailboxes": []}


@router.get(_ORG + "/me/assistant-trust", member=member_auth.ALLOW)
async def assistant_trust(org_id: str, request: Request):
    """我的助理什么时候先问我（ADR-032 A6）：所有者是主助理，成员是他自己的私人助理。"""
    from src.web import app_assistant_trust
    from src.workflow.members.personal_space import SpaceUnavailable
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None or (not who.is_owner and not is_member_id(who.id)):
        return _error(403, "forbidden", _NOT_MEMBER)
    try:
        return _no_store(await asyncio.to_thread(app_assistant_trust.status, root, who))
    except (SpaceUnavailable, OSError):
        return _error(409, "unavailable", "暂时读不出你的助理设置")


@router.put(_ORG + "/me/assistant-trust", member=member_auth.ALLOW)
async def set_assistant_trust(org_id: str, request: Request):
    from src.web import app_assistant_trust
    from src.workflow.members.personal_space import SpaceUnavailable
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None or (not who.is_owner and not is_member_id(who.id)):
        return _error(403, "forbidden", _NOT_MEMBER)
    if who.is_owner and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "修改助理的授权档位需要已认证的同源会话")
    body = await _body(request)
    if not isinstance(body, dict) or set(body) != {"level"}:
        return _error(400, "invalid", "只能改 level")

    def run():
        if who.is_owner:
            return app_assistant_trust.change(root, who, body["level"])
        with MemberRegistry(root).while_member_active(who):
            return app_assistant_trust.change(root, who, body["level"])

    try:
        return _no_store(await asyncio.to_thread(run))
    except ValueError as error:
        return _error(400, "invalid", str(error))
    except Refused:
        return _error(403, "forbidden", _NOT_MEMBER)
    except (SpaceUnavailable, OSError):
        return _error(409, "unavailable", "暂时保存不了你的助理设置")


# ── agent 详情页的几项：如实给现在的状态 ─────────────────────────────────────

@router.get(_ORG + "/agent-groups", member=member_auth.ALLOW)
async def agent_groups(org_id: str, request: Request):
    """agent 分组：就是已登记的部门（只读）。"""
    root = _pkg()._root(org_id)
    if _who(request, root) is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    try:
        return {"groups": await asyncio.to_thread(views.agent_groups, root)}
    except (ValueError, OSError) as error:
        return _error(409, "unavailable", str(error))


@router.get(_ORG + "/agents/{agent_id}/learned-skills")
async def learned_skills(org_id: str, agent_id: str):
    """agent 自己学会的技能：这里 agent 不自己写技能（skill-settings 的 agentsImprove 固定关着），所以是空的。"""
    if _agent(org_id, agent_id) is None:
        return _error(404, "not_found", "没有这个角色")
    return {"skills": []}


@router.get(_ORG + "/agents/{agent_id}/channels")
async def agent_channels(org_id: str, agent_id: str, request: Request):
    root = _pkg()._root(org_id)
    staff = await asyncio.to_thread(_channel_member_handle, root, agent_id)
    if staff is None or _agent(org_id, agent_id) is None:
        return _error(404, "not_found", "没有这个角色")
    return await _team_call(request, org_id, lambda service, actor: {"channels": service.agent_channels(actor, staff)},
                            empty_listing={"channels": []})


@router.put(_ORG + "/agents/{agent_id}/channels")
async def set_agent_channels(org_id: str, agent_id: str, request: Request):
    """整组替换 agent 所在的团队频道（只有所有者）。有一项不行就什么都不改。"""
    from pydantic import ValidationError
    root = _pkg()._root(org_id)
    try:
        body = _AgentChannels.model_validate(await _body(request))
    except ValidationError:
        return _error(400, "invalid", "要给出 agent 所在的频道列表")
    if any(entry.autoReply for entry in body.channels):
        return _error(409, "agent_channels.auto_reply_unavailable", _AUTO_REPLY_OFF)
    wanted = [entry.channelId for entry in body.channels]
    if any(not is_team_channel(channel_id) for channel_id in wanted):
        return _error(404, "not_found", "没有这个频道")
    if wanted:
        staff, refused = await asyncio.to_thread(_channel_agent, root, agent_id, include_main=True)
        if refused is not None:
            return refused
    else:                       # 不能再进频道的专员也要能移出频道
        staff = await asyncio.to_thread(_channel_member_handle, root, agent_id)
        if staff is None:
            return _error(404, "not_found", "没有这个角色")

    def replace(service, actor):
        from src.web import app_channels
        if wanted and service.includes_local_channel(actor, wanted):
            app_channels.require_local_agents(root, [staff])
        service.replace_agent_channels(actor, staff, wanted)
        return {"channels": service.agent_channels(actor, staff)}
    return await _team_call(request, org_id, replace)


@router.get(_ORG + "/agents/{agent_id}/member-action-levels", member=member_auth.ALLOW)
async def agent_member_action_levels(org_id: str, agent_id: str, request: Request):
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None or (who.is_owner and not app_staff.owner_proof(request)):
        return _error(403, "forbidden", "需要已认证的成员或所有者会话")

    def run():
        staff_id = _staff_of(root, agent_id) if who.is_owner else app_members.member_staff(root, who, agent_id)
        if staff_id is None:
            raise LookupError("没有这个智能体")
        return app_members.agent_member_action_levels(root, who, staff_id)

    return await _members_call(run)


@router.put(_ORG + "/agents/{agent_id}/member-action-levels/{member_id}", status_code=204, member=member_auth.ALLOW)
async def set_agent_member_action_level(org_id: str, agent_id: str, member_id: str, body: Dict[str, Any],
                                        request: Request):
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None or (who.is_owner and not app_staff.owner_proof(request)):
        return _error(403, "forbidden", "需要已认证的成员或所有者会话")

    def run():
        staff_id = _staff_of(root, agent_id) if who.is_owner else app_members.member_staff(root, who, agent_id)
        if staff_id is None:
            raise LookupError("没有这个智能体")
        app_members.set_agent_member_action_level(root, who, staff_id, member_id, body)

    result = await _members_call(run, write=True)
    return result if isinstance(result, JSONResponse) else Response(status_code=204)


@router.put(_ORG + "/agents/{agent_id}/plan-sharing", member=member_auth.ALLOW)
async def agent_plan_sharing(org_id: str, agent_id: str, request: Request):
    """把用所有者本机个人订阅的 agent 标成共享，成员就能按各自的办事级别叫它；或者收回（ADR-038 第 10 条）。

    只给所有者（要所有者证明，经手机桥不给）：订阅是他本人的。打开时要带 ``acknowledged``，界面先让他看过
    「订阅条款可能不允许给别人用」的提示。个人 Codex 和写代码的 agent 没有这个开关（409）。记一笔团队审计。"""
    from src.gateway.audit import append_audit
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if not who.is_owner or _via_bridge(request):
        return _error(403, "forbidden", "订阅是所有者本人的，只有所有者能决定给不给别人用")
    if not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "共享订阅需要已认证的所有者")
    body = await _body(request)
    if (not isinstance(body, dict) or not isinstance(body.get("shared"), bool)
            or set(body) - {"shared", "acknowledged"}):
        return _error(400, "invalid", "只接受 shared（开或关）和 acknowledged")
    if body["shared"] and body.get("acknowledged") is not True:
        return _error(400, "plan_sharing.unacknowledged", "打开前要先确认订阅条款允许给团队用")
    staff_id = _staff_of(root, agent_id)
    if staff_id is None:
        return _error(404, "not_found", "没有这个角色")

    def run():
        agent = _agent_view(root, staff_id)
        if agent is None or not agent.get("canManagePlanSharing"):
            return None
        MemberRegistry(root).share_plan(who, staff_id, body["shared"])
        append_audit(root, {"category": "event", "event": ADMIN_AUDIT_EVENT, "session": "app", "data": {
            "actor": views.owner_id(root), "byMember": False, "item": "agents",
            "action": "agent.plan_shared" if body["shared"] else "agent.plan_unshared",
            "target": {"agent_id": agent_id}}}, durable=True)
        return _agent_view(root, staff_id)

    try:
        result = await asyncio.to_thread(run)
    except Refused as error:
        return _error(403, "forbidden", str(error))
    except ValueError as error:
        return _error(400, "invalid", str(error))
    except OSError:
        return _error(409, "unavailable", "没改成，稍后再试")
    if result is None:
        return _error(409, "plan_sharing.not_applicable", "这个 agent 不用个人订阅，或者只能给所有者用")
    return _no_store(result)


@router.get(_ORG + "/agents/{agent_id}/member-policy", member=member_auth.ALLOW)
@router.put(_ORG + "/agents/{agent_id}/member-policy", member=member_auth.ALLOW)
async def agent_member_policy(org_id: str, agent_id: str, request: Request, body: Optional[Dict[str, Any]] = None):
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None or (who.is_owner and not app_staff.owner_proof(request)):
        return _error(403, "forbidden", "需要已认证的成员或所有者会话")
    writing = request.method == "PUT"
    if writing and body is None:
        return _error(400, "invalid", "缺少成员权限设置")

    def run():
        staff_id = _staff_of(root, agent_id) if who.is_owner else app_members.member_staff(root, who, agent_id)
        if staff_id is None:
            raise LookupError("没有这个智能体")
        return app_members.agent_member_policy(root, who, staff_id, body if writing else None)

    return await _members_call(run, write=writing)


def _agent_view(root: str, staff_id: str) -> Optional[Dict[str, Any]]:
    return next((a for a in views.agents(root) if a["handle"] == staff_id), None)


# ── 聊天里的新建 agent 提议卡片（主人 2026-11-22 定）：和审批列表是同一份提议、同一套核对 ──────────

async def _agent_proposal_call(request: Request, org_id: str, message_id: str, action, *, kind: str = "member"):
    root = _pkg()._root(org_id)
    if not member_auth.principal(request, root).is_owner or not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "提议卡片只有已认证的所有者能看和决定")

    def run():
        item = views.find_agent_proposal(root, message_id, kind=kind)
        return None if item is None else action(root, item)
    try:
        result = await asyncio.to_thread(run)
    except (ValueError, LookupError, OSError) as error:
        return _error(409, "agent_proposal.unavailable", str(error) or "这份提议已经不在等待")
    return result if result is not None else _error(404, "not_found", "没有这份提议")


def _decide_card(root: str, item: Dict[str, Any], approve: bool) -> Dict[str, Any]:
    from src.workflow.staff.approvals import StaffApprovals
    from src.workflow.staff.owner_confirmation import owner_route
    if item["status"] != "pending":
        raise ValueError("这份提议已经处理过了")
    if views.proposal_expired(item):
        raise ValueError("这份提议已经过期，请让助理重新提")
    with owner_route(root):
        StaffApprovals(root).decide(item["id"], approve, item["digest"], nonce=item["nonce"],
                                    round=item["round"], instance=item["instance"])
    return next(row for row in StaffApprovals(root).list() if row["id"] == item["id"])


@router.get(_ORG + "/agent-proposals/{message_id}")
async def agent_proposal(org_id: str, message_id: str, request: Request):
    return await _agent_proposal_call(request, org_id, message_id,
                                      lambda root, item: views.agent_proposal(root, item, can_decide=True))


@router.post(_ORG + "/agent-proposals/{message_id}/create")
async def create_proposed_agent(org_id: str, message_id: str, request: Request):
    """「创建」：按卡片上这一版批准提议，登记处照常核对岗位、实例和摘要。"""
    def run(root, item):
        decided = _decide_card(root, item, True)
        card = views.agent_proposal(root, decided, can_decide=True)
        return {"agent": _agent_view(root, item["snapshot"]["data"]["id"]), "proposal": card, "ai": "model",
                "testChannelId": None}
    return await _agent_proposal_call(request, org_id, message_id, run)


@router.post(_ORG + "/agent-proposals/{message_id}/deny")
async def deny_proposed_agent(org_id: str, message_id: str, request: Request):
    return await _agent_proposal_call(request, org_id, message_id, lambda root, item: views.agent_proposal(
        root, _decide_card(root, item, False), can_decide=True))


@router.post(_ORG + "/agent-proposals/{message_id}/ask")
async def ask_about_proposed_agent(org_id: str, message_id: str, request: Request):
    """「请管理员决定」：这里只有所有者能决定，而所有者已经看得到这张卡片。"""
    def run(root, item):
        raise ValueError("这份提议只有所有者能决定，所有者已经看得到")
    return await _agent_proposal_call(request, org_id, message_id, run)


@router.post(_ORG + "/agent-proposals/{message_id}/routine")
async def proposed_agent_routine(org_id: str, message_id: str, request: Request):
    def run(root, item):
        raise ValueError("这份提议没有附带例行工作；需要的话请让助理另提一份例行工作提议")
    return await _agent_proposal_call(request, org_id, message_id, run)


@router.post(_ORG + "/team-proposals/{message_id}/create")
async def create_proposed_team(org_id: str, message_id: str, request: Request):
    """「创建」：按卡片上这一版批准整张开通单（岗位、agent、部门、例行工作一起登记）。"""
    return await _agent_proposal_call(request, org_id, message_id, lambda root, item: {
        "card": views.team_proposal(root, _decide_card(root, item, True)), "noAi": []}, kind="bundle")


@router.post(_ORG + "/team-proposals/{message_id}/deny")
async def deny_proposed_team(org_id: str, message_id: str, request: Request):
    return await _agent_proposal_call(request, org_id, message_id, lambda root, item: {
        "card": views.team_proposal(root, _decide_card(root, item, False))}, kind="bundle")


@router.post(_ORG + "/team-proposals/{message_id}/undo")
async def undo_proposed_team(org_id: str, message_id: str, request: Request):
    def run(root, item):
        raise ValueError("登记了就不能一键撤回；要停用这些 agent 或例行工作，请让助理提议")
    return await _agent_proposal_call(request, org_id, message_id, run, kind="bundle")


@router.patch(_ORG + "/team-proposals/{message_id}/agents/{handle}")
async def adjust_proposed_team_agent(org_id: str, message_id: str, handle: str, request: Request):
    def run(root, item):
        raise ValueError("批的是卡片上的这一版；要改内容，请让助理重新提")
    return await _agent_proposal_call(request, org_id, message_id, run, kind="bundle")


class _PersonalCodexCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, max_length=80)
    handle: str = Field(min_length=2, max_length=32)
    project: str = Field(default="", max_length=100)
    model: str = Field(default="", max_length=80)
    effort: str = Field(default="", max_length=12)


@router.get(_ORG + "/personal-codex-agent")
async def personal_codex_availability(org_id: str, request: Request, refresh: bool = False):
    from src.agents.external_workers import personal_codex_availability as probe
    from src.web.routers.computers import direct_local_request, has_computer_owner_proof
    from src.workflow.workbench.resident_projects import load_resident_projects

    root = _pkg()._root(org_id)
    if (not direct_local_request(request) or not member_auth.principal(request, root).is_owner
            or not has_computer_owner_proof(request)):
        return _error(403, "local_owner_required", "请在运行 Codex 的 Mac 上打开本机工作区")
    availability = await asyncio.to_thread(probe, refresh=refresh)
    projects = await asyncio.to_thread(load_resident_projects)
    catalog = await asyncio.to_thread(_personal_codex_catalog) if availability["status"] == "ready" else {}
    return _no_store({**availability, **catalog, "projects": [project["name"] for project in projects]})


@router.post(_ORG + "/personal-codex-agent")
async def create_personal_codex_agent(org_id: str, request: Request, body: _PersonalCodexCreate):
    from src.agents.external_workers import personal_codex_status
    from src.web.routers.computers import direct_local_request, has_computer_owner_proof
    from src.workflow.staff.agent_lifecycle import create_personal_codex

    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    if not direct_local_request(request) or not who.is_owner or not has_computer_owner_proof(request):
        return _error(403, "local_owner_required", "请在运行 Codex 的 Mac 上打开本机工作区")

    def run():
        if personal_codex_status() != "ready":
            raise ValueError("请在当前服务所在电脑的官方 Codex 中登录自己的 ChatGPT 账号，再试一次")
        if body.model or body.effort:
            _check_codex_choice(body, _personal_codex_catalog())
        staff_id = create_personal_codex(root, who, name=body.name, handle=body.handle, project=body.project,
                                         model=body.model, effort=body.effort)
        return _agent_view(root, staff_id)

    return await _lifecycle(request, run)


_CODEX_SESSIONS = _ORG + "/personal-codex-agent/{agent_id}/sessions"
_CODEX_SESSION = _CODEX_SESSIONS + "/{session_id}"


class _CodexWorkSource(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    channelId: str = Field(min_length=1, max_length=100)
    issueId: str = Field(min_length=1, max_length=100)
    threadId: str | None = Field(default=None, max_length=100)
    messageId: str | None = Field(default=None, max_length=100)


class _NewCodexSession(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: str = Field(min_length=1, max_length=80)
    managed: bool = False
    controller: Literal["human", "agent"] | None = None
    work: _CodexWorkSource | None = None


class _EditCodexSession(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: str | None = Field(default=None, min_length=1, max_length=80)
    archived: bool | None = None
    managed: Literal[True] | None = None


@router.get(_CODEX_SESSIONS)
async def list_codex_sessions(org_id: str, agent_id: str, request: Request):
    root = _pkg()._root(org_id)
    if not _local_personal_codex_owner(root, request):
        return _error(403, "local_owner_required", "请在运行 Codex 的 Mac 上打开本机工作区")

    def run():
        from src.workflow.staff import codex_session_control as controls
        from src.workflow.staff.codex_managed import project_enabled, role_for
        member, sessions = _personal_codex_sessions(root, agent_id)
        available = controls.enabled() and (not role_for(root, member).get("project_binding") or project_enabled())
        listing = sessions.list()
        for row in listing:
            if (available and not row.get("managed") and not row["archived"] and not row["running"]
                    and row["threadId"] is None and row["id"] != "default"):
                row["canEnableManaged"] = True
        return _no_store({"sessions": listing, "managedAvailable": controls.enabled(),
                          "projectManagedAvailable": controls.enabled() and project_enabled()})

    return await _lifecycle(request, run)


@router.post(_CODEX_SESSIONS)
async def create_codex_session(org_id: str, agent_id: str, body: _NewCodexSession, request: Request):
    root = _pkg()._root(org_id)
    if not _local_personal_codex_owner(root, request):
        return _error(403, "local_owner_required", "请在运行 Codex 的 Mac 上打开本机工作区")

    def run():
        from src.workflow.staff import codex_session_control as controls
        from src.workflow.staff.codex_managed import bind_work, project_enabled, role_for, validate_work_source

        member, sessions = _personal_codex_sessions(root, agent_id)
        if body.managed and not controls.enabled():
            return _codex_error(409, "runtime_disabled", "本机尚未启用实时 Codex 会话")
        if not body.managed and (body.controller is not None or body.work is not None):
            return _codex_error(422, "invalid", "控制方式和工作来源只可用于实时会话")
        role = role_for(root, member)
        if body.managed and role.get("project_binding") and not project_enabled():
            return _codex_error(409, "project_disabled", "本机尚未启用实时项目副本")
        source = validate_work_source(root, _who(request, root), body.work.model_dump(exclude_none=True)) if body.work else None
        created = sessions.create(body.title)
        if body.managed:
            session = sessions.session(created["id"], writable=True)
            controller = body.controller or "human"
            controls.initialize(session, controller=controller, allow_agent=controller == "agent")
            if source:
                bind_work(session, source)
            created = session.view()
        return JSONResponse(created, status_code=201, headers={"Cache-Control": "no-store"})

    return await _lifecycle(request, run)


@router.patch(_CODEX_SESSION)
async def edit_codex_session(org_id: str, agent_id: str, session_id: str, body: _EditCodexSession, request: Request):
    from src.workflow.staff import codex_session_control as controls
    from src.workflow.staff.codex_managed import project_enabled, role_for

    root = _pkg()._root(org_id)
    if not _local_personal_codex_owner(root, request):
        return _error(403, "local_owner_required", "请在运行 Codex 的 Mac 上打开本机工作区")
    if sum(change is not None for change in (body.title, body.archived, body.managed)) != 1:
        return _error(400, "invalid", "每次只修改一个会话设置")

    if body.archived:
        import subprocess

        try:
            member, sessions = _personal_codex_sessions(root, agent_id)
            session = sessions.session(session_id)
            if controls.is_managed(session):
                async def archive():
                    if not _local_personal_codex_owner(root, request):
                        raise controls.ControlError("local_owner_required", "无法核对当前所有者", status=403)
                    from src.workflow.staff.codex_managed_project import ManagedProject

                    role = role_for(root, member)
                    project = ManagedProject(session, role) if role.get("project_binding") else None
                    return await asyncio.to_thread(sessions.archive, session_id, True,
                                                   preflight=project.verify_checkpoint if project else None)

                return _no_store(await controls.control(session).archive_ready(archive))
        except controls.ControlError as error:
            return _codex_error(error.status, error.code, str(error))
        except (OSError, ValueError, subprocess.CalledProcessError):
            return _codex_error(409, "session_unavailable", "请核对会话执行状态和项目检查点后再归档")

    def run():
        member, sessions = _personal_codex_sessions(root, agent_id)
        if body.title is not None:
            return _no_store(sessions.rename(session_id, body.title))
        if body.managed:
            session = sessions.session(session_id, writable=True)
            if session.managed():
                return _no_store(session.view())
            if session.id == "default" or session.thread_id():
                return _codex_error(409, "legacy_external_ownership", "原线程继续使用旧版 Codex 执行方式")
            if role_for(root, member).get("project_binding") and not project_enabled():
                return _codex_error(409, "project_disabled", "本机尚未启用实时项目副本")
            try:
                controls.initialize(session, controller="agent", allow_agent=True)
            except controls.ControlError as error:
                return _codex_error(error.status, error.code, str(error))
            return _no_store(session.view())
        return _no_store(sessions.archive(session_id, body.archived))

    return await _lifecycle(request, run)


def _codex_error(status: int, code: str, message: str) -> JSONResponse:
    result = _error(status, code, message)
    result.headers["Cache-Control"] = "no-store"
    return result


def _runtime_access(root, agent_id, session_id, request, *, write=False):
    from src.workflow.staff import codex_session_control as controls

    if not _local_personal_codex_owner(root, request):
        raise controls.ControlError("local_owner_required", "请在运行 Codex 的 Mac 上打开本机工作区", status=403)
    try:
        member, sessions = _personal_codex_sessions(root, agent_id)
        session = sessions.session(session_id, writable=write)
    except ValueError as error:
        raise controls.ControlError("session_unavailable", "这个个人 Codex 会话当前不可用", status=404) from error
    if not controls.is_managed(session):
        raise controls.ControlError("legacy_session", "此会话使用旧版 Codex 执行方式", status=404)
    if write and not controls.enabled():
        raise controls.ControlError("runtime_disabled", "实时执行已暂停，历史和队列仍可查看")
    return member, sessions.owner, session


async def _codex_runtime_call(org_id, agent_id, session_id, request, action, *, write=False, status=200):
    from src.workflow.staff import codex_session_control as controls
    from src.workflow.members.registry import Refused

    root = _pkg()._root(org_id)
    try:
        member, owner, session = _runtime_access(root, agent_id, session_id, request, write=write)
        result = await action(root, member, owner, session, controls.control(session))
        _runtime_access(root, agent_id, session_id, request, write=write)
    except controls.ControlError as error:
        return _codex_error(error.status, error.code, str(error))
    except (ValueError, Refused, OSError):
        return _codex_error(409, "session_unavailable", "当前会话或授权已变化，请刷新后核对")
    if isinstance(result, Response):
        return result
    return JSONResponse(result, status_code=status, headers={"Cache-Control": "no-store"})


@router.get(_CODEX_SESSION + "/runtime")
async def codex_runtime(org_id: str, agent_id: str, session_id: str, request: Request):
    async def action(root, member, owner, session, control):
        from src.workflow.staff.codex_managed import run_config, runtime_details
        state = await control.runtime()
        if state["status"] == "reconciling" and not session.archived():
            await control.reconcile(authorize=lambda: _runtime_access(root, agent_id, session_id, request, write=True),
                                    config=run_config(root, member, owner, session))
            state = await control.runtime()
        return {**state, **await asyncio.to_thread(runtime_details, root, member, session, _who(request, root))}

    return await _codex_runtime_call(org_id, agent_id, session_id, request, action)


@router.get(_CODEX_SESSION + "/events")
async def codex_runtime_events(org_id: str, agent_id: str, session_id: str, request: Request,
                               after: int = Query(default=0, ge=0)):
    async def action(root, member, owner, session, control):
        if "text/event-stream" not in request.headers.get("accept", ""):
            return await control.events(after)
        from src.workflow.staff.codex_session_control import ControlError

        async def stream():
            sequence = after
            while not await request.is_disconnected():
                try:
                    _runtime_access(root, agent_id, session_id, request)
                    page = await control.events(sequence)
                except (ControlError, OSError, ValueError):
                    return
                events = page.get("events", [])
                if events:
                    sequence = events[-1]["seq"]
                yield f"id: {sequence}\ndata: {json.dumps(page, ensure_ascii=False)}\n\n"
                if page.get("gap") or page.get("reset"):
                    return
                await asyncio.sleep(0.6)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    return await _codex_runtime_call(org_id, agent_id, session_id, request, action)


@router.get(_CODEX_SESSION + "/history")
async def codex_runtime_history(org_id: str, agent_id: str, session_id: str, request: Request,
                                cursor: int | None = Query(default=None, ge=0)):
    async def action(root, member, owner, session, control):
        return await control.history(cursor)

    return await _codex_runtime_call(org_id, agent_id, session_id, request, action)


@router.post(_CODEX_SESSION + "/commands", status_code=202)
async def codex_runtime_command(org_id: str, agent_id: str, session_id: str, body: dict, request: Request):
    async def action(root, member, owner, session, control):
        from src.workflow.staff.codex_managed import run_config, validate_turn_model
        from ._common import _dispatch_ready

        await asyncio.to_thread(validate_turn_model, member, body)
        if body.get("action") in {"send", "enqueue", "resumeQueue"}:
            await _dispatch_ready(root)

        def authorize():
            _runtime_access(root, agent_id, session_id, request, write=True)

        config = run_config(root, member, owner, session, direct=True)
        return await control.command(body, authorize=authorize, config=config)

    return await _codex_runtime_call(org_id, agent_id, session_id, request, action, write=True, status=202)


@router.get(_CODEX_SESSION + "/commands/{command_id}")
async def codex_runtime_receipt(org_id: str, agent_id: str, session_id: str, command_id: str, request: Request):
    async def action(root, member, owner, session, control):
        return await control.receipt(command_id)

    return await _codex_runtime_call(org_id, agent_id, session_id, request, action)


class _CodexShareProgress(BaseModel):
    model_config = ConfigDict(extra="forbid")
    commandId: UUID
    workVersion: str = Field(min_length=64, max_length=64, pattern="^[0-9a-f]+$")
    text: str = Field(min_length=1, max_length=4000)


class _CodexWorkRequestDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    workVersion: str = Field(min_length=64, max_length=64, pattern="^[0-9a-f]+$")


class _CodexWorkSubmission(_CodexWorkRequestDecision):
    model_config = ConfigDict(extra="forbid", strict=False)
    commandId: UUID
    expectedTaskId: str | None = Field(max_length=96, pattern="^task-[a-z0-9-]+$")
    expectedRevision: int | None = Field(strict=True, ge=1, le=100_000)
    deliveryId: str = Field(min_length=64, max_length=64, pattern="^[0-9a-f]+$")
    summary: str = Field(min_length=1, max_length=4000)


@router.get(_CODEX_SESSION + "/work-submission")
async def codex_work_submission_preview(org_id: str, agent_id: str, session_id: str, request: Request):
    from src.workflow.staff.codex_work_submission import work_submission_preview

    async def action(root, member, owner, session, control):
        state = await control.runtime()
        return await asyncio.to_thread(work_submission_preview, root, _who(request, root), member, session,
                                       settled=state["status"] in {"idle", "offline"})

    return await _codex_runtime_call(org_id, agent_id, session_id, request, action)


@router.post(_CODEX_SESSION + "/work-submission")
async def codex_submit_work(org_id: str, agent_id: str, session_id: str, body: _CodexWorkSubmission, request: Request):
    from src.workflow.board.channel_tasks import ManagedDeliveryConflict
    from src.workflow.board.store import WorkChanged
    from src.workflow.staff.codex_session_control import ControlError
    from src.workflow.staff.codex_work_submission import confirm_work_submission
    from src.utils.async_ops import await_thread

    async def action(root, member, owner, session, control):
        if (body.expectedTaskId is None) != (body.expectedRevision is None) or not body.summary.strip():
            raise ControlError("invalid", "请确认当前验收版本并填写提交摘要", status=422)

        def authorize():
            _runtime_access(root, agent_id, session_id, request, write=True)

        async def submit():
            try:
                return await await_thread(confirm_work_submission, root, _who(request, root), member, session,
                                          command_id=str(body.commandId), delivery_id=body.deliveryId,
                                          work_version=body.workVersion, expected_task_id=body.expectedTaskId,
                                          expected_revision=body.expectedRevision, summary=body.summary.strip())
            except ManagedDeliveryConflict as error:
                raise ControlError("submission_conflict", str(error)) from error
            except WorkChanged as error:
                raise ControlError("work_changed", str(error)) from error
            except Refused as error:
                raise ControlError("forbidden", str(error), status=403) from error

        return await control.with_settled_turn(authorize, submit)

    return await _codex_runtime_call(org_id, agent_id, session_id, request, action, write=True)


@router.post(_CODEX_SESSION + "/work-requests/{request_id}/dismiss")
async def codex_dismiss_work_request(org_id: str, agent_id: str, session_id: str, request_id: str,
                                     body: _CodexWorkRequestDecision, request: Request):
    from src.workflow.staff.codex_managed import dismiss_work_request

    async def action(root, member, owner, session, control):
        return await asyncio.to_thread(dismiss_work_request, root, _who(request, root), member,
                                       session, request_id, body.workVersion)

    return await _codex_runtime_call(org_id, agent_id, session_id, request, action, write=True)


@router.post(_CODEX_SESSION + "/share")
async def codex_share_progress(org_id: str, agent_id: str, session_id: str, body: _CodexShareProgress, request: Request):
    from src.workflow.staff.codex_managed import share_work_progress

    async def action(root, member, owner, session, control):
        return await asyncio.to_thread(share_work_progress, root, _who(request, root), member, session,
                                       command_id=str(body.commandId), version=body.workVersion, text=body.text)

    return await _codex_runtime_call(org_id, agent_id, session_id, request, action, write=True)


async def _codex_overview(org_id, agent_id, request, question="", client_id=None):
    from src.web.app_channel_board import private_work_review, private_work_signals
    from src.workflow.staff.codex_managed import work_overview

    root = _pkg()._root(org_id)
    if not _local_personal_codex_owner(root, request):
        return _codex_error(403, "local_owner_required", "请在运行 Codex 的 Mac 上打开本机工作区")

    def run():
        member, sessions = _personal_codex_sessions(root, agent_id)
        actor = _who(request, root)
        result = work_overview(root, actor, agent_id, member, sessions, question, client_id,
                               review_hint=private_work_review)
        result["works"] = private_work_signals(root, actor, agent_id, result["works"])
        return _no_store(result)

    return await _lifecycle(request, run)


class _CodexOverviewQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q: str = Field(min_length=1, max_length=4000)
    clientId: UUID | None = None


@router.get(_ORG + "/personal-codex-agent/{agent_id}/overview")
async def codex_agent_overview(org_id: str, agent_id: str, request: Request):
    return await _codex_overview(org_id, agent_id, request)


@router.post(_ORG + "/personal-codex-agent/{agent_id}/overview")
async def question_codex_agent_overview(org_id: str, agent_id: str, request: Request, body: _CodexOverviewQuestion):
    return await _codex_overview(org_id, agent_id, request, body.q, str(body.clientId) if body.clientId else None)


@router.get(_ORG + "/personal-codex-agent/{agent_id}/session")
async def personal_codex_session(org_id: str, agent_id: str, request: Request, sessionId: str = "default"):
    root = _pkg()._root(org_id)
    if not _local_personal_codex_owner(root, request):
        return _error(403, "local_owner_required", "请在运行 Codex 的 Mac 上打开本机工作区")

    def run():
        _, sessions = _personal_codex_sessions(root, agent_id)
        session = sessions.session(sessionId)
        # Check the lease before reading the ID so an in-flight turn does not show as ready.
        running = session.running()
        return _no_store({"threadId": None if session.managed() else session.thread_id(), "running": running})

    return await _lifecycle(request, run)


async def _personal_codex_model(org_id: str, agent_id: str, request: Request,
                               choice: _PersonalCodexModel | None = None):
    from src.workflow.staff import agent_lifecycle

    root = _pkg()._root(org_id)
    if not _local_personal_codex_owner(root, request):
        return _error(403, "local_owner_required", "请在运行 Codex 的 Mac 上打开本机工作区")
    who = member_auth.principal(request, root)

    def run():
        member, sessions = _personal_codex_sessions(root, agent_id)
        catalog = _personal_codex_catalog()
        if choice is not None:
            _check_codex_choice(choice, catalog)
            with sessions.reserve_model_update():
                agent_lifecycle.update(root, who, member["id"],
                                       {"model": choice.model, "reasoning_effort": choice.effort},
                                       personal_codex_model=True)
            return _no_store({"model": choice.model, "effort": choice.effort, **catalog})
        return _no_store({"model": member["model"], "effort": member.get("reasoning_effort", ""), **catalog})

    return await _lifecycle(request, run)


@router.get(_ORG + "/personal-codex-agent/{agent_id}/model")
async def get_personal_codex_model(org_id: str, agent_id: str, request: Request):
    return await _personal_codex_model(org_id, agent_id, request)


@router.put(_ORG + "/personal-codex-agent/{agent_id}/model")
async def set_personal_codex_model(org_id: str, agent_id: str, request: Request, body: _PersonalCodexModel):
    return await _personal_codex_model(org_id, agent_id, request, body)


@router.get(_ORG + "/personal-codex-agent/{agent_id}/usage")
async def get_personal_codex_usage(org_id: str, agent_id: str, request: Request):
    from src.agents.personal_codex_usage import personal_codex_usage

    root = _pkg()._root(org_id)
    if not _local_personal_codex_owner(root, request):
        return _error(403, "local_owner_required", "请在运行 Codex 的 Mac 上打开本机工作区")

    def run():
        _personal_codex_member(root, agent_id)
        return _no_store(personal_codex_usage())

    return await _lifecycle(request, run)


@router.post(_ORG + "/personal-codex-agent/{agent_id}/attachments", status_code=201)
async def upload_personal_codex_attachment(org_id: str, agent_id: str, request: Request, response: Response,
                                          sessionId: str = "default"):
    from src.agents.personal_codex_document import MAX_CODEX_DOCUMENT_BYTES, validate_codex_document

    root = _pkg()._root(org_id)
    if not _local_personal_codex_owner(root, request):
        return _error(403, "local_owner_required", "请在运行 Codex 的 Mac 上打开本机工作区")

    def save(title, content):
        _, sessions = _personal_codex_sessions(root, agent_id)
        session = sessions.session(sessionId, writable=True)
        validate_codex_document(content.name, content.data)
        return views.upload_artifact(root, title, content, codex_dm_scope=session.key)

    try:
        title, content = await app_artifact_upload.read_form(request)
        if not isinstance(content, app_artifact_upload.FileUpload):
            return _error(415, "artifact.upload_format", "个人 Codex 的私聊支持 PDF、DOCX、TXT 和 Markdown")
        if len(content.data) > MAX_CODEX_DOCUMENT_BYTES:
            return _error(413, "artifact.upload_too_large", "单个 Codex 私聊附件最大 8 MiB")
        saved = await _lifecycle(request, lambda: save(title, content))
    except app_artifact_upload.UploadError as error:
        return _error(error.status, error.code, str(error))
    response.headers["Cache-Control"] = "no-store"
    return saved


_OPENCODE = _ORG + "/personal-opencode"


_OPENCODE_SESSION = _OPENCODE + "/sessions/{session_id}"


class _OpenCodeTitle(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: str = Field(min_length=1, max_length=80)


class _OpenCodeMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    body: str = Field(min_length=1, max_length=20000)
    clientId: str = Field(min_length=1, max_length=120)


async def _opencode_call(org_id: str, request: Request, action):
    from src.workflow.staff.personal_opencode_sessions import OpenCodeSessions

    root = _pkg()._root(org_id)
    if not _local_personal_codex_owner(root, request):
        return _error(403, "local_owner_required", "请在运行 OpenCode 的 Mac 上打开本机工作区")
    try:
        return await _lifecycle(request, lambda: _no_store(action(OpenCodeSessions(root))))
    except sqlite3.Error:
        return _error(409, "unavailable", "OpenCode 会话存储暂时无法读取")


@router.get(_OPENCODE)
async def personal_opencode_availability(org_id: str, request: Request):
    from src.agents.personal_opencode import personal_opencode_status

    root = _pkg()._root(org_id)
    if not _local_personal_codex_owner(root, request):
        return _error(403, "local_owner_required", "请在运行 OpenCode 的 Mac 上打开本机工作区")
    return _no_store({"status": await asyncio.to_thread(personal_opencode_status)})


@router.get(_OPENCODE + "/sessions")
async def list_opencode_sessions(org_id: str, request: Request):
    return await _opencode_call(org_id, request, lambda sessions: {"sessions": sessions.list()})


@router.post(_OPENCODE + "/sessions")
async def create_opencode_session(org_id: str, body: _OpenCodeTitle, request: Request):
    return await _opencode_call(org_id, request, lambda sessions: sessions.create(body.title))


@router.get(_OPENCODE_SESSION)
async def get_opencode_session(org_id: str, session_id: str, request: Request):
    return await _opencode_call(org_id, request, lambda sessions: sessions.session(session_id, desktop_check=True))


@router.patch(_OPENCODE_SESSION)
async def rename_opencode_session(org_id: str, session_id: str, body: _OpenCodeTitle, request: Request):
    return await _opencode_call(org_id, request, lambda sessions: sessions.rename(session_id, body.title))


@router.get(_OPENCODE_SESSION + "/messages")
async def get_opencode_messages(org_id: str, session_id: str, request: Request):
    return await _opencode_call(org_id, request, lambda sessions: sessions.history(session_id))


@router.post(_OPENCODE_SESSION + "/messages")
async def send_opencode_message(org_id: str, session_id: str, body: _OpenCodeMessage, request: Request):
    from src.workflow.staff.personal_opencode_sessions import OpenCodeBusy, OpenCodeSessions

    root = _pkg()._root(org_id)
    if not _local_personal_codex_owner(root, request):
        return _error(403, "local_owner_required", "请在运行 OpenCode 的 Mac 上打开本机工作区")
    try:
        sessions = OpenCodeSessions(root)
        return _no_store(await sessions.send(session_id, body.clientId, body.body))
    except OpenCodeBusy as error:
        return _error(409, "staff_unavailable", str(error))
    except ValueError as error:
        return _error(422, "invalid", str(error))
    except (OSError, sqlite3.Error):
        return _error(409, "unavailable", "OpenCode 会话存储暂时无法写入")


@router.post(_ORG + "/agents")
async def agent_create(org_id: str, request: Request):
    from src.workflow.staff import agent_lifecycle
    root, body = _pkg()._root(org_id), await _body(request)
    who = member_auth.principal(request, root)

    def run():
        staff_id = agent_lifecycle.create(
            root, who, name=body.get("name"), handle=body.get("handle"), title=body.get("role", ""),
            instructions=body.get("instructions", ""), model=body.get("model", ""), look=body.get("appearance"),
            setup=body.get("setup"), audience=body.get("audience"))
        return _agent_view(root, staff_id)
    return await _lifecycle(request, run)


@router.patch(_ORG + "/agents/{agent_id}")
async def agent_update(org_id: str, agent_id: str, request: Request):
    from src.workflow.staff import agent_lifecycle
    from src.workflow.desktop_setup import enabled
    root, body = _pkg()._root(org_id), await _body(request)
    model_supported = enabled()
    if agent_id == views.main_agent_id(root) and ("appearance" in body or (model_supported and "model" in body)):
        from src.llm.providers import chat_target
        from src.memory.assistant_profile import save_agent_settings
        from src.web import app_credentials
        from src.workflow.staff.agent_profiles import check_look

        def update_main():
            if not member_auth.principal(request, root).is_owner:
                raise agent_lifecycle.NotAllowed("管理 agent 需要所有者")
            allowed = {"appearance", "model"} if model_supported else {"appearance"}
            if set(body) - allowed:
                raise ValueError("这里只能修改主助理的外观或已开放的模型设置")
            look = check_look(body["appearance"]) if "appearance" in body else None
            model = None
            if "model" in body:
                raw = body["model"]
                if raw is not None and not isinstance(raw, str):
                    raise ValueError("模型必须是文字")
                model = (raw or "").strip()
                if model.lower() in {"auto", "default"}:
                    model = ""
                if model and (
                    not any(row["id"] == model and row.get("available") for row in app_credentials.models(root)["models"])
                    or chat_target(model) is None
                ):
                    raise ValueError("请选择已配置且可用的模型")
            save_agent_settings(root, model=model, look=look)
            return _agent_view(root, views.MAIN_AGENT_HANDLE)

        return await _lifecycle(request, update_main)
    staff_id = _staff_of(root, agent_id)
    if staff_id is None:
        return _error(404, "not_found", "没有这个角色")
    who = member_auth.principal(request, root)
    change = {key: body[key] for key in ("name", "role", "instructions", "model", "appearance", "audience")
              if key in body}

    def run():
        unsupported = sorted(body.keys() & {"handle", "credentialId", "monthlyBudgetUsd", "ownerUserId"})
        if who.is_owner and unsupported:
            raise ValueError(f"当前版本不支持更新这些 Agent 设置：{', '.join(unsupported)}")
        agent_lifecycle.update(root, who, staff_id, change)
        return _agent_view(root, staff_id)
    return await _lifecycle(request, run)


@router.delete(_ORG + "/agents/{agent_id}")
async def agent_archive(org_id: str, agent_id: str, request: Request, purge: str = ""):
    from src.workflow.staff import agent_lifecycle
    root = _pkg()._root(org_id)
    staff_id = _staff_of(root, agent_id)
    if staff_id is None:
        return _error(404, "not_found", "没有这个角色")
    who = member_auth.principal(request, root)
    action = agent_lifecycle.purge if purge == "true" else agent_lifecycle.archive
    result = await _lifecycle(request, lambda: action(root, who, staff_id))
    return result if isinstance(result, JSONResponse) else Response(status_code=204)


@router.post(_ORG + "/agents/{agent_id}/unarchive")
async def agent_unarchive(org_id: str, agent_id: str, request: Request):
    from src.workflow.staff import agent_lifecycle
    root = _pkg()._root(org_id)
    staff_id = _staff_of(root, agent_id)
    if staff_id is None:
        return _error(404, "not_found", "没有这个角色")
    who = member_auth.principal(request, root)
    result = await _lifecycle(request, lambda: agent_lifecycle.unarchive(root, who, staff_id))
    return result if isinstance(result, JSONResponse) else Response(status_code=204)


@router.post(_ORG + "/agents/{agent_id}/setup/{step}")
async def agent_setup_step(org_id: str, agent_id: str, step: str, request: Request):
    from src.workflow.staff import agent_lifecycle
    root = _pkg()._root(org_id)
    staff_id = _staff_of(root, agent_id)
    if staff_id is None:
        return _error(404, "not_found", "没有这个角色")
    who = member_auth.principal(request, root)

    def run():
        agent_lifecycle.confirm_step(root, who, staff_id, step)
        return _agent_view(root, staff_id)
    return await _lifecycle(request, run)


@router.get(_ORG + "/former-agents", member=member_auth.empty({'agents': []}))
async def former_agents(org_id: str, request: Request):
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    return {"agents": await asyncio.to_thread(views.former_agents, root)}


@router.get("/api/app/connectors/catalog", member=member_auth.empty({'builtinScopes': [], 'connectors': []}))
async def connector_catalog():
    """可接入的外部服务目录。连接在别处管理（MCP 配置与助理插件），这里还没有可列的目录。"""
    return {"connectors": [], "builtinScopes": []}


def _agent(org_id: str, agent_id: str):
    return next((a for a in views.agents(_pkg()._root(org_id)) if a["id"] == agent_id), None)


@router.get(_ORG + "/agents/{agent_id}/brain")
async def agent_brain(org_id: str, agent_id: str, request: Request):
    agent = _agent(org_id, agent_id)
    if agent is None:
        return _error(404, "not_found", "没有这个角色")
    root = _pkg()._root(org_id)
    can_manage = app_staff.owner_proof(request) and member_auth.principal(request, root).is_owner
    return await asyncio.to_thread(views.agent_brain, root, agent, can_manage=can_manage)


@router.get(_ORG + "/agents/{agent_id}/access")
async def agent_access(org_id: str, agent_id: str):
    if _agent(org_id, agent_id) is None:
        return _error(404, "not_found", "没有这个角色")
    return views.agent_access(_pkg()._root(org_id), agent_id)


@router.get(_ORG + "/agents/{agent_id}/computer")
async def agent_computer(org_id: str, agent_id: str):
    if _agent(org_id, agent_id) is None:
        return _error(404, "not_found", "没有这个角色")
    return {"target": {"kind": "none"}}


@router.get(_ORG + "/agents/{agent_id}/repositories")
async def agent_repositories(org_id: str, agent_id: str):
    if _agent(org_id, agent_id) is None:
        return _error(404, "not_found", "没有这个角色")
    return {"repositories": []}


@router.get(_ORG + "/agents/{agent_id}/holds")
async def agent_holds(org_id: str, agent_id: str):
    if _agent(org_id, agent_id) is None:
        return _error(404, "not_found", "没有这个角色")
    return {"holds": [], "canStop": False}


async def _screen_status(org_id: str, agent_id: str, request: Request, surface: str, status: dict, *, project=None):
    root = _pkg()._root(org_id)
    actor = _who(request, root)
    if actor is None:
        response = _error(403, "forbidden", _NOT_MEMBER)
    else:
        response = await _members_call(lambda: app_members.require_agent_screen_level(root, actor, agent_id, surface))
        if response is None:
            extra = await project(root, agent_id, request) if project is not None and actor.is_owner else {}
            response = JSONResponse({**status, **extra})
    response.headers["Cache-Control"] = "no-store"
    return response


def _paired_desktop_run(root: str, agent_id: str):
    if agent_id != views.main_agent_id(root):
        return None
    bridge = _pkg().existing_bridge(root)
    return bridge.paired_browser_run() if bridge is not None else None


def _run_display(browser):
    from src.gateway.computer_browser_preview import browser_previews

    connection = browser.connection
    display = browser_previews.find(connection.root, connection.binding["connector_id"], "desktop")
    return display if display is not None and display.connection is connection else None


async def _paired_desktop_status(root: str, agent_id: str, request: Request):
    from src.gateway.connected_computers import ComputerDenied, ComputerUnavailable
    from src.web.routers.computers import live_private_preview_allowed, private_screen_viewer

    if request.query_params:
        return {}
    binding = _paired_desktop_run(root, agent_id)
    if binding is None:
        return {}
    run_id, browser = binding
    try:
        viewer = await asyncio.to_thread(private_screen_viewer, request, root)
        if viewer is None or not viewer[0].is_owner:
            return {}
        connection = browser.connection
        machine_id = connection.binding["connector_id"]
        row = next((item for item in await asyncio.to_thread(connection.store.list)
                    if item["connector_id"] == machine_id and item["active"]), None)
        if row is None or not await live_private_preview_allowed(request, root, viewer, browser):
            return {}
        display = _run_display(browser)
        sharing = display is not None and await live_private_preview_allowed(request, root, viewer, display)
        if _paired_desktop_run(root, agent_id) != binding:
            return {}
        return {"pairedRun": {"runId": run_id, "machineId": machine_id, "machineName": row["name"],
                              "displayShared": sharing}}
    except (ComputerDenied, ComputerUnavailable, OSError, ValueError):
        return {}


@router.get(_ORG + "/agents/{agent_id}/desktop", member=member_auth.ALLOW)
async def agent_desktop(org_id: str, agent_id: str, request: Request):
    return await _screen_status(org_id, agent_id, request, "desktop", {
        "available": False, "reason": "no_desktop", "detail": None, "running": False, "startedAt": None,
        "controllerUserId": None, "handoff": None, "viewers": 0, "canControl": False, "held": False,
        "browserOnDesktop": False,
    }, project=_paired_desktop_status)


@router.websocket(_ORG + "/agents/{agent_id}/desktop/paired-preview/{run_id}")
async def watch_paired_role_desktop(socket: WebSocket, org_id: str, agent_id: str, run_id: str):
    from src.gateway.audit import append_audit
    from src.gateway.computer_browser_preview import serve_viewer
    from src.gateway.connected_computers import ComputerDenied, ComputerUnavailable
    from src.web.routers.computers import (
        has_owner_browser_session, live_private_preview_allowed, private_screen_viewer,
    )

    root = os.getcwd()
    viewing = False
    try:
        if org_id != views.home_id(root) or socket.query_params or not has_owner_browser_session(socket):
            return
        current = _paired_desktop_run(root, agent_id)
        if current is None or current[0] != run_id:
            return
        _, browser = current
        display = _run_display(browser)
        viewer = private_screen_viewer(socket, root)
        if display is None or viewer is None or not viewer[0].is_owner:
            return

        async def allowed():
            return (has_owner_browser_session(socket) and _paired_desktop_run(root, agent_id) == current
                    and _run_display(browser) is display
                    and await live_private_preview_allowed(socket, root, viewer, display)
                    and _paired_desktop_run(root, agent_id) == current)

        if not await allowed() or not display.begin_viewing():
            return
        viewing = True
        if await asyncio.to_thread(append_audit, root, {
            "category": "decision", "decision": "allowed", "decision_source": "user", "operation_kind": "read",
            "operation": "观看当前回合配对电脑的显示器", "actor_id": viewer[0].id, "run_id": run_id,
            "connector_id": display.connection.binding["connector_id"], "surface_id": display.surface_id,
        }):
            await serve_viewer(socket, display.capture, allowed)
    except (WebSocketDisconnect, ComputerDenied, ComputerUnavailable, RuntimeError, ValueError, OSError, asyncio.TimeoutError):
        pass
    finally:
        if viewing:
            display.end_viewing()
        with suppress(WebSocketDisconnect, RuntimeError, OSError):
            await socket.close(code=1008)


@router.get(_ORG + "/agents/{agent_id}/browser", member=member_auth.ALLOW)
async def agent_browser(org_id: str, agent_id: str, request: Request):
    from src.agents.tools.server_browser import server_browser_enabled
    on = agent_id != views.main_agent_id(_pkg()._root(org_id)) and await asyncio.to_thread(server_browser_enabled)
    # 开着时：在服务器本机用浏览器，只在所有者和有权限的人发起的事里、点击输入每步确认；任何公开网站（受限站点除外）
    return await _screen_status(org_id, agent_id, request, "browser", {
        "allowedDomains": None, "available": on, "reason": None if on else "no_machine",
        "detail": "在服务器上用无头浏览器：只在所有者和有「让 agent 在服务器上看网页」权限的人发起的事里，点击和输入每步都要确认" if on else None,
        "machine": None,
    })


@router.get(_ORG + "/agents/{agent_id}/browser/handoff", member=member_auth.ALLOW)
async def agent_browser_handoff(org_id: str, agent_id: str, request: Request):
    return await _screen_status(org_id, agent_id, request, "browser", {"handoff": None})


@router.get(_ORG + "/agents/{agent_id}/scopes")
async def agent_scopes(org_id: str, agent_id: str):
    if not _known_agent(org_id, agent_id):
        return _error(404, "not_found", "没有这个角色")
    return {"scopes": []}


# ── 分工表（ADR-038 第 1 步）：全家能读，只有所有者能改 ─────────────────────────────────────────────

class _TeamCardBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    card: Dict[str, Any]


# 管理所有 agent 的成员（ADR-039 第 2 步 5b）改得了他看得到的团队 agent 和频道的卡；人的角色卡由所有者写（ADR-038），
# 所有者的主助理不在成员的名册里。
_MANAGER_CARD_KINDS = ("agent", "channel")


def _seen_subjects(root: str, who) -> tuple:
    from src.web import app_channels
    return ({row["id"] for row in app_members.directory_agents(root, who)},
            {row["id"] for row in app_channels.channels(root).list(who)})


def _team_cards_view(root: str, who) -> Dict[str, Any]:
    from src.web.app_team_cards import effective_cards
    view = effective_cards(root)
    if who.is_owner:
        return {**view, "editable": True, "editableKinds": ["person", *_MANAGER_CARD_KINDS]}
    seen_agents, seen_channels = _seen_subjects(root, who)
    cards = {key: card for key, card in view["cards"].items()
             if key.startswith("person:")
             or (key.startswith("agent:") and key[6:] in seen_agents)
             or (key.startswith("channel:") and key[8:] in seen_channels)}
    kinds = list(_MANAGER_CARD_KINDS) if app_members.may(root, who, "roles.manage_all") else []
    return {**view, "cards": cards, "editable": bool(kinds), "editableKinds": kinds}


@router.get(_ORG + "/team-cards", member=member_auth.ALLOW)
async def get_team_cards(org_id: str, request: Request, response: Response):
    """分工表：每个人、每个 agent 的角色卡和每个频道的频道卡（成员只看到自己看得到的 agent 与频道）。"""
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    response.headers["Cache-Control"] = "no-store"
    return await _members_call(lambda: _team_cards_view(root, who))


def _team_card_refusal(request: Request, root: str, kind: str, subject_id: str):
    who = _who(request, root)
    if who is None or not views.owner_connection():
        return _error(403, "forbidden", "只有已认证的所有者或管理 agent 的成员能改分工表")
    if not who.is_member:
        if not app_staff.owner_proof(request):
            return _error(403, "forbidden", "只有已认证的所有者或管理 agent 的成员能改分工表")
    elif not _member_may(request, root, who, "roles.manage_all"):
        return _error(403, "forbidden", "改分工表要有「管理所有 agent」权限")
    elif kind not in _MANAGER_CARD_KINDS:
        return _error(403, "team_card.owner_only", "人的角色卡由所有者写")
    elif subject_id not in _seen_subjects(root, who)[_MANAGER_CARD_KINDS.index(kind)]:
        return _error(403, "team_card.owner_only", "这张卡只有所有者能改")
    if not member_auth.same_origin(request):
        return _error(403, "forbidden", "跨源请求不能改分工表")
    return None


@router.put(_ORG + "/team-cards/{kind}/{subject_id}", member=member_auth.ALLOW,
            route_class_override=_admin("roles.manage_all", "agent.role_card_updated"))
async def put_team_card(org_id: str, kind: str, subject_id: str, body: _TeamCardBody, request: Request,
                        response: Response):
    from src.web.app_team_cards import effective_cards, subject_known
    from src.workflow.members.team_cards import TeamCards, check_card, check_subject
    root = _pkg()._root(org_id)
    response.headers["Cache-Control"] = "no-store"
    refusal = await asyncio.to_thread(_team_card_refusal, request, root, kind, subject_id)
    if refusal is not None:
        return refusal
    subject = f"{kind}:{subject_id}"
    try:
        check_subject(subject)
        if not await asyncio.to_thread(subject_known, root, subject):
            return _error(404, "not_found", "家里没有这个人、agent 或频道")
        checked = check_card(subject, body.card)
        lead = checked.get("lead")
        if lead and not await asyncio.to_thread(subject_known, root, lead):
            return _error(422, "invalid_card", "牵头人不在这个家里")
        target = checked.get("handoffTo")
        if target and not await asyncio.to_thread(subject_known, root, f"channel:{target}"):
            return _error(422, "invalid_card", "交接到的频道不在这个家里")
        await asyncio.to_thread(TeamCards(root).set, subject, body.card)
    except ValueError as error:
        return _error(422, "invalid_card", str(error))
    view = await asyncio.to_thread(effective_cards, root)
    return {"ok": True, "subject": subject, "card": view["cards"].get(subject)}


@router.delete(_ORG + "/team-cards/{kind}/{subject_id}", member=member_auth.ALLOW,
               route_class_override=_admin("roles.manage_all", "agent.role_card_removed"))
async def delete_team_card(org_id: str, kind: str, subject_id: str, request: Request, response: Response):
    """删掉写过的卡：agent 回到按新建角色给的默认卡，所有者回到默认卡，其他人和频道回到「未定」。"""
    from src.web.app_team_cards import effective_cards
    from src.workflow.members.team_cards import TeamCards, check_subject
    root = _pkg()._root(org_id)
    response.headers["Cache-Control"] = "no-store"
    refusal = await asyncio.to_thread(_team_card_refusal, request, root, kind, subject_id)
    if refusal is not None:
        return refusal
    subject = f"{kind}:{subject_id}"
    try:
        check_subject(subject)
    except ValueError as error:
        return _error(422, "invalid_card", str(error))
    await asyncio.to_thread(TeamCards(root).remove, subject)
    view = await asyncio.to_thread(effective_cards, root)
    return {"ok": True, "subject": subject, "card": view["cards"].get(subject)}
