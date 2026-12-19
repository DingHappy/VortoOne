"""内核审批、代批设置、待确认项（手机钥匙/记忆候选）与消息动作卡片路由。"""
from __future__ import annotations

import asyncio
import re
import logging
import os
from contextlib import suppress
from typing import Any, Dict, List, Literal
from fastapi import Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from src.agents.tools.artifact_trash import ArtifactTrash, TrashConflict
from src.utils.home_maintenance import HomeMaintenanceError, home_maintenance
from src.web import app_artifact_upload
from src.web import app_artifacts
from src.web import app_channel_agents
from src.web import app_views as views
from src.web import app_waiting
from src.web import app_member_assistant
from src.web import app_board, app_covers, app_members, app_prefs, app_staff, member_auth
from src.workflow.members.direct_messages import is_person_dm
from src.workflow.members.registry import MemberRegistry, Refused, is_member_id
from ._common import (
    _admin,
    _APPROVAL_BROWSER_PREVIEW,
    _NEEDS_OWNER,
    _NOT_MEMBER,
    _ORG,
    _as_member,
    _body,
    _codex_channel,
    _error,
    _known_agent,
    _listing,
    _local_personal_codex_owner,
    _main_channel,
    _member_channel,
    _no_store,
    _owner_write,
    _via_bridge,
    _person_dm_call,
    _person_dm_empty,
    _pkg,
    _staff_actions,
    _staff_proposal_approvals,
    _staff_read,
    _team_call,
    _team_response,
    _who,
)

router = member_auth.MemberAPIRouter()


# ── 审批：内核发出的确认 ──────────────────────────────────────────────────────

@router.get(_ORG + "/approvals", member=member_auth.ALLOW)
async def approvals(org_id: str, request: Request, response: Response, status: str = ""):
    root = _pkg()._root(org_id)
    response.headers["Cache-Control"] = "no-store"
    if status not in {"", "pending"}:
        return {"approvals": []}
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    live = app_waiting.live_approvals(root, who)
    if not who.is_owner:
        return {"approvals": live}
    return {"approvals": views.approval_controls_for_request(live, request)
            + await asyncio.to_thread(_staff_proposal_approvals, root)}


def _staff_action(root: str, approval_id: str):
    """（任务, 审批卡, 是否还是界面上看到的那一版）；找不到返回 None。"""
    action_id, _, shown = approval_id.partition("~")
    for task, card in _staff_actions(root):
        if card["payload"]["id"] == action_id:
            return task, card, card["digest"][:16] == shown
    return None


async def _decide_staff_action(root: str, approval_id: str, approve: bool, request: Request, reason: str = ""):
    """主人在新界面批准或拒绝 agent 的一步：按界面上看到的那一版核对，变了就不批。
    决定要在事件循环线程里做：它会叫醒正在等这一步的 agent。"""
    from src.scheduling.staff_runner import get_staff_service
    from src.workflow.staff.owner_confirmation import owner_route
    if not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "批准 agent 的操作需要已认证的所有者")
    found = _staff_action(root, approval_id)
    if found is None:
        return _error(409, "approval_decided", "这一步已经不在等待")
    task, card, current = found
    if not current:
        return _error(409, "approval_changed", "这一步的内容已经变了，请刷新后重新核对")
    p = card["payload"]
    try:
        with owner_route(root):
            get_staff_service(root).actions.decide(
                task.id, p["id"], approve=approve, expected_digest=card["digest"],
                # 拒绝要给 agent 一个理由；界面上没写就如实告诉它是主人拒的
                reason=str(reason or "").strip()[:500] or ("" if approve else "主人在审批里拒绝了这一步"),
                nonce=p["nonce"], round=p["round"], instance=p["instance"], runtime=p["runtime"])
    except (ValueError, OSError) as error:
        return _error(409, "approval_decided", str(error))
    return views.staff_action_approval(root, task, card, status="approved" if approve else "denied")


_needs_owner_file_proof = app_waiting.needs_owner_file_proof


def _staff_proposal(root: str, approval_id: str):
    """（提议, 是否还是界面上看到的那一版）；不是专员提议的 id 返回 None。"""
    if not approval_id.startswith(views.STAFF_PROPOSAL_PREFIX) or "~" not in approval_id:
        return None
    proposal_id, _, shown = approval_id.partition("~")
    item = next((row for row in views.pending_staff_proposals(root) if row["id"] == proposal_id), None)
    return (item, item is not None and item["digest"][:16] == shown)


async def _decide_staff_proposal(root: str, approval_id: str, approve: bool, request: Request):
    """主人在新界面批准或拒绝一条专员提议：按界面上看到的那一版（id 里的摘要前缀）核对，变了就不批。"""
    from src.workflow.staff.approvals import StaffApprovals
    from src.workflow.staff.owner_confirmation import owner_route
    if not member_auth.principal(request, root).is_owner or not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "批准提议需要已认证的所有者")

    def run():
        found = _staff_proposal(root, approval_id)
        if found is None or found[0] is None:
            return None
        item, current = found
        if not current:
            raise ValueError("这条提议的内容已经变了，请刷新后重新核对")
        view = views.staff_proposal_approval(root, item)
        with owner_route(root):
            StaffApprovals(root).decide(item["id"], approve, item["digest"], nonce=item["nonce"],
                                        round=item["round"], instance=item["instance"])
        return {**view, "status": "approved" if approve else "refused", "canDecide": False,
                "decidedByUserId": views.owner_id(root), "decidedAt": views.now_iso()}
    try:
        decided = await asyncio.to_thread(run)
    except (ValueError, LookupError, OSError) as error:
        return _error(409, "approval_decided", str(error) or "这条提议已经不在等待")
    return decided if decided is not None else _error(409, "approval_decided", "这条提议已经不在等待")


@router.get(_ORG + "/approvals/{approval_id}", member=member_auth.ALLOW)
async def approval(org_id: str, approval_id: str, request: Request, response: Response):
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if not who.is_owner:
        mine = next((item for item in app_member_assistant.approvals(root, who.id)
                     if item["id"] == approval_id), None) if is_member_id(who.id) else None
        if mine is not None:                  # 他自己的私人助理在等他决定的（ADR-032）
            response.headers["Cache-Control"] = "no-store"
            return mine
        value = app_covers.covering(root, who)
        bridge = _pkg().existing_bridge(root)
        pending = bridge.pending(approval_id) if bridge and value else None
        if pending is None or not app_covers.coverable(
                pending, value, needs_owner_proof=_needs_owner_file_proof(approval_id)):
            return _error(404, "not_found", "这个确认已经不在等待")
        response.headers["Cache-Control"] = "no-store"
        return app_covers.mark(views.approval(root, pending), root, who.id)
    if approval_id.startswith(views.STAFF_PROPOSAL_PREFIX):
        found = await asyncio.to_thread(_staff_proposal, root, approval_id)
        if not found or not found[1]:
            return _error(404, "not_found", "这条提议已经不在等待，或内容已经变了")
        response.headers["Cache-Control"] = "no-store"
        return views.staff_proposal_approval(root, found[0])
    if approval_id.startswith(views.STAFF_ACTION_PREFIX):
        action = _staff_action(root, approval_id)
        if action is None or not action[2]:
            return _error(404, "not_found", "这一步已经不在等待，或内容已经变了")
        response.headers["Cache-Control"] = "no-store"
        return views.staff_action_approval(root, action[0], action[1])
    bridge = _pkg().existing_bridge(root)
    pending = bridge.pending(approval_id) if bridge else None
    if pending is None:
        return _error(404, "not_found", "这个确认已经不在等待")
    response.headers["Cache-Control"] = "no-store"
    row = views.approval(root, pending)
    return views.approval_controls_for_request([row], request)[0]


@router.post(_APPROVAL_BROWSER_PREVIEW)
async def approval_browser_preview(org_id: str, approval_id: str, request: Request):
    from src.gateway.audit import append_audit
    from src.web.routers.computers import has_owner_browser_session

    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if request.query_params or not has_owner_browser_session(request):
        return Response(status_code=403, headers=headers)
    root = _pkg()._root(org_id)
    bridge = _pkg().existing_bridge(root)
    if bridge is None or (preview := bridge.website_frame(approval_id)) is None:
        return Response(status_code=404, headers=headers)
    def allowed():
        return (has_owner_browser_session(request) and _pkg().existing_bridge(root) is bridge
                and bridge.website_frame(approval_id) is preview)

    image = await preview.pull(allowed)
    if not allowed():
        return Response(status_code=410, headers=headers)
    if image is None:
        return Response(status_code=409, headers=headers)
    if not await asyncio.to_thread(append_audit, root, {
        "category": "decision", "decision": "allowed", "decision_source": "user", "operation_kind": "read",
        "operation": "查看当前回合的浏览器画面", "actor_id": views.owner_id(root), "approval_id": approval_id,
    }):
        return Response(status_code=503, headers=headers)
    if not allowed():
        return Response(status_code=410, headers=headers)
    return Response(image, media_type="image/png", headers=headers)


class _PairedBrowser(BaseModel):
    model_config = ConfigDict(extra="forbid")
    machineId: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")


@router.post(_ORG + "/approvals/{approval_id}/paired-browser")
async def paired_approval_browser(org_id: str, approval_id: str, body: _PairedBrowser, request: Request):
    from src.gateway.audit import append_audit
    from src.gateway.computer_connections import connections
    from src.gateway.connected_computers import ComputerUnavailable
    from src.gateway.paired_browser_task import INVITE_SECONDS
    from src.web.routers.computers import has_owner_browser_session

    if request.query_params or not has_owner_browser_session(request):
        return _error(403, "owner_proof_required", "需要从当前家的所有者会话操作")
    root = _pkg()._root(org_id)
    bridge = _pkg().existing_bridge(root)
    task = bridge.paired_browser_task(approval_id) if bridge else None
    if task is None or not task.current():
        return _error(404, "not_found", "这次网页核对已经结束")
    headers = {"Cache-Control": "no-store"}
    try:
        if body.machineId is None:
            preview = task.preview()
            if preview is not None and await preview.live():
                controls = {"canControl": True, "controlling": preview.controlling} if preview.allow_control else {}
                return JSONResponse({"sharing": True, "machineId": preview.connection.binding["connector_id"], **controls},
                                    headers=headers)
            return JSONResponse({"sharing": False}, headers=headers)
        connection = connections.online_connection(root, body.machineId)
        if (connection is None or not await connection.valid()
                or not await asyncio.to_thread(connection.store.check_pairer, connection.binding, None)):
            return _error(409, "computer_unavailable", "请选一台由你配对并在线的电脑")
    except (ComputerUnavailable, OSError):
        return _error(503, "computer_unavailable", "暂时无法核对电脑状态")
    if not await asyncio.to_thread(append_audit, root, {
        "category": "decision", "decision": "allowed", "decision_source": "user", "operation_kind": "read",
        "operation": "邀请本机打开任务浏览器", "actor_id": views.owner_id(root),
        "approval_id": approval_id, "connector_id": body.machineId,
    }):
        return _error(503, "audit_unavailable", "暂时无法登记任务浏览器")
    if not has_owner_browser_session(request) or (code := task.invite(connection)) is None:
        return _error(409, "browser_task_unavailable", "核对已结束、电脑连接已变化或窗口已打开")
    return JSONResponse({"code": code, "expiresIn": INVITE_SECONDS}, headers=headers)


@router.websocket(_APPROVAL_BROWSER_PREVIEW + "/watch")
async def watch_approval_browser(socket: WebSocket, org_id: str, approval_id: str):
    from src.gateway.audit import append_audit
    from src.gateway.computer_browser_preview import serve_viewer
    from src.gateway.computer_browser_wire import login_submission
    from src.web.routers.computers import has_owner_browser_session

    root = os.getcwd()
    try:
        if org_id != views.home_id(root) or socket.query_params or not has_owner_browser_session(socket):
            return
        bridge = _pkg().existing_bridge(root)
        task = bridge.paired_browser_task(approval_id) if bridge else None
        if task is not None:
            preview = task.preview()
            if preview is None:
                return

            async def allowed_on_device() -> bool:
                return (has_owner_browser_session(socket) and await preview.live()
                        and _pkg().existing_bridge(root) is bridge and bridge.paired_browser_task(approval_id) is task)

            if not await allowed_on_device() or not preview.begin_viewing():
                return
            audit_fields = {
                "category": "decision", "decision": "allowed", "decision_source": "user",
                "actor_id": views.owner_id(root), "approval_id": approval_id,
                "connector_id": preview.connection.binding["connector_id"], "surface_id": preview.surface_id,
            }

            async def control(message: dict) -> str | None:
                if message == {"type": "take_control"} and preview.allow_control and not preview.controlling:
                    tracked = await asyncio.to_thread(append_audit, root, {
                        **audit_fields, "operation": "接管配对电脑的任务浏览器", "operation_kind": "interact",
                    })
                    if tracked and await allowed_on_device() and preview.begin_control():
                        return "control_ready"
                if set(message) == {"type", "action"} and message["type"] == "input" and preview.controlling:
                    return "input_applied" if await preview.interact(message["action"]) else "paused"
                if message.get("type") == "submit_login" and preview.allow_login and preview.controlling:
                    login_submission(message)
                    tracked = await asyncio.to_thread(append_audit, root, {
                        **audit_fields, "operation": "提交配对电脑的站点登录", "operation_kind": "interact",
                    })
                    if tracked and await allowed_on_device() and await preview.submit_login(message):
                        return "login_submitted"
                    return "paused"
                return None

            try:
                if await asyncio.to_thread(append_audit, root, {
                    **audit_fields, "operation": "观看配对电脑的任务浏览器", "operation_kind": "read",
                }):
                    await serve_viewer(socket, preview.capture, allowed_on_device,
                                       on_command=control if preview.allow_control else None)
            finally:
                if preview.end_viewing():
                    await asyncio.to_thread(append_audit, root, {
                        **audit_fields, "operation": "结束配对电脑的浏览器接管", "operation_kind": "interact",
                    })
            return
        if bridge is None or (preview := bridge.website_frame(approval_id)) is None:
            return
        viewer = preview.begin_viewing()
        if viewer is None:
            return

        def authorized() -> bool:
            return (has_owner_browser_session(socket) and _pkg().existing_bridge(root) is bridge
                    and bridge.website_frame(approval_id) is preview)

        async def allowed() -> bool:
            return authorized()

        async def capture() -> bytes | None:
            return await preview.pull(authorized, viewer=viewer)

        try:
            if await asyncio.to_thread(append_audit, root, {
                "category": "decision", "decision": "allowed", "decision_source": "user", "operation_kind": "read",
                "operation": "观看当前回合的浏览器画面", "actor_id": views.owner_id(root), "approval_id": approval_id,
            }):
                await serve_viewer(socket, capture, allowed, cancel_on_disconnect=True)
        finally:
            preview.end_viewing(viewer)
    except (WebSocketDisconnect, RuntimeError, OSError, KeyError, ValueError, asyncio.TimeoutError):
        pass
    finally:
        with suppress(WebSocketDisconnect, RuntimeError, OSError):
            await socket.close(code=1008)


@router.get(_ORG + "/me/approval-cover", member=member_auth.ALLOW)
async def approval_cover(org_id: str, request: Request):
    """谁在替我批（所有者），或我在替谁批（成员）。"""
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    return await asyncio.to_thread(app_covers.covers_for, root, who)


@router.put(_ORG + "/me/approval-cover", member=member_auth.ALLOW)
async def set_approval_cover(org_id: str, request: Request):
    """所有者托付一个成员替自己批；body.userId 为 null 表示不再托付。成员没有要别人代批的确认。"""
    from src.workflow.members.registry import MemberRegistry
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if not who.is_owner:
        return _error(409, "cover.unsupported", "成员这边没有要别人代批的确认")
    if not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", _NEEDS_OWNER)
    body = await _body(request)

    def run():
        if body.get("userId") is None and set(body) <= {"userId", "mode", "risky", "endsAt"}:
            app_covers.save(root, None)
        else:
            members = MemberRegistry(root).snapshot()["members"]
            app_covers.save(root, app_covers.check(body, members))
        return app_covers.covers_for(root, who)
    try:
        return await asyncio.to_thread(run)
    except app_covers.CoverError as error:
        return _error(400, "invalid", str(error))


@router.delete(_ORG + "/approval-covers/{user_id}", status_code=204, member=member_auth.ALLOW)
async def end_approval_cover(org_id: str, user_id: str, request: Request):
    """收回代批：所有者收回给某人的托付；被托付的成员自己不再代批（user_id 是所有者）。"""
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if who.is_owner and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", _NEEDS_OWNER)

    def run():
        value = app_covers.setting(root)
        if value is None:
            return False
        mine = value["userId"] == user_id if who.is_owner else (value["userId"] == who.id
                                                                and user_id == views.owner_id(root))
        if mine:
            app_covers.save(root, None)
        return mine
    return Response(status_code=204) if await asyncio.to_thread(run) else _error(404, "not_found", "没有这个代批")


async def _decide_covering(root: str, who, approval_id: str, approve: bool):
    """成员替所有者批：只在代批生效时、只批能代批的、只批这一次；每次都记进审计。"""
    from src.gateway.audit import append_audit
    value = app_covers.covering(root, who)
    if value is None:
        return _error(403, "forbidden", "你现在没有替所有者代批")
    if approval_id.startswith((views.STAFF_PROPOSAL_PREFIX, views.STAFF_ACTION_PREFIX)):
        return _error(403, "forbidden", "专员提议和 agent 的操作要所有者本人决定")
    bridge = _pkg().existing_bridge(root)
    pending = bridge.pending(approval_id) if bridge else None
    if pending is None:
        return _error(409, "approval_decided", "这个确认已经不在等待")
    if not app_covers.coverable(pending, value, needs_owner_proof=_needs_owner_file_proof(approval_id)):
        return _error(403, "forbidden", "这一条要所有者本人决定")
    if not append_audit(root, {"category": "event", "event": "approval_covered", "session": "app",
                               "data": {"approval": approval_id, "member": who.id, "approved": approve,
                                        "operation_kind": str(pending.get("operation_kind") or "")}},
                        durable=True):
        return _error(409, "unavailable", "审计记录写不进去，没有代批")
    decided = await bridge.decide(approval_id, approve)
    if decided is None:
        return _error(409, "approval_decided", "这个确认已经不在等待")
    return app_covers.mark(decided, root, who.id)


async def _decide(org_id: str, approval_id: str, approve: bool, request: Request, reason: str = ""):
    from src.gateway.paired_browser_task import PairedBrowserNotReady
    from src.web.routers.computers import has_computer_owner_proof, has_owner_browser_session
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if not who.is_owner:
        if is_member_id(who.id) and app_member_assistant.owns_approval(who.id, approval_id):
            decided = app_member_assistant.decide(root, who, approval_id, approve)
            return decided if decided is not None else _error(409, "approval_decided", "这个确认已经不在等待")
        return await _decide_covering(root, who, approval_id, approve)
    if approval_id.startswith(views.STAFF_PROPOSAL_PREFIX):
        return await _decide_staff_proposal(root, approval_id, approve, request)
    if approval_id.startswith(views.STAFF_ACTION_PREFIX):
        return await _decide_staff_action(root, approval_id, approve, request, reason)
    bridge = _pkg().existing_bridge(root)
    from src.web.routers.realtime import requires_local_owner_confirmation

    local_auth = {}
    if requires_local_owner_confirmation(approval_id):
        if not views.local_approval_allowed(request):
            return _error(403, "local_owner_required", "请在发起任务的本机批准。")
        local_auth["local_owner"] = True
    try:
        decided = await bridge.decide(
            approval_id, approve, file_owner=has_computer_owner_proof(request),
            browser_owner=has_owner_browser_session(request), **local_auth,
        ) if bridge else None
    except PairedBrowserNotReady as error:
        return _error(409, "browser_task_not_ready", str(error) or "请在配对电脑的专用窗口回到原站点，再确认继续")
    if decided is None:
        return _error(409, "approval_decided", "这个确认已经不在等待")
    return decided


class _Approve(BaseModel):
    reason: str | None = None
    always: bool = False
    via: str | None = None


@router.post(_ORG + "/approvals/{approval_id}/approve", member=member_auth.ALLOW)
async def approve(org_id: str, approval_id: str, body: _Approve, request: Request):
    if body.always:
        # 「以后都允许」在这里没有对应的授权：不把一次批准悄悄扩大成常设放行。
        return _error(400, "always_unsupported", "这里只能批准这一次")
    return await _decide(org_id, approval_id, True, request)


@router.post(_ORG + "/approvals/{approval_id}/refuse", member=member_auth.ALLOW)
async def refuse(org_id: str, approval_id: str, body: _Approve, request: Request):
    return await _decide(org_id, approval_id, False, request, body.reason or "")


class _DecideMany(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[str] = Field(min_length=1, max_length=50)
    decision: str = Field(pattern=r"^(approve|refuse)$")
    reason: str | None = None
    via: str | None = None
    only: str | None = None


@router.post(_ORG + "/approvals/decide", member=member_auth.ALLOW)
async def decide_many(org_id: str, body: _DecideMany, request: Request):
    """卡片上的「全部批准 / 全部拒绝」：只处理界面列出的这几条，每条照常单独决定、只批这一次。
    「只批例行工作的」在这里没有对应的分类，就一条也不动，全部跳过。
    专员提议和 agent 的操作要一条条核对内容，不参加批量，也跳过。"""
    _pkg()._root(org_id)
    decided, skipped = [], []
    for approval_id in dict.fromkeys(body.ids):
        if body.only is not None or approval_id.startswith((views.STAFF_PROPOSAL_PREFIX, views.STAFF_ACTION_PREFIX)):
            skipped.append(approval_id)
            continue
        answer = await _decide(org_id, approval_id, body.decision == "approve", request)
        if isinstance(answer, JSONResponse):
            skipped.append(approval_id)
        else:
            decided.append(answer)
    return {"approvals": decided, "skipped": skipped}


@router.get(_ORG + "/channels/{channel_id}/pins", member=member_auth.ALLOW)
async def channel_pins(org_id: str, channel_id: str, request: Request):
    codex = await _codex_channel(org_id, channel_id, request)
    if codex is not None:
        return codex if isinstance(codex, Response) else _no_store({"pins": []})
    if is_person_dm(channel_id):
        return await _person_dm_call(request, org_id, lambda direct, actor:
                                     _person_dm_empty(direct, actor, channel_id, {"pins": []}))
    team = await _team_call(request, org_id, lambda service, actor: {"pins": service.pins(actor, channel_id)},
                            channel_id=channel_id)
    if team is not None:
        return team
    answer = await _as_member(request, org_id, channel_id, lambda *_found: {"pins": []})
    if answer is not None:
        return answer
    if _main_channel(org_id, channel_id) is None and _member_channel(org_id, channel_id) is None:
        return _error(404, "not_found", "没有这个对话")
    return {"pins": []}


@router.post(_ORG + "/channels/{channel_id}/pins/{message_id}", member=member_auth.ALLOW_TEAM_CHANNEL)
@router.delete(_ORG + "/channels/{channel_id}/pins/{message_id}", status_code=204, member=member_auth.ALLOW_TEAM_CHANNEL)
async def set_team_channel_pin(org_id: str, channel_id: str, message_id: str, request: Request):
    return _team_response(await _team_call(request, org_id, lambda service, actor:
        service.set_pin(actor, channel_id, message_id, request.method == "POST") or Response(status_code=204),
        channel_id=channel_id))


class _ChannelTaskAssignee(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["person", "agent"]
    id: str = Field(min_length=1, max_length=128)


class _ChannelTaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    clientId: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=20000)
    criteria: List[str] = Field(default_factory=list, max_length=30)
    assignee: _ChannelTaskAssignee


_CHANNEL_MESSAGE_TASK = _ORG + "/channels/{channel_id}/messages/{message_id}/task"


@router.get(_CHANNEL_MESSAGE_TASK, member=member_auth.ALLOW_TEAM_CHANNEL)
async def channel_task_candidates(org_id: str, channel_id: str, message_id: str, request: Request):
    from src.web import app_channel_tasks

    root = _pkg()._root(org_id)
    result = _team_response(await _team_call(request, org_id, lambda service, actor:
        app_channel_tasks.candidates(root, service, actor, channel_id, message_id), channel_id=channel_id))
    return result if isinstance(result, Response) else JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.post(_CHANNEL_MESSAGE_TASK, status_code=201, member=member_auth.ALLOW_TEAM_CHANNEL)
async def create_channel_task(org_id: str, channel_id: str, message_id: str, body: _ChannelTaskCreate, request: Request):
    from src.web import app_channel_tasks

    root = _pkg()._root(org_id)
    client_id = body.clientId.strip()
    if not client_id or "\0" in client_id:
        return _error(400, "invalid", "提交标识无效")
    reserved = _team_response(await _team_call(request, org_id, lambda service, actor: (
        service, actor, *app_channel_tasks.reserve(root, service, actor, channel_id, message_id,
                                                   client_id, body.model_dump(exclude={"clientId"})),
    ), channel_id=channel_id))
    if isinstance(reserved, Response):
        return reserved
    service, actor, issue, submission = reserved
    if submission["task_id"]:
        app_channel_tasks.launch(root, service, actor, issue, submission)
    view = await _team_call(request, org_id, lambda _, actor:
        app_board.get(root, actor, issue["number"]), channel_id=channel_id)
    if isinstance(view, Response):
        return view
    dispatch = view.get("channelDispatch")
    result = {"issue": view, **({"dispatch": {key: value for key, value in dispatch.items() if key != "result"}}
                               if dispatch is not None else {})}
    return JSONResponse(result, status_code=201, headers={"Cache-Control": "no-store"})


class _ConsensusDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    messageId: str = Field(min_length=1, max_length=128)
    threadId: str = Field(min_length=1, max_length=128)
    scope: Literal["topic", "channel", "workspace", "dismissed"]
    revision: int = Field(ge=0)
    text: str = Field(default="", max_length=600)


@router.get(_ORG + "/channels/{channel_id}/consensus", member=member_auth.ALLOW_TEAM_CHANNEL)
async def channel_consensus_for_message(org_id: str, channel_id: str, request: Request,
                                        messageId: str = Query(..., min_length=1, max_length=128)):
    from src.workflow.members import channel_consensus

    result = _team_response(await _team_call(request, org_id, lambda service, actor:
        channel_consensus.for_message(service, actor, channel_id, messageId,
                                      approves=app_members.may_approve(_pkg()._root(org_id), actor)),
        channel_id=channel_id))
    return result if isinstance(result, Response) else _no_store(result)


@router.post(_ORG + "/channels/{channel_id}/consensus", member=member_auth.ALLOW_TEAM_CHANNEL,
             route_class_override=_admin("roles.approve", "channel.consensus_updated"))
async def decide_channel_consensus(org_id: str, channel_id: str, request: Request, body: _ConsensusDecision):
    from src.workflow.members import channel_consensus
    from src.workflow.members.context_proposals import ProposalError

    def decide(service, actor):
        try:
            root = _pkg()._root(org_id)
            return channel_consensus.decide(root, service, actor, channel_id, body,
                                            approves=app_members.may_approve(root, actor))
        except channel_consensus.ConsensusChanged as error:
            return _error(409, "consensus.changed", str(error))
        except ProposalError as error:
            return _error(error.status, error.code, str(error))

    result = _team_response(await _team_call(request, org_id, decide, channel_id=channel_id))
    return result if isinstance(result, Response) else _no_store(result)


@router.get(_ORG + "/channels/{channel_id}/board", member=member_auth.ALLOW_TEAM_CHANNEL)
async def team_channel_board(org_id: str, channel_id: str, request: Request, limit: int = Query(60, ge=1, le=100)):
    from src.web import app_channel_board

    root = _pkg()._root(org_id)
    result = _team_response(await _team_call(request, org_id, lambda service, actor:
        app_channel_board.read(root, service, actor, channel_id, limit=limit), channel_id=channel_id))
    return result if isinstance(result, Response) else JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get(_ORG + "/channels/{channel_id}/threads", member=member_auth.ALLOW)
async def channel_threads(org_id: str, channel_id: str, request: Request, tab: str = "all", limit: int = 100):
    codex = await _codex_channel(org_id, channel_id, request)
    if codex is not None:
        return codex if isinstance(codex, Response) else _no_store({"threads": [], "nextCursor": None})
    if is_person_dm(channel_id):
        return await _person_dm_call(request, org_id, lambda direct, actor:
                                     _person_dm_empty(direct, actor, channel_id, {"threads": [], "nextCursor": None}))
    team = await _team_call(request, org_id, lambda service, actor: {
        "threads": service.threads(actor, channel_id, tab=tab, limit=limit), "nextCursor": None},
        channel_id=channel_id)
    if team is not None:
        return team
    answer = await _as_member(request, org_id, channel_id, lambda *_found: {"threads": [], "nextCursor": None})
    if answer is not None:
        return answer
    if _main_channel(org_id, channel_id) is None and _member_channel(org_id, channel_id) is None:
        return _error(404, "not_found", "没有这个对话")
    return {"threads": [], "nextCursor": None}


@router.get(_ORG + "/unread-threads", member=member_auth.ALLOW)
async def unread_team_threads(org_id: str, request: Request):
    return await _team_call(request, org_id, lambda service, actor: {"count": service.unread_thread_count(actor)},
                            empty_listing={"count": 0})


# ── 等你确认：手机钥匙申请、记忆候选（旧 v0.2 Desktop 停发后迁到这里，ADR-015 W2）────────────────

async def _review_call(fn):
    from src.web.app_review_queue import ReviewError
    from src.workflow.members.personal_space import SpaceUnavailable
    try:
        return _no_store(await asyncio.to_thread(fn))
    except ReviewError as error:
        return _error(error.status, error.code, str(error))
    except Refused:
        return _error(403, "forbidden", _NOT_MEMBER)
    except (SpaceUnavailable, OSError):
        return _error(503, "unavailable", "暂时读不出来，请稍后重试")


class _PhoneKeyDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    approve: bool


@router.get(_ORG + "/me/phone-keys")
async def phone_key_requests(org_id: str, request: Request):
    """新手机的签名钥匙等所有者批准；已信任的手机可以移除。只有所有者。"""
    from src.web import app_review_queue
    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    if not who.is_owner or not app_staff.owner_proof(request):
        return _error(403, "forbidden", "只有所有者能管理手机钥匙")
    return await _review_call(lambda: app_review_queue.phone_keys(root))


@router.post(_ORG + "/me/phone-keys/{device_id}")
async def decide_phone_key_request(org_id: str, device_id: str, body: _PhoneKeyDecision, request: Request):
    from src.web import app_review_queue
    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    if not who.is_owner or not app_staff.owner_proof(request) or not views.owner_connection():
        return _error(403, "forbidden", "只有所有者能批准手机钥匙")
    return await _review_call(lambda: app_review_queue.decide_phone_key(root, device_id, body.approve))


@router.delete(_ORG + "/me/phone-keys/trusted/{code}")
async def remove_trusted_phone_key(org_id: str, code: str, request: Request):
    from src.web import app_review_queue
    root = _pkg()._root(org_id)
    who = member_auth.principal(request, root)
    if not who.is_owner or not app_staff.owner_proof(request) or not views.owner_connection():
        return _error(403, "forbidden", "只有所有者能移除信任的手机")
    return await _review_call(lambda: app_review_queue.remove_trusted_phone(root, code))


class _MemoryCandidateDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    approve: bool
    replace: List[str] = Field(default_factory=list, max_length=5)


@router.get(_ORG + "/me/memory-candidates", member=member_auth.ALLOW)
async def memory_candidates(org_id: str, request: Request):
    """助理提的记忆候选，等这个人自己确认：所有者看主助理的，成员看自己私人助理的。"""
    from src.web import app_review_queue
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None or (not who.is_owner and not is_member_id(who.id)):
        return _error(403, "forbidden", _NOT_MEMBER)
    return await _review_call(lambda: app_review_queue.memory_candidates(root, who))


@router.post(_ORG + "/me/memory-candidates/{candidate_id}", member=member_auth.ALLOW)
async def decide_memory_candidate(org_id: str, candidate_id: str, body: _MemoryCandidateDecision, request: Request):
    from src.web import app_review_queue
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None or (not who.is_owner and not is_member_id(who.id)):
        return _error(403, "forbidden", _NOT_MEMBER)
    if who.is_owner and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "确认记忆需要已认证的同源会话")

    def run():
        if who.is_owner:
            return app_review_queue.decide_memory_candidate(root, who, candidate_id, body.approve, body.replace)
        with MemberRegistry(root).while_member_active(who):
            return app_review_queue.decide_memory_candidate(root, who, candidate_id, body.approve, body.replace)

    return await _review_call(run)


@router.post(_ORG + "/right-hand-decisions/{decision_id}/undo", status_code=204)
async def undo_right_hand(org_id: str, decision_id: str):
    _pkg()._root(org_id)
    return _error(404, "not_found", "没有这个代批决定（代批没有打开过）")


# ── 消息上的几个动作（如实回答）─────────────────────────────────────────────────

async def _message_unavailable(request: Request, org_id: str, code: str, message: str, *, status: int = 409):
    root = _pkg()._root(org_id)
    if not member_auth.principal(request, root).is_owner or not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", _NEEDS_OWNER)
    return _error(status, code, message)


@router.post(_ORG + "/messages/{message_id}/answer-now")
async def answer_message_now(org_id: str, message_id: str, request: Request):
    """本机所有者可以重试个人 Codex 未能取得会话的原消息。"""
    root = _pkg()._root(org_id)
    if app_staff.owner_proof(request) and _local_personal_codex_owner(root, request):
        target = _staff_read(lambda: app_staff.codex_task_for_message(root, message_id))
        if isinstance(target, JSONResponse):
            return target
        if target is not None:
            await _pkg()._dispatch_ready(root)
            return _staff_read(lambda: app_staff.retry_codex_answer(root, *target))
    return await _message_unavailable(request, org_id, "message.nothing_waiting",
                                      "没接模型时消息不会发出，没有等待回答的消息；接上模型后请重新发送")


@router.post(_ORG + "/messages/{message_id}/cancel-follow-up")
async def cancel_message_follow_up(org_id: str, message_id: str, request: Request):
    return await _message_unavailable(request, org_id, "follow_up.not_pending", "没有等着回来的跟进")


class _MessageCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    body: str = Field(min_length=1, max_length=8000)


@router.post(_ORG + "/messages/{message_id}/correction")
async def correct_agent_message(org_id: str, message_id: str, body: _MessageCorrection, request: Request):
    """把纠正存成 agent 的经验还没有：如实拒绝，不存一份不生效的数据。"""
    return await _message_unavailable(request, org_id, "message.correction_unavailable",
                                      "纠正还不能存成 agent 的经验；可以直接在对话里告诉它")


@router.put(_ORG + "/skill-settings")
async def save_skill_settings(org_id: str, body: Dict[str, Any], request: Request):
    """「agent 自己改进技能」在这里没有对应能力（技能改动都要主人核对）：只接受关着。"""
    root = _pkg()._root(org_id)
    refused = await _owner_write(request, root, "技能设置")
    if refused:
        return refused
    if body != {"agentsImprove": False}:
        return _error(400, "unsupported", "这里的技能改动都要主人核对，不能让 agent 自己改")
    return {"agentsImprove": False}


@router.put(_ORG + "/agents/{agent_id}/skills")
async def set_agent_skills(org_id: str, agent_id: str, body: Dict[str, Any], request: Request):
    """主助理启用哪些个人技能。专员按岗位装配，不在这里改。"""
    from src.workflow.workbench.personal_skills import SkillConflict
    root = _pkg()._root(org_id)
    owner_verified = app_staff.owner_proof(request)
    if not member_auth.principal(request, root).is_owner or (views.owner_connection() and not owner_verified):
        return _error(403, "owner_proof_required", "启停个人技能需要已认证的同源所有者会话")
    if agent_id != views.main_agent_id(root):
        return _error(404 if not _known_agent(org_id, agent_id) else 400, "unsupported", "专员的技能按岗位装配")
    rows = body.get("skills")
    if set(body) != {"skills"} or not isinstance(rows, list):
        return _error(400, "invalid", "需要技能 id 列表")
    referenced = None
    if all(isinstance(row, str) for row in rows):
        wanted = rows
    elif all(isinstance(row, dict) and set(row) == {"skillId", "enabled"}
             and isinstance(row["skillId"], str) and type(row["enabled"]) is bool for row in rows):
        if not owner_verified:
            return _error(403, "owner_proof_required", "启停个人技能需要已认证的同源所有者会话")
        referenced = [row["skillId"] for row in rows]
        if len(set(referenced)) != len(referenced):
            return _error(400, "invalid", "同一个技能只能指定一次")
        wanted = [row["skillId"] for row in rows if row["enabled"]]
    else:
        return _error(400, "invalid", "需要技能 id 列表或技能启停状态")
    try:
        return {"skills": await asyncio.to_thread(views.set_main_skills, root, wanted, referenced=referenced,
                                                 owner_verified=owner_verified)}
    except LookupError:
        return _error(404, "not_found", "没有这条技能")
    except PermissionError as error:
        return _error(403, "owner_proof_required", str(error))
    except SkillConflict as error:
        return _error(409, "conflict", str(error))
    except (ValueError, OSError):
        return _error(409, "unavailable", "个人技能无法处理，请检查格式、版本和存储权限")


def _may_access_desktop_uploads(request: Request, root: str) -> bool:
    return member_auth.principal(request, root).is_owner and app_staff.owner_proof(request)


def _drive_of(request: Request, root: str, *, adding: bool = False) -> str | None:
    """这个请求用谁的云盘：所有者（带所有者证明）是 ""，成员是他自己的 id（ADR-039 第 6 步），不行是 None。

    成员的云盘只有他本人看得到，所有者也看不到。往里加文件（上传、新建、新版本）要持有「上传文件」；
    看、下载、删除自己已有的文件不用，项被收回后文件还是他的。成员云盘的一切都不走手机桥。"""
    who = member_auth.principal(request, root)
    if who.is_owner:
        return "" if app_staff.owner_proof(request) else None
    if not who.is_member or _via_bridge(request):
        return None
    if adding and not app_members.may(root, who, "material.upload"):
        return None
    return who.id


_NO_DRIVE = "上传文件需要「上传文件」权限"


@router.get(_ORG + "/artifacts", member=member_auth.ALLOW)
async def artifacts(org_id: str, request: Request, response: Response, q: str = "", kind: str = "", kinds: str = ""):
    root = _pkg()._root(org_id)
    wanted = {value for value in [kind, *kinds.split(",")] if value} or None
    if member_auth.principal(request, root).is_member:
        mine = _drive_of(request, root)
        if mine is None:
            return {"artifacts": [], "counts": {}, "nextCursor": None}
        response.headers["Cache-Control"] = "no-store"
        return _listing(lambda: views.artifacts(root, query=q, kinds=wanted, uploads_of=mine))
    include_uploads = _may_access_desktop_uploads(request, root)
    if include_uploads:
        response.headers["Cache-Control"] = "no-store"
    return _listing(lambda: views.artifacts(root, query=q, kinds=wanted, include_uploads=include_uploads))


@router.post(_ORG + "/artifacts/files", status_code=201, member=member_auth.ALLOW)
async def upload_artifact(org_id: str, request: Request, response: Response):
    return await _create_private_artifact(org_id, request, response, app_artifact_upload.read_form)


@router.post(_ORG + "/artifacts/{artifact_id}/files", status_code=201, member=member_auth.ALLOW)
async def upload_artifact_version(org_id: str, artifact_id: str, request: Request, response: Response):
    root = _pkg()._root(org_id)
    drive = _drive_of(request, root, adding=True)
    if drive is None:
        return _error(403, "owner_proof_required", "上传制品版本需要已认证的所有者或「上传文件」权限")
    try:
        note, content = await app_artifact_upload.read_form(request, for_version=True)
        if not isinstance(content, app_artifact_upload.FileUpload):
            return _error(415, "artifact.upload_format", "只可追加私有文本制品的版本")
        saved = await asyncio.to_thread(app_artifacts.upload_version, root, artifact_id, content, note or None, drive)
    except (app_artifact_upload.UploadError, app_artifacts.ArtifactReadError) as error:
        return _error(error.status, error.code, str(error))
    except HomeMaintenanceError:
        return _error(409, "unavailable", "工作区正在处理其他变更，请稍后重试")
    except (OSError, ValueError, KeyError, TypeError):
        return _error(503, "unavailable", "暂时无法保存制品版本")
    response.headers["Cache-Control"] = "no-store"
    return saved


@router.post(_ORG + "/artifacts", status_code=201, member=member_auth.ALLOW)
async def create_artifact(org_id: str, request: Request, response: Response):
    """Create a private document, table, or HTML artifact from JSON."""
    return await _create_private_artifact(org_id, request, response, app_artifact_upload.read_json)


async def _create_private_artifact(org_id: str, request: Request, response: Response, read):
    root = _pkg()._root(org_id)
    drive = _drive_of(request, root, adding=True)
    if drive is None:
        return _error(403, "owner_proof_required", "创建或上传制品需要已认证的所有者或「上传文件」权限")
    try:
        title, content = await read(request)
        artifact = await asyncio.to_thread(views.upload_artifact, root, title, content, uploads_of=drive)
    except app_artifact_upload.UploadError as error:
        return _error(error.status, error.code, str(error))
    except HomeMaintenanceError:
        return _error(409, "unavailable", "工作区正在处理其他变更，请稍后重试")
    except (OSError, ValueError):
        return _error(503, "unavailable", "暂时无法保存上传文件")
    response.headers["Cache-Control"] = "no-store"
    return artifact


_CARD = re.compile(r"blk_[a-f0-9]{32}")


async def _card_call(request: Request, org_id: str, card_id: str, action):
    """频道里的投票、选择卡：按卡片所在频道判定谁能看、能投、能答。"""
    from src.workflow.members.channel_cards import CardConflict
    if not _CARD.fullmatch(card_id):
        return _error(404, "not_found", "没有这张卡片")

    def guarded(service, actor):
        try:
            return action(service, actor)
        except CardConflict as error:
            return _error(409, error.code, str(error))
    result = await _team_call(request, org_id, guarded)
    if isinstance(result, dict):
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
    return result


@router.get(_ORG + "/polls/{poll_id}", member=member_auth.ALLOW_POLL_CARD)
async def channel_poll(org_id: str, poll_id: str, request: Request):
    def read(service, actor):
        card = service.card_view(actor, poll_id)
        if card["kind"] != "poll":
            raise LookupError("没有这个投票")
        return app_channel_agents.poll(service, card)
    return await _card_call(request, org_id, poll_id, read)


class _PollVote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    options: list[int] = Field(max_length=10)


@router.put(_ORG + "/polls/{poll_id}/vote", member=member_auth.ALLOW_POLL_CARD)
async def vote_channel_poll(org_id: str, poll_id: str, body: _PollVote, request: Request):
    def vote(service, actor):
        service.vote(actor, poll_id, body.options)
        return app_channel_agents.poll(service, service.card_view(actor, poll_id))
    return await _card_call(request, org_id, poll_id, vote)


@router.get(_ORG + "/choices/{choices_id}", member=member_auth.ALLOW_CHOICES_CARD)
async def channel_choices(org_id: str, choices_id: str, request: Request):
    def read(service, actor):
        card = service.card_view(actor, choices_id)
        if card["kind"] != "choices":
            raise LookupError("没有这张选择卡")
        return app_channel_agents.choices(service, card)
    return await _card_call(request, org_id, choices_id, read)


class _ChoicesAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    picks: list[int] = Field(max_length=4)
    clientId: str = Field(min_length=1, max_length=120)
    others: list[str | None] | None = Field(default=None, max_length=4)


@router.post(_ORG + "/choices/{choices_id}/answer", member=member_auth.ALLOW_CHOICES_CARD)
async def answer_channel_choices(org_id: str, choices_id: str, body: _ChoicesAnswer, request: Request):
    """先答的算：答案作为这个人的消息发在话题里，再交给发卡的 agent 接着做。"""
    answered = {}

    def answer(service, actor):
        card, message = service.answer_choices(actor, choices_id, body.picks, body.others, body.clientId)
        answered.update(card=card, message=message, actor=actor, service=service)
        return {"choices": app_channel_agents.choices(service, service.card_view(actor, choices_id)),
                "messageId": message["id"]}
    result = await _card_call(request, org_id, choices_id, answer)
    if answered:
        root = _pkg()._root(org_id)
        try:
            await _pkg()._dispatch_ready(root)
            app_channel_agents.answered(root, answered["service"], answered["actor"], answered["card"],
                                        answered["message"])
        except Exception:  # noqa: BLE001 —— 答案已存好；交给 agent 失败时它会在话题里说明，或在下一次 @ 时接上
            logging.getLogger(__name__).warning("选择卡的答案没能交给 agent", exc_info=True)
    return result


class _CardReply(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: str = Field(min_length=1, max_length=4000)
    clientId: str = Field(min_length=1, max_length=120)


@router.post(_ORG + "/artifacts/{artifact_id}/reply", member=member_auth.ALLOW_ARTIFACT_CARD)
async def reply_to_card(org_id: str, artifact_id: str, body: _CardReply, request: Request):
    """在 agent 发的投票、选择卡上回复：这句话作为这个人在话题里的一条消息，交给发卡的 agent 接着做。
    别的制品不是谁发的卡片，没有「回复给 agent」这回事。"""
    if not _CARD.fullmatch(artifact_id):
        return _error(404, "not_found", "只有频道里 agent 发的卡片能回复")
    replied = {}

    def reply(service, actor):
        card, message = service.reply_card(actor, artifact_id, body.text, body.clientId)
        replied.update(card=card, message=message, actor=actor, service=service)
        return {"id": message["id"]}

    result = await _card_call(request, org_id, artifact_id, reply)
    if replied:
        root = _pkg()._root(org_id)
        try:
            await _pkg()._dispatch_ready(root)
            app_channel_agents.answered(root, replied["service"], replied["actor"], replied["card"], replied["message"])
        except Exception:  # noqa: BLE001 —— 回复已经发出；交给 agent 失败时它会在话题里说明
            logging.getLogger(__name__).warning("卡片上的回复没能交给 agent", exc_info=True)
    return result


@router.get(_ORG + "/artifacts/{artifact_id}", member=member_auth.ALLOW)
async def artifact(org_id: str, artifact_id: str, request: Request, response: Response, version: int | None = None):
    if _CARD.fullmatch(artifact_id):                    # 频道里 agent 发的投票、选择卡
        if version not in (None, 1):
            return _error(404, "not_found", "没有这个制品")
        return await _card_call(request, org_id, artifact_id, lambda service, actor: app_channel_agents.artifact(
            _pkg()._root(org_id), service.card_view(actor, artifact_id)))
    root = _pkg()._root(org_id)
    mine = ""
    if member_auth.principal(request, root).is_member:     # 成员只看自己云盘里的
        mine = _drive_of(request, root) or ""
        if not mine:
            return _error(404, "not_found", "没有这个制品")
    include_uploads = bool(mine) or _may_access_desktop_uploads(request, root)
    if include_uploads:
        response.headers["Cache-Control"] = "no-store"
    try:
        found = views.artifact(root, artifact_id, version, include_uploads=include_uploads, uploads_of=mine)
    except (OSError, ValueError):
        return _error(503, "unavailable", "暂时无法读取制品")
    return found if found is not None else _error(404, "not_found", "没有这个制品")


@router.get(_ORG + "/artifacts/{artifact_id}/versions", member=member_auth.ALLOW)
async def desktop_artifact_versions(org_id: str, artifact_id: str, request: Request):
    return await _artifact_read(org_id, artifact_id, request, app_artifacts.versions)  # (root, aid, mine)


@router.post(_ORG + "/artifacts/{artifact_id}/versions", member=member_auth.ALLOW)
async def append_artifact_version(org_id: str, artifact_id: str, request: Request):
    from src.agents.tools.artifacts import ArtifactVersionConflict
    root = _pkg()._root(org_id)
    drive = _drive_of(request, root, adding=True)
    if drive is None:
        return _error(403, "owner_proof_required", "编辑制品需要已认证的所有者或「上传文件」权限")
    try:
        base_version, content, note, title = await app_artifact_upload.read_version(request)
        result = await asyncio.to_thread(views.append_structured_artifact, root, artifact_id,
                                         base_version, content, note, title, uploads_of=drive)
    except app_artifact_upload.UploadError as error:
        return _error(error.status, error.code, str(error))
    except ArtifactVersionConflict as error:
        return _error(409, "artifact.version_conflict", str(error))
    except FileNotFoundError:
        return _error(404, "not_found", "没有这个制品")
    except HomeMaintenanceError:
        return _error(409, "unavailable", "工作区正在处理其他变更，请稍后重试")
    except ValueError:
        return _error(422, "artifact.edit_format", "这里只能编辑已有的私有文档或表格")
    except OSError:
        return _error(503, "unavailable", "暂时无法保存制品版本")
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get(_ORG + "/artifacts/{artifact_id}/download", member=member_auth.ALLOW)
async def desktop_artifact_download(org_id: str, artifact_id: str, request: Request, version: int | None = None):
    return await _artifact_read(org_id, artifact_id, request,
                                lambda root, aid, mine: app_artifacts.download(root, org_id, aid, version, mine))


@router.get(_ORG + "/artifacts/{artifact_id}/file", member=member_auth.ALLOW)
async def desktop_artifact_file(org_id: str, artifact_id: str, request: Request, version: int | None = None,
                                format: str = "", expires: int | None = None, signature: str = ""):
    return await _artifact_read(
        org_id, artifact_id, request,
        lambda root, aid, mine: app_artifacts.file(root, org_id, aid, version, format, expires, signature, mine),
    )


async def _artifact_read(org_id, artifact_id, request, action):
    root = _pkg()._root(org_id)
    drive = _drive_of(request, root)
    if drive is None:
        return _error(403, "owner_proof_required", "查看制品文件和历史需要已认证的所有者，成员只能看自己的云盘")
    try:
        return await asyncio.to_thread(action, root, artifact_id, drive)
    except app_artifacts.ArtifactReadError as error:
        return _error(error.status, error.code, str(error))
    except (OSError, ValueError, TypeError):
        return _error(409, "artifact.unavailable", "无法读取已保存的制品")


@router.delete(_ORG + "/artifacts/{artifact_id}", status_code=204, member=member_auth.ALLOW)
async def delete_artifact(org_id: str, artifact_id: str, request: Request):
    """Drive 中的删除保留完整版本历史，可从回收站恢复。"""
    root = _pkg()._root(org_id)
    drive = await _artifact_trash_owner(request, root)
    if not isinstance(drive, str):
        return drive
    try:
        removed = await asyncio.to_thread(_apply_to_artifact_trash, root, drive, _trash_artifact, artifact_id)
    except HomeMaintenanceError:
        return _artifact_trash_busy()
    except TrashConflict as error:
        return _error(409, "conflict", str(error))
    except (OSError, ValueError):
        return _error(503, "unavailable", "无法将制品移入回收站")
    return Response(status_code=204) if removed else _error(404, "not_found", "没有这个制品")


def _apply_to_artifact_trash(root: str, drive: str, action, *args):
    # Acquire the outer lease before resolving or creating state. The store takes its own inner lock.
    with home_maintenance(root):
        if drive:                                      # 成员：只有他自己云盘的回收站
            return action((views.member_drive(root, drive, trash=True),), *args)
        # 两个库各有各的回收站，所有者上传的私有库在前（与详情、下载同序）
        return action((ArtifactTrash(root, desktop_uploads=True), ArtifactTrash(root)), *args)


def _trash_artifact(stores, artifact_id: str) -> bool:
    return next((store for store in stores if store.exists(artifact_id)), stores[-1]).move_to_trash(artifact_id)


def _trashed_artifacts(stores):
    rows = [(*row, store is stores[0]) for store in stores for row in store.trashed()]
    return sorted(rows, key=lambda row: (row[1], row[0]["id"]), reverse=True)


def _restore_trashed(stores, artifact_id: str) -> str:
    for store in stores:
        outcome = store.restore(artifact_id)
        if outcome != "not_found":
            return outcome
    return "not_found"


def _purge_trashed(stores, artifact_id: str) -> bool:
    return any(store.purge(artifact_id) for store in stores)


def _artifact_trash_busy():
    # Drive Undo interprets 409 as expiry.
    return _error(423, "unavailable", "工作区正在处理其他变更，请稍后重试")


async def _artifact_trash_owner(request: Request, root: str):
    """谁的回收站：所有者是 ""，成员是他自己云盘的（他的 id），不行就是拒绝的应答。"""
    if member_auth.principal(request, root).is_member:
        mine = _drive_of(request, root)
        return mine if mine else _error(403, "forbidden", "成员只能管理自己云盘的回收站")
    refused = await _owner_write(request, root, "制品回收站")
    if refused:
        return refused
    if not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "制品回收站需要主人令牌或同源登录")
    return ""


@router.get(_ORG + "/artifacts-trash", member=member_auth.ALLOW)
async def list_artifact_trash(org_id: str, request: Request):
    root = _pkg()._root(org_id)
    if member_auth.principal(request, root).is_member and not _drive_of(request, root):
        return JSONResponse({"files": []}, headers={"Cache-Control": "no-store"})
    drive = await _artifact_trash_owner(request, root)
    if not isinstance(drive, str):
        return drive
    try:
        deleted = await asyncio.to_thread(_apply_to_artifact_trash, root, drive, _trashed_artifacts)
    except HomeMaintenanceError:
        return _artifact_trash_busy()
    except (OSError, ValueError):
        return _error(503, "unavailable", "无法读取制品回收站")
    return JSONResponse({"files": [views.trashed_artifact(root, meta, deleted_at, purge_at, desktop_upload=uploaded,
                                                          uploads_of=drive)
                                   for meta, deleted_at, purge_at, uploaded in deleted]},
                        headers={"Cache-Control": "no-store"})


@router.post(_ORG + "/artifacts/{artifact_id}/restore", status_code=204, member=member_auth.ALLOW)
async def restore_artifact(org_id: str, artifact_id: str, request: Request):
    root = _pkg()._root(org_id)
    drive = await _artifact_trash_owner(request, root)
    if not isinstance(drive, str):
        return drive
    try:
        outcome = await asyncio.to_thread(_apply_to_artifact_trash, root, drive, _restore_trashed, artifact_id)
    except HomeMaintenanceError:
        return _artifact_trash_busy()
    except TrashConflict as error:
        # The Drive's Undo maps HTTP 409 to expiration; a live duplicate is a different refusal.
        return _error(422, "artifact.restore_id_taken", str(error))
    except (OSError, ValueError):
        return _error(503, "unavailable", "无法恢复这个制品")
    if outcome == "expired":
        return _error(409, "artifact.purged", "这个制品已超过 30 天还原期限")
    if outcome == "purged":
        return _error(410, "artifact.permanently_deleted", "这个制品已被永久删除")
    return Response(status_code=204) if outcome == "restored" else _error(404, "not_found", "没有这个制品")


@router.delete(_ORG + "/artifacts-trash/{artifact_id}", status_code=204, member=member_auth.ALLOW)
async def purge_artifact(org_id: str, artifact_id: str, request: Request):
    root = _pkg()._root(org_id)
    drive = await _artifact_trash_owner(request, root)
    if not isinstance(drive, str):
        return drive
    try:
        removed = await asyncio.to_thread(_apply_to_artifact_trash, root, drive, _purge_trashed, artifact_id)
    except HomeMaintenanceError:
        return _artifact_trash_busy()
    except (OSError, ValueError):
        return _error(503, "unavailable", "无法永久删除这个制品")
    return Response(status_code=204) if removed else _error(404, "not_found", "没有这个已删除的制品")


def _home_dashboard_payload(root: str, who: str) -> Dict[str, Any]:
    created = views.person(root)["joinedAt"]
    return {
        "id": views.home_id(root),
        "kind": "home",
        "title": "",
        "about": "",
        "audience": "private",
        "roleIds": [],
        "editPolicy": "owner",
        "editRoleIds": [],
        "pinned": False,
        "position": 0,
        "owner": None,
        "ownerUserId": views.owner_id(root),
        "mine": True,
        "widgetCount": 0,
        "thumbs": [],
        "viewerCount": 1,
        "canEdit": True,
        "canManage": False,
        "proposal": None,
        "createdAt": created,
        "updatedAt": created,
        "widgets": [],
        "tiles": app_prefs.home_tiles(root, who),
    }


@router.get(_ORG + "/dashboards/home", member=member_auth.ALLOW)
async def home_dashboard(org_id: str, request: Request):
    """首页版面：「等我处理」「正在进行」和「改进建议」三块，支持持久化排序与尺寸。"""
    root = _pkg()._root(org_id)
    who = _who(request, root)
    user_id = who.id if who is not None else views.owner_id(root)
    return _home_dashboard_payload(root, user_id)


@router.put(_ORG + "/dashboards/{dashboard_id}/layout", member=member_auth.ALLOW)
async def save_dashboard_layout(org_id: str, dashboard_id: str, request: Request):
    """保存首页版面固定卡片顺序与尺寸。"""
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    home_id = views.home_id(root)
    if dashboard_id not in {home_id, "home", f"home:{org_id}"}:
        return _error(404, "not_found", "没有这个仪表盘")
    body = await _body(request)
    tiles = body.get("tiles")
    if tiles is not None:
        try:
            await asyncio.to_thread(app_prefs.set_home_tiles, root, who.id, tiles)
        except ValueError as exc:
            return _error(400, "bad_request", str(exc))
    return _home_dashboard_payload(root, who.id)


@router.get(_ORG + "/computer-setup", member=member_auth.ALLOW)
async def computer_setup(org_id: str):
    _pkg()._root(org_id)
    return {"mode": "pair", "memberPairing": True, "state": None, "step": None, "reason": None, "since": None, "requestedAt": None,
            "expectedReadyAt": None, "secondsLeft": None, "secondsWaited": None, "notifyByEmail": False,
            "specs": None, "machineId": None}


@router.get(_ORG + "/agents/{agent_id}", member=member_auth.ALLOW)
async def agent_detail(org_id: str, agent_id: str, request: Request):
    root = _pkg()._root(org_id)
    if getattr(request.state, "member_account", None) is not None:
        who = _who(request, root)
        if who is None:
            return _error(403, "forbidden", _NOT_MEMBER)
        detail = await asyncio.to_thread(app_members.member_agent_detail, root, who, agent_id)
        return detail if detail is not None else _error(404, "not_found", "没有这个角色")
    roster = app_members.directory_agents(root, member_auth.principal(request, root))
    agent = next((a for a in roster if a["id"] == agent_id), None)
    if agent is None:
        return _error(404, "not_found", "没有这个角色")
    return views.agent_detail(root, agent)


# ── 规格书的批准卡、交接卡（ADR-038 第 3 步）：全家按频道权限看，只有所有者能批准、退回 ──

_SPEC_CARD = re.compile(r"spc_[a-f0-9]{32}")
_SPEC_CHANGE = re.compile(r"scr_[a-f0-9]{32}")
_DELIVERY = re.compile(r"dlv_[a-f0-9]{32}")
_VERDICT = re.compile(r"vdt_[a-f0-9]{32}")


class _SpecApprove(BaseModel):
    model_config = ConfigDict(extra="forbid")
    targetChannelId: str = Field(default="", max_length=64)


class _SpecReject(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=1, max_length=1000)


async def _spec_call(request: Request, org_id: str, channel_id: str, card_id: str, action):
    if not _SPEC_CARD.fullmatch(card_id):
        return _error(404, "not_found", "没有这张规格书卡片")

    def guarded(service, actor):
        try:
            return action(service, actor)
        except ValueError as error:
            return _error(409, "spec.conflict", str(error))
    result = await _team_call(request, org_id, guarded, channel_id=channel_id)
    if result is None:
        return _error(404, "not_found", "没有这张规格书卡片")
    return result


def _spec_shown(result):
    return JSONResponse(result, headers={"Cache-Control": "no-store"}) if isinstance(result, dict) else result


@router.get(_ORG + "/channels/{channel_id}/spec-cards/{card_id}", member=member_auth.ALLOW_SPEC_CARD)
async def channel_spec_card(org_id: str, channel_id: str, card_id: str, request: Request):
    from src.web import app_specs
    root = _pkg()._root(org_id)
    return _spec_shown(await _spec_call(request, org_id, channel_id, card_id,
                                        lambda service, actor: app_specs.view(root, service, actor, channel_id, card_id)))


async def _after_spec(request: Request, org_id: str, channel_id: str, result):
    """批准、退回之后：在事件循环线程里叫该开工的 agent（派活要登记进执行池），失败不影响卡片本身。"""
    if not isinstance(result, tuple):
        return result
    shown, message, handles = result
    if message is not None and handles:
        from src.web import app_channels
        root = _pkg()._root(org_id)
        try:
            actor = _who(request, root)
            await _pkg()._dispatch_ready(root)
            app_channel_agents.call(root, app_channels.channels(root), actor, message["channelId"], message,
                                    handles=handles)
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).warning("规格书交接后叫 agent 失败", exc_info=True)
    return JSONResponse(shown, headers={"Cache-Control": "no-store"})


@router.post(_ORG + "/channels/{channel_id}/spec-cards/{card_id}/approve", member=member_auth.ALLOW_SPEC_CARD,
             route_class_override=_admin("roles.approve", "spec.approved"))
async def approve_channel_spec_card(org_id: str, channel_id: str, card_id: str, body: _SpecApprove,
                                    request: Request):
    from src.web import app_specs
    root = _pkg()._root(org_id)
    result = await _spec_call(request, org_id, channel_id, card_id, lambda service, actor: app_specs.approve(
        root, service, actor, channel_id, card_id, body.targetChannelId.strip()))
    return await _after_spec(request, org_id, channel_id, result)


@router.post(_ORG + "/channels/{channel_id}/spec-cards/{card_id}/reject", member=member_auth.ALLOW_SPEC_CARD,
             route_class_override=_admin("roles.approve", "spec.rejected"))
async def reject_channel_spec_card(org_id: str, channel_id: str, card_id: str, body: _SpecReject,
                                   request: Request):
    from src.web import app_specs
    root = _pkg()._root(org_id)
    result = await _spec_call(request, org_id, channel_id, card_id, lambda service, actor: app_specs.reject(
        root, service, actor, channel_id, card_id, body.reason))
    return await _after_spec(request, org_id, channel_id, result)


# ── 规格变更请求（ADR-038 第 3 步第二部分）：开发在交接话题里提，所有者转给产品或不改 ──

class _SpecDecline(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(min_length=1, max_length=1000)


async def _change_call(request: Request, org_id: str, channel_id: str, change_id: str, action):
    if not _SPEC_CHANGE.fullmatch(change_id):
        return _error(404, "not_found", "没有这条规格变更请求")
    return await _spec_call(request, org_id, channel_id, "spc_" + "0" * 32, action)


@router.get(_ORG + "/channels/{channel_id}/spec-changes/{change_id}", member=member_auth.ALLOW_SPEC_CHANGE)
async def channel_spec_change(org_id: str, channel_id: str, change_id: str, request: Request):
    from src.web import app_specs
    root = _pkg()._root(org_id)
    return _spec_shown(await _change_call(request, org_id, channel_id, change_id, lambda service, actor:
                                          app_specs.view_change(root, service, actor, channel_id, change_id)))


@router.post(_ORG + "/channels/{channel_id}/spec-changes/{change_id}/forward", member=member_auth.ALLOW_SPEC_CHANGE,
             route_class_override=_admin("roles.approve", "spec.change_forwarded"))
async def forward_channel_spec_change(org_id: str, channel_id: str, change_id: str, request: Request):
    from src.web import app_specs
    root = _pkg()._root(org_id)
    result = await _change_call(request, org_id, channel_id, change_id, lambda service, actor:
                                app_specs.forward_change(root, service, actor, channel_id, change_id))
    return await _after_spec(request, org_id, channel_id, result)


@router.post(_ORG + "/channels/{channel_id}/spec-changes/{change_id}/decline", member=member_auth.ALLOW_SPEC_CHANGE,
             route_class_override=_admin("roles.approve", "spec.change_declined"))
async def decline_channel_spec_change(org_id: str, channel_id: str, change_id: str, body: _SpecDecline,
                                      request: Request):
    from src.web import app_specs
    root = _pkg()._root(org_id)
    result = await _change_call(request, org_id, channel_id, change_id, lambda service, actor:
                                app_specs.decline_change(root, service, actor, channel_id, change_id, body.note))
    return await _after_spec(request, org_id, channel_id, result)


# ── 话题里的交付卡（ADR-038 第 3 步第三部分）：大家看，所有者推送并开 PR ──

async def _delivery_call(request: Request, org_id: str, channel_id: str, card_id: str, action):
    if not _DELIVERY.fullmatch(card_id):
        return _error(404, "not_found", "没有这张交付卡")
    return await _spec_call(request, org_id, channel_id, "spc_" + "0" * 32, action)


@router.get(_ORG + "/channels/{channel_id}/delivery-cards/{card_id}", member=member_auth.ALLOW_DELIVERY_CARD)
async def channel_delivery_card(org_id: str, channel_id: str, card_id: str, request: Request):
    from src.web import app_deliveries
    root = _pkg()._root(org_id)
    return _spec_shown(await _delivery_call(request, org_id, channel_id, card_id, lambda service, actor:
                                            app_deliveries.view(root, service, actor, channel_id, card_id)))


@router.get(_ORG + "/channels/{channel_id}/delivery-cards/{card_id}/codex-session")
async def channel_codex_receipt(org_id: str, channel_id: str, card_id: str, request: Request):
    from src.web import app_deliveries
    from ._common import _local_personal_codex_owner

    root = _pkg()._root(org_id)
    if not _local_personal_codex_owner(root, request):
        return _error(403, "forbidden", "只有本机所有者可以查看 Codex 执行详情")
    return _spec_shown(await _delivery_call(request, org_id, channel_id, card_id, lambda service, actor:
                                            app_deliveries.codex_session(root, service, actor, channel_id, card_id)))


class _PublishDelivery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation: str = Field(pattern=r"^[a-f0-9]{64}$")


@router.get(_ORG + "/channels/{channel_id}/delivery-cards/{card_id}/plan", member=member_auth.ALLOW_DELIVERY_CARD)
async def channel_delivery_plan(org_id: str, channel_id: str, card_id: str, request: Request):
    """推送前核对这张交付卡的去向（所有者或有批准权限的人；成员只能推送并开 PR）。"""
    from src.web import app_deliveries
    root = _pkg()._root(org_id)

    def read(service, actor):
        try:
            return app_deliveries.plan(root, service, actor, channel_id, card_id)
        except app_deliveries.LocalMergeOwnerOnly as error:
            return _error(403, "delivery.owner_local_merge", str(error))
        except ValueError as error:
            return _error(409, "delivery_target_unavailable", str(error))

    return _spec_shown(await _delivery_call(request, org_id, channel_id, card_id, read))


@router.post(_ORG + "/channels/{channel_id}/delivery-cards/{card_id}/publish", member=member_auth.ALLOW_DELIVERY_CARD,
             route_class_override=_admin("roles.approve", "delivery.pushed"))
async def publish_channel_delivery_card(org_id: str, channel_id: str, card_id: str, request: Request,
                                        body: _PublishDelivery | None = None):
    from src.web import app_deliveries
    root = _pkg()._root(org_id)

    def publish(service, actor):
        try:
            return app_deliveries.publish(root, service, actor, channel_id, card_id,
                                          confirmation=body.confirmation if body else None)
        except app_deliveries.LocalMergeOwnerOnly as error:
            return _error(403, "delivery.owner_local_merge", str(error))

    result = await _delivery_call(request, org_id, channel_id, card_id, publish)
    return await _after_spec(request, org_id, channel_id, result)


# ── 测试结论（ADR-038 第 3 步第三部分）：大家看，所有者验收或退回开发 ──

class _VerdictSendBack(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(default="", max_length=1000)


async def _verdict_call(request: Request, org_id: str, channel_id: str, verdict_id: str, action):
    if not _VERDICT.fullmatch(verdict_id):
        return _error(404, "not_found", "没有这份测试结论")
    return await _spec_call(request, org_id, channel_id, "spc_" + "0" * 32, action)


@router.get(_ORG + "/channels/{channel_id}/verdicts/{verdict_id}", member=member_auth.ALLOW_VERDICT)
async def channel_verdict(org_id: str, channel_id: str, verdict_id: str, request: Request):
    from src.web import app_verdicts
    root = _pkg()._root(org_id)
    return _spec_shown(await _verdict_call(request, org_id, channel_id, verdict_id, lambda service, actor:
                                           app_verdicts.view(root, service, actor, channel_id, verdict_id)))


@router.post(_ORG + "/channels/{channel_id}/verdicts/{verdict_id}/accept", member=member_auth.ALLOW_VERDICT,
             route_class_override=_admin("roles.approve", "delivery.accepted"))
async def accept_channel_verdict(org_id: str, channel_id: str, verdict_id: str, request: Request):
    from src.web import app_verdicts
    root = _pkg()._root(org_id)
    result = await _verdict_call(request, org_id, channel_id, verdict_id, lambda service, actor:
                                 app_verdicts.accept(root, service, actor, channel_id, verdict_id))
    return await _after_spec(request, org_id, channel_id, result)


@router.post(_ORG + "/channels/{channel_id}/verdicts/{verdict_id}/send-back", member=member_auth.ALLOW_VERDICT,
             route_class_override=_admin("roles.approve", "delivery.rejected"))
async def send_back_channel_verdict(org_id: str, channel_id: str, verdict_id: str, body: _VerdictSendBack,
                                    request: Request):
    from src.web import app_verdicts
    root = _pkg()._root(org_id)
    result = await _verdict_call(request, org_id, channel_id, verdict_id, lambda service, actor:
                                 app_verdicts.send_back(root, service, actor, channel_id, verdict_id, body.note))
    return await _after_spec(request, org_id, channel_id, result)


# ── 结构化研讨（ADR-038 第 6 步）：所有者和成员都能发起；所有者和发起的成员能停止、拍板、退回 ──

_DISCUSSION = re.compile(r"dsc_[a-f0-9]{32}")


class _DiscussionStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    threadId: str = Field(default="", max_length=64)
    question: str = Field(min_length=1, max_length=1000)
    authors: List[str] = Field(min_length=2, max_length=3)
    critic: str = Field(min_length=1, max_length=64)
    summarizer: str = Field(min_length=1, max_length=64)
    rounds: int = Field(default=1, ge=1, le=2)


class _DiscussionDecide(BaseModel):
    model_config = ConfigDict(extra="forbid")
    option: int = Field(ge=1, le=5)
    note: str = Field(default="", max_length=1000)


class _DiscussionSendBack(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(min_length=1, max_length=1000)


async def _discussion_call(request: Request, org_id: str, channel_id: str, discussion_id: str, action):
    if discussion_id and not _DISCUSSION.fullmatch(discussion_id):
        return _error(404, "not_found", "没有这次研讨")

    def guarded(service, actor):
        try:
            return action(service, actor)
        except ValueError as error:
            return _error(409, "discussion.conflict", str(error))
    result = await _team_call(request, org_id, guarded, channel_id=channel_id)
    if result is None:
        return _error(404, "not_found", "没有这次研讨")
    return result


@router.get(_ORG + "/channels/{channel_id}/discussion-plan", member=member_auth.ALLOW_TEAM_CHANNEL)
async def channel_discussion_plan(org_id: str, channel_id: str, request: Request):
    from src.web import app_discussions
    root = _pkg()._root(org_id)
    return _spec_shown(await _discussion_call(request, org_id, channel_id, "", lambda service, actor:
                                              app_discussions.plan(root, service, actor, channel_id)))


@router.post(_ORG + "/channels/{channel_id}/discussions", status_code=201, member=member_auth.ALLOW_TEAM_CHANNEL)
async def start_channel_discussion(org_id: str, channel_id: str, body: _DiscussionStart, request: Request):
    from src.web import app_discussions
    root = _pkg()._root(org_id)
    result = await _discussion_call(request, org_id, channel_id, "", lambda service, actor: app_discussions.start(
        root, service, actor, channel_id, thread=body.threadId.strip(), question=body.question,
        authors=body.authors, critic=body.critic, summarizer=body.summarizer, rounds=body.rounds))
    if not isinstance(result, dict):
        return result
    try:
        await _pkg()._dispatch_ready(root)
        await app_discussions.begin(root, result["id"])
    except Exception:  # noqa: BLE001 —— 研讨卡已经贴出；叫作者失败在卡片和话题里说明
        logging.getLogger(__name__).warning("研讨发起后叫作者失败", exc_info=True)
    return JSONResponse(result, status_code=201, headers={"Cache-Control": "no-store"})


@router.get(_ORG + "/channels/{channel_id}/discussions/{discussion_id}", member=member_auth.ALLOW_DISCUSSION)
async def channel_discussion(org_id: str, channel_id: str, discussion_id: str, request: Request):
    from src.web import app_discussions
    root = _pkg()._root(org_id)
    return _spec_shown(await _discussion_call(request, org_id, channel_id, discussion_id, lambda service, actor:
                                              app_discussions.view(root, service, actor, channel_id, discussion_id)))


@router.post(_ORG + "/channels/{channel_id}/discussions/{discussion_id}/stop", member=member_auth.ALLOW_DISCUSSION)
async def stop_channel_discussion(org_id: str, channel_id: str, discussion_id: str, request: Request):
    from src.web import app_discussions
    root = _pkg()._root(org_id)
    return _spec_shown(await _discussion_call(request, org_id, channel_id, discussion_id, lambda service, actor:
                                              app_discussions.stop(root, service, actor, channel_id, discussion_id)))


@router.post(_ORG + "/channels/{channel_id}/discussions/{discussion_id}/decide", member=member_auth.ALLOW_DISCUSSION)
async def decide_channel_discussion(org_id: str, channel_id: str, discussion_id: str, body: _DiscussionDecide,
                                    request: Request):
    from src.web import app_discussions
    root = _pkg()._root(org_id)
    result = await _discussion_call(request, org_id, channel_id, discussion_id, lambda service, actor:
                                    app_discussions.decide(root, service, actor, channel_id, discussion_id,
                                                           body.option, body.note))
    return await _after_spec(request, org_id, channel_id, result)


@router.post(_ORG + "/channels/{channel_id}/discussions/{discussion_id}/send-back",
             member=member_auth.ALLOW_DISCUSSION)
async def send_back_channel_discussion(org_id: str, channel_id: str, discussion_id: str, body: _DiscussionSendBack,
                                       request: Request):
    from src.web import app_discussions
    root = _pkg()._root(org_id)
    result = await _discussion_call(request, org_id, channel_id, discussion_id, lambda service, actor:
                                    app_discussions.send_back(root, service, actor, channel_id, discussion_id,
                                                              body.note))
    if not isinstance(result, dict):
        return result
    try:
        await _pkg()._dispatch_ready(root)
        await app_discussions.redo_memo(root, discussion_id)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning("退回备忘后请汇总人重写失败", exc_info=True)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})
