"""团队背景提议、后台任务输出、任务草案、Mission 决定/交付/参与与任务看板路由。"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Dict, Literal, Optional
from fastapi import Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from src.web import app_issue_chat
from src.web import app_views as views
from src.web import app_board, app_channels, app_prefs, app_staff, member_auth
from src.workflow.members.channel_threads import ThreadArchived
from src.workflow.members.mission_runs import ACT  # 拍板人三类（ADR-038 第 7 步）
from ._common import (
    _NOT_MEMBER,
    _ORG,
    _error,
    _issue_chat_call,
    _mission_people,
    _pkg,
    _sidebar,
    _staff_of,
    _who,
    _wiki_for,
)

router = member_auth.MemberAPIRouter()


# ── 提议：agent 提改团队背景，所有者采纳才生效（主人 2026-11-24 定）────────────────

async def _proposal_call(org_id: str, request: Request, action, *, decide: bool = False):
    from src.web import app_proposals
    from src.workflow.members.context_proposals import ProposalError
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", "加入这个家以后才能看提议")
    if decide and (not who.is_owner or not app_staff.owner_proof(request)):
        return _error(403, "forbidden", "团队背景的提议只有所有者能决定")
    try:
        result = await asyncio.to_thread(action, root, who, app_proposals)
    except ProposalError as error:
        return _error(error.status, error.code, str(error))
    except OSError:
        return _error(503, "unavailable", "提议记录暂时读不出来")
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get(_ORG + "/proposals", member=member_auth.ALLOW)
async def list_proposals(org_id: str, request: Request, ids: str = Query(default="", max_length=4000)):
    wanted = [item for item in ids.split(",") if item] if ids else None
    return await _proposal_call(org_id, request, lambda root, who, views_: {
        "proposals": views_.listing(root, who, wanted)})


class _ProposalText(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: Optional[str] = Field(default=None, max_length=4000)


@router.post(_ORG + "/proposals/{proposal_id}/accept")
async def accept_proposal(org_id: str, proposal_id: str, request: Request, body: _ProposalText | None = None):
    from src.workflow.members.context_proposals import ContextProposals
    text = (body or _ProposalText()).text
    return await _proposal_call(org_id, request, lambda root, who, views_: views_.one(
        root, who, ContextProposals(root).accept(proposal_id, who.id, text)), decide=True)


@router.post(_ORG + "/proposals/{proposal_id}/refuse")
async def refuse_proposal(org_id: str, proposal_id: str, request: Request):
    from src.workflow.members.context_proposals import ContextProposals
    return await _proposal_call(org_id, request, lambda root, who, views_: views_.one(
        root, who, ContextProposals(root).refuse(proposal_id, who.id)), decide=True)


@router.post(_ORG + "/proposals/{proposal_id}/ask", member=member_auth.ALLOW)
async def ask_about_proposal(org_id: str, proposal_id: str, request: Request):
    """发起的成员请所有者看看。所有者的提议列表本来就列着每一条待决定的，这里记下时间，界面据此显示「已请所有者看」。"""
    from src.workflow.members.context_proposals import ContextProposals, ProposalError

    def ask(root, who, views_):
        if who.is_owner:
            raise ProposalError("proposal.yours", "你就是决定的人，直接采纳或拒绝")
        return views_.one(root, who, ContextProposals(root).ask(proposal_id, who.id))
    return await _proposal_call(org_id, request, ask)


# ── 后台任务已保存的输出 ──────────────────────────────────────────────────────

_TASK_OUTPUT_STATUS = {
    "queued": "queued", "running": "running", "done": "done", "failed": "failed",
    "cancelled": "canceled", "interrupted": "interrupted",
    # 暂停和阻塞都没有继续执行；界面的输出合同没有这两个更细的状态。
    "paused": "interrupted", "blocked": "interrupted",
}


@router.get(_ORG + "/tasks/{task_id}/output")
async def saved_task_output(org_id: str, task_id: str, request: Request, tail: int = Query(100, ge=1, le=200)):
    """主人可以读任务台账保留的进度尾部；成员私聊只显示交付结果。"""
    from src.workflow.tasks.tasks import MAX_SCAN_RECORD_BYTES, TaskLedger

    root = _pkg()._root(org_id)
    if not member_auth.principal(request, root).is_owner or not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "查看后台任务输出需要已认证的所有者")
    task = await asyncio.to_thread(TaskLedger(root).load, task_id, max_bytes=MAX_SCAN_RECORD_BYTES)
    if task is None:
        return _error(404, "task.not_found", "没有这个任务的已保存输出")
    status = _TASK_OUTPUT_STATUS.get(task.status) if isinstance(task.status, str) else None
    if status is None or not isinstance(task.log, list) or not all(isinstance(entry, str) for entry in task.log):
        return _error(409, "task.output_unavailable", "无法读取任务的已保存输出")
    lines = [line for entry in task.log for line in entry.splitlines()]
    return JSONResponse({"taskId": task.id, "status": status, "source": "saved",
                         "lines": lines[-tail:], "truncated": len(lines) > tail},
                        headers={"Cache-Control": "no-store"})


# ── 所有者的任务草案 ────────────────────────────────────────────────────────

_MissionStatusFilter = Literal["open", "closed", "waiting_you", "proposed", "active", "paused",
                               "awaiting_close", "done", "canceled"]


class _NewMissionDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    agentId: str = Field(min_length=1, max_length=128)
    goal: str = Field(min_length=1, max_length=2000)
    title: str | None = Field(None, max_length=120)
    threadId: str | None = Field(None, min_length=1, max_length=128)
    channelId: str | None = Field(None, min_length=1, max_length=128)
    folder: str | None = Field(None, max_length=1024)
    executor: str | None = Field(None, max_length=32)
    commandApproval: str | None = Field(None, max_length=32)


class _CloseMissionDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    outcome: Literal["done", "canceled"]
    saveToWiki: bool = False
    note: str | None = Field(None, max_length=2000)
    deleteBranch: bool = False


def _mission_progress(items=()):
    statuses = [item["status"] for item in items]
    return {"done": statuses.count("done") + statuses.count("dropped"), "total": len(statuses),
            "doing": statuses.count("doing"), "waiting": statuses.count("waiting_you")}


def _mission_view(drafts, row, *, plan=None, running=0, pending=None, role="owner", asked=False, wiki_page=None):
    """plan：最新一版计划（{"version", "items"}，没有就 None）；running：正在做的步数；
    pending：还在等人的决定和交付（{decisions, provisional, deliveries}）。"""
    pending = pending or {}
    channels = drafts.channels
    status = row["current_status"]
    items = plan["items"] if plan else []
    started = row["started_at"] is not None
    return {
        "id": row["id"], "threadId": row["thread_id"], "channelId": row["channel_id"],
        "agentId": views.member_agent_id(channels.registry.root, row["staff_id"]),
        "ownerId": channels.history.person_id(row["owner"]),
        "title": row["title"], "goal": row["goal"], "status": status,
        "executor": "agent", "findings": [], "openQuestion": None,
        "repoDir": "", "resumeTasks": bool(row["resume_tasks"]), "commandApproval": "always",
        "plan": {"version": plan["version"] if plan else 0, **_mission_progress(items),
                 "items": [{"id": item["id"], "title": item["title"], "status": item["status"]} for item in items]},
        "pending": {"decisions": pending.get("decisions", 0), "provisional": pending.get("provisional", 0),
                    "reviews": 0, "suggestions": pending.get("suggestions", 0),
                    "joinRequests": pending.get("joinRequests", 0), "commands": 0,
                    "deliveries": pending.get("deliveries", 0)},
        "joinRequested": asked, "runningTasks": running, "machine": None, "needsComputer": False,
        # 拍板人（所有者、设目标的成员、「决定」成员）能开始、暂停、拍板、验收；收尾和取消是所有者和设目标的人，
        # 管拍板人只有所有者（主人 2026-11-23 定，2026-12-10 并进话题）。旧版界面不认识 setter：role 照旧给 decide
        "role": "decide" if role == "setter" else role, "setBy": role == "setter" or None,
        "canAct": role in ("owner", "setter", "decide") and status not in ("done", "canceled"),
        "canManage": role == "owner" and started, "canClose": role in ("owner", "setter") and started,
        "createdAt": row["created"],
        "canCancelDraft": role in ("owner", "setter") and status == "proposed",
        "startedAt": row["started_at"], "pausedAt": row["paused_at"] if status == "paused" else None,
        "closedAt": row["closed_at"], "closeReason": row["note"],
        "wikiPageId": wiki_page,
    }


def _mission_full(drafts, actor, mission_id):
    """一个 Mission 的完整视图：带最新计划和正在做的步数。"""
    from src.web import app_missions
    from src.workflow.members.mission_runs import MissionRuns
    from src.workflow.members.mission_runs import MissionCards, MissionPeople
    runs = MissionRuns(drafts)
    people = MissionPeople(runs)
    _, role, asked = people.visible(actor, mission_id)
    row, plans, steps = runs.details(actor, mission_id)
    return _mission_view(drafts, row, plan=plans[0] if plans else None,
                         running=app_missions.running(drafts.channels.registry.root, mission_id, steps),
                         pending={**MissionCards(runs).counts(mission_id), **people.counts(actor, mission_id)},
                         role=role, asked=asked, wiki_page=MissionCards(runs).wiki_page_of(mission_id))


async def _mission_request(org_id, request, action, *, status=200, members=False):
    """members：成员会话也能进（处理函数里按他在这个 Mission 里的身份核对）。所有者照旧要所有者证明。"""
    from src.workflow.members.mission_drafts import AgentUnavailable, DraftClosed, DraftConflict, MissionDrafts
    from src.workflow.members.mission_runs import BadOption, Gone, WrongStatus
    from src.workflow.members.registry import Damaged, Missing, Refused

    root = _pkg()._root(org_id)
    actor = member_auth.principal(request, root)
    if actor.is_owner and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "访问任务草案需要已认证的所有者")
    if not actor.is_owner and not (members and actor.is_member):
        return _error(403, "owner_proof_required", "访问任务草案需要已认证的所有者")
    try:
        value = await asyncio.to_thread(lambda: action(MissionDrafts(app_channels.channels(root)), actor))
    except (Missing, LookupError):
        return _error(404, "mission.not_found", "没有这个任务草案或团队频道线程")
    except Refused as error:
        return _error(403, "forbidden", str(error) or "没有访问任务草案的权限")
    except Gone as error:
        return _error(410, "mission.gone", str(error))
    except DraftConflict as error:
        return _error(409, "mission.thread_in_use", str(error))
    except DraftClosed as error:
        return _error(409, "mission.closed", str(error))
    except AgentUnavailable as error:
        return _error(409, "mission.agent_unavailable", str(error))
    except WrongStatus as error:
        return _error(409, "mission.wrong_status", str(error))
    except BadOption as error:
        return _error(400, "mission.invalid_option", str(error))
    except ThreadArchived as error:
        return _error(409, "thread.archived", str(error))
    except (Damaged, OSError, ValueError):
        return _error(409, "mission.unavailable", "读取或保存任务草案失败")
    return value if isinstance(value, Response) else JSONResponse(value, status_code=status,
                                                                  headers={"Cache-Control": "no-store"})


@router.get(_ORG + "/missions", member=member_auth.ALLOW)
async def list_mission_drafts(
    org_id: str, request: Request, status: _MissionStatusFilter = "open", q: str = Query("", max_length=200),
    channelId: str | None = Query(None, max_length=128), agentId: str | None = Query(None, max_length=128),
    limit: int = Query(50, ge=1, le=100),
):
    if not views.owner_connection():
        # 保留无令牌开发实例启动时的空列表，不读任务草案或实际计数。
        _pkg()._root(org_id)
        return {"missions": [], "counts": {"active": 0, "waitingYou": 0, "closed": 0}}

    def read(drafts, actor):
        staff_id = None if agentId is None else _staff_of(drafts.channels.registry.root, agentId) or ""
        rows, counts = drafts.listing(actor, channel_id=channelId, staff_id=staff_id, query=q.strip(), limit=limit,
                                      status=status)
        from src.web import app_missions
        from src.workflow.members.mission_runs import MissionRuns
        from src.workflow.members.mission_runs import MissionCards, MissionPeople
        runs = MissionRuns(drafts)
        extra = runs.latest([row["id"] for row in rows])
        cards, people = MissionCards(runs), MissionPeople(runs)
        root = drafts.channels.registry.root
        shown = []
        for row in rows:
            _, role, asked = people.visible(actor, row["id"])
            shown.append(_mission_view(drafts, row, plan=extra[row["id"]]["plan"],
                                       running=app_missions.running(root, row["id"], extra[row["id"]]["steps"]),
                                       pending={**cards.counts(row["id"]), **people.counts(actor, row["id"])},
                                       role=role, asked=asked))
        return {"missions": shown, "counts": counts}

    return await _mission_request(org_id, request, members=True, action=read)


@router.post(_ORG + "/missions", status_code=201, member=member_auth.ALLOW)
async def create_mission_draft(org_id: str, body: _NewMissionDraft, request: Request):
    """给话题设目标（ADR-038 第 7 步：所有者和成员都能设；成员要在这个频道里能叫这个 agent）。"""
    def create(drafts, actor):
        root = drafts.channels.registry.root
        if body.threadId is None:
            return _error(400, "mission.thread_required", "请在已有团队频道线程里新建任务草案")
        if body.channelId is not None:
            return _error(400, "mission.invalid_location", "有线程时由服务端确定所属频道")
        if (body.folder is not None or body.executor not in (None, "agent")
                or body.commandApproval not in (None, "always")):
            return _error(400, "mission.unsupported", "任务草案仅记录原生专员，不配置工作目录或自动批准")
        goal = body.goal.strip()
        title = " ".join(goal.split())[:120] if body.title is None else body.title.strip()
        if not goal or not title:
            return _error(400, "mission.invalid_text", "任务目标和标题不能为空")
        if body.agentId == views.main_agent_id(root):
            return _error(400, "mission.unsupported", "请选择一位已登记的原生专员")
        staff_id = _staff_of(root, body.agentId)
        if staff_id is None:
            return _error(404, "mission.agent_not_found", "没有这个专员")
        if actor.is_member:
            _member_may_set(drafts, actor, body.threadId, staff_id)
        return _mission_view(drafts, drafts.create(actor, body.threadId, staff_id, title, goal),
                             role="setter" if actor.is_member else "owner")

    return await _mission_request(org_id, request, create, status=201, members=True)


def _member_may_set(drafts, actor, thread_id, staff_id):
    """成员设目标：话题所在频道里他能叫这个 agent 办事（频道权限、办事级别；所有者个人订阅、写代码的叫不动）。"""
    from src.web import app_channel_agents
    from src.workflow.members.registry import Missing
    with drafts.channels.history.database() as conn:
        root_message = drafts.channels.history.find_by_id(conn, thread_id) if conn is not None else None
    if root_message is None or root_message["thread"] is not None:
        raise Missing("没有这个话题")
    try:
        app_channel_agents.check_can_call(drafts.channels.registry.root, drafts.channels, actor,
                                          root_message["channel"], staff_id)
    except ValueError as error:
        from src.workflow.members.mission_drafts import AgentUnavailable
        raise AgentUnavailable(str(error)) from error


@router.get(_ORG + "/missions/eligible-agents", member=member_auth.ALLOW)
async def mission_eligible_agents(org_id: str, request: Request):
    """能负责推进话题目标的 agent：原生 agent 或 Harness Hub 的团队 agent，能在频道里办事、岗位不写代码
    （ADR-038 第 7 步）。写代码的、个人 Codex 标为 no_computer；暂停、停用的，以及成员用不了的标为 exec_off。"""
    def read(drafts, actor):
        from src.scheduling.staff_runner import get_staff_service
        from src.web import app_members
        from src.workflow.members.mission_drafts import check_goal_agent
        root = drafts.channels.registry.root
        joinable = app_channels.channel_agents(root)            # 按专员 id（也就是 handle）
        service = get_staff_service(root)
        rows = []
        for agent in views.agents(root):
            staff_id = _staff_of(root, agent["id"])
            if staff_id is None or agent["id"] == views.main_agent_id(root):
                continue
            reason = None
            try:
                member, role = service.assignment({"member": staff_id, "prompt": "x"})
                try:
                    check_goal_agent(member, role)
                except ValueError:
                    reason = "no_computer"
                else:
                    service.executable(role)
                    entry = joinable.get(staff_id, {})
                    if not entry.get("joinable") or (actor.is_member and (
                            entry.get("localSubscription")
                            or app_members.usable_level(root, staff_id, actor) == "none")):
                        reason = "exec_off"
            except ValueError:
                reason = "exec_off"
            rows.append({"agentId": agent["id"], "handle": agent["handle"], "name": agent["name"],
                         "eligible": reason is None, "reason": reason, "canManage": False, "machine": None,
                         "ready": reason is None, "executors": ["agent"] if reason is None else [],
                         "defaultExecutor": "agent" if reason is None else None, "codexTooOld": False,
                         "commandApproval": "always"})
        return {"agents": rows}

    return await _mission_request(org_id, request, read, members=True)


@router.get(_ORG + "/missions/{mission_id}", member=member_auth.ALLOW)
async def get_mission_draft(org_id: str, mission_id: str, request: Request):
    return await _mission_request(org_id, request, members=True, action=lambda drafts, actor: _mission_full(drafts, actor, mission_id))


@router.post(_ORG + "/missions/{mission_id}/close", member=member_auth.ALLOW)
async def close_mission_draft(org_id: str, mission_id: str, body: _CloseMissionDraft, request: Request):
    """草案只能取消；开始以后可以标为完成或取消，正在做的那一步一起停下。不生成 Wiki 总结、不删分支。"""
    stop: Dict[str, Any] = {}

    def close(drafts, actor):
        from src.workflow.members.mission_runs import MissionRuns
        if body.saveToWiki or body.deleteBranch:
            return _error(409, "mission.unsupported", "收尾时暂不生成 Wiki 总结；Mission 没有自己的分支")
        note = (body.note or "").strip() or None
        if drafts.get(actor, mission_id)["started_at"] is None:
            if body.outcome != "canceled":
                return _error(409, "mission.unsupported", "还没开始的草案只能取消")
            return _mission_view(drafts, drafts.cancel(actor, mission_id, note))
        _, stop["task"] = MissionRuns(drafts).close(actor, mission_id, body.outcome, note)
        return _mission_full(drafts, actor, mission_id)

    response = await _mission_request(org_id, request, close, members=True)
    if stop.get("task"):
        await _stop_mission_step(_pkg()._root(org_id), stop["task"])
    return response


async def _stop_mission_step(root: str, task_id: str) -> bool:
    try:
        return bool(app_staff.stop(root, task_id))
    except (ValueError, OSError, LookupError):
        logging.getLogger(__name__).warning("Mission 正在做的一步没能停下", exc_info=True)
        return False


async def _mission_chat_ready(root: str) -> None:
    """派活用主要聊天的会话当发起身份；还没打开过就先登记。登记不上时由派活那一步如实暂停。"""
    try:
        await _pkg()._dispatch_ready(root)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).info("主要聊天没能登记", exc_info=True)


async def _mission_dispatched(org_id, request, response, claimed):
    """登记好的一步在事件循环线程里派出，再读一次给界面（派不出去时 Mission 已暂停）。"""
    from src.web import app_missions
    if not claimed.get("task") or response.status_code >= 300:
        return response
    root = _pkg()._root(org_id)
    await _mission_chat_ready(root)
    await app_missions.dispatch(root, claimed["mission"], claimed["task"], claimed["trigger"])
    return await _mission_request(org_id, request, members=True,
                                  action=lambda drafts, actor: _mission_full(drafts, actor, claimed["mission"]))


def _may_drive(drafts, actor, row):
    """成员的这一下会让 agent 接着干活：他要在这个频道里有叫 agent 办事的权限，也要能用这个 agent。"""
    from src.web import app_members
    from src.workflow.members.registry import Refused
    if not actor.is_member:
        return
    if (not drafts.channels.can_call_agents(actor, row["channel_id"])
            or app_members.usable_level(drafts.channels.registry.root, row["staff_id"], actor) == "none"):
        raise Refused("你不能让这个 agent 办事")


@router.post(_ORG + "/missions/{mission_id}/start", member=member_auth.ALLOW)
async def start_mission(org_id: str, mission_id: str, request: Request):
    """开始：绑定的 agent 在话题里一步接一步做（主人 2026-11-23 定）。"""
    claimed: Dict[str, Any] = {}

    def start(drafts, actor):
        from src.web import app_missions
        from src.workflow.members.mission_runs import MissionRuns
        row = drafts.get(actor, mission_id)
        if _mission_people(drafts).visible(actor, mission_id)[1] not in ACT:
            return _error(403, "forbidden", "你没有推进这个话题目标的权限")
        _may_drive(drafts, actor, row)
        try:
            app_missions.check_startable(drafts.channels.registry.root, row, MissionRuns(drafts).setter(mission_id))
        except ValueError as error:
            return _error(409, "mission.agent_unavailable", str(error))
        _, task_id = MissionRuns(drafts).start(actor, mission_id)
        claimed.update(mission=mission_id, task=task_id, trigger="start")
        return _mission_full(drafts, actor, mission_id)

    return await _mission_dispatched(org_id, request, await _mission_request(org_id, request, members=True, action=start), claimed)


@router.post(_ORG + "/missions/{mission_id}/pause", member=member_auth.ALLOW)
async def pause_mission(org_id: str, mission_id: str, request: Request):
    """暂停：不再派下一步；正在做的这一步做完为止（要立刻停下用「停止」）。"""
    def pause(drafts, actor):
        from src.workflow.members.mission_runs import MissionRuns
        MissionRuns(drafts).pause(actor, mission_id)
        return _mission_full(drafts, actor, mission_id)

    return await _mission_request(org_id, request, members=True, action=pause)


@router.post(_ORG + "/missions/{mission_id}/resume", member=member_auth.ALLOW)
async def resume_mission(org_id: str, mission_id: str, request: Request):
    """继续：重新计步，接着做下一步。"""
    claimed: Dict[str, Any] = {}

    def resume(drafts, actor):
        from src.web import app_missions
        from src.workflow.members.mission_runs import MissionRuns
        row = drafts.get(actor, mission_id)
        if _mission_people(drafts).visible(actor, mission_id)[1] not in ACT:
            return _error(403, "forbidden", "你没有推进这个话题目标的权限")
        _may_drive(drafts, actor, row)
        try:
            app_missions.check_startable(drafts.channels.registry.root, row, MissionRuns(drafts).setter(mission_id))
        except ValueError as error:
            return _error(409, "mission.agent_unavailable", str(error))
        _, task_id = MissionRuns(drafts).resume(actor, mission_id)
        if task_id:
            claimed.update(mission=mission_id, task=task_id, trigger="resume")
        return _mission_full(drafts, actor, mission_id)

    return await _mission_dispatched(org_id, request, await _mission_request(org_id, request, members=True, action=resume), claimed)


@router.post(_ORG + "/missions/{mission_id}/stop", member=member_auth.ALLOW)
async def stop_mission(org_id: str, mission_id: str, request: Request):
    """停止：暂停，并停下正在做的那一步。"""
    stop: Dict[str, Any] = {}

    def halt(drafts, actor):
        from src.workflow.members.mission_runs import MissionRuns
        _, stop["task"] = MissionRuns(drafts).stop(actor, mission_id)
        return None

    response = await _mission_request(org_id, request, members=True, action=halt)
    if response.status_code >= 300:
        return response
    canceled = 1 if stop.get("task") and await _stop_mission_step(_pkg()._root(org_id), stop["task"]) else 0
    view = await _mission_request(org_id, request, members=True, action=lambda drafts, actor: _mission_full(drafts, actor, mission_id))
    if view.status_code >= 300:
        return view
    return JSONResponse({**json.loads(view.body), "canceledTasks": canceled}, headers={"Cache-Control": "no-store"})


class _MissionPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    resumeTasks: bool


@router.patch(_ORG + "/missions/{mission_id}", member=member_auth.ALLOW)
async def patch_mission(org_id: str, mission_id: str, body: _MissionPatch, request: Request):
    """「恢复后自动接着做」：服务重启打断了一步时，开着就重新做这一步，关着就暂停等所有者。"""
    def patch(drafts, actor):
        from src.workflow.members.mission_runs import MissionRuns
        MissionRuns(drafts).set_resume_tasks(actor, mission_id, body.resumeTasks)
        return _mission_full(drafts, actor, mission_id)

    return await _mission_request(org_id, request, patch, members=True)


class _MissionMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: str = Field(min_length=1, max_length=8000)
    clientId: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._-]{1,120}$")


@router.post(_ORG + "/missions/{mission_id}/messages", member=member_auth.ALLOW)
async def mission_message(org_id: str, mission_id: str, body: _MissionMessage, request: Request):
    """拍板人在目标话题里说一句（成员要能叫这个 agent）。进行中、没有正在做的一步时，agent 马上读到并接着做（delivered）；
    否则下一步开始时读到。"""
    claimed: Dict[str, Any] = {}
    text = body.text.strip()
    if not text:
        return _error(400, "mission.invalid_text", "消息不能为空")

    def send(drafts, actor):
        from src.workflow.members.mission_runs import MissionRuns
        runs = MissionRuns(drafts)
        _may_drive(drafts, actor, drafts.get(actor, mission_id))
        message_id, task_id, delivered = runs.post_reply(actor, mission_id, text, body.clientId)
        if task_id:
            claimed.update(task=task_id, message=message_id, runs=runs)
        return {"delivered": delivered is not None, **({"taskId": delivered} if delivered else {})}

    response = await _mission_request(org_id, request, send, members=True)
    if response.status_code >= 300 or not claimed:
        return response
    from src.web import app_missions
    root = _pkg()._root(org_id)
    await _mission_chat_ready(root)
    sent = await app_missions.dispatch(root, mission_id, claimed["task"], "message")
    if sent and body.clientId:
        try:
            await asyncio.to_thread(claimed["runs"].mark_reply_delivered, claimed["message"], claimed["task"])
        except (OSError, ValueError):
            logging.getLogger(__name__).warning("任务回复已派发，回执暂时无法更新", exc_info=True)
    return JSONResponse({"delivered": sent, **({"taskId": claimed["task"]} if sent else {})},
                        headers={"Cache-Control": "no-store"})


# ── Mission 的决定和交付（主人 2026-11-23 定）：agent 在一步里提出，人在话题里拍板、验收 ──

def _mission_cards(drafts):
    from src.workflow.members.mission_runs import MissionCards, MissionRuns
    return MissionCards(MissionRuns(drafts))


async def _mission_proceed(org_id, mission_id, proceed):
    """拍板或提出修改以后：能接着做就派下一步（在事件循环线程里）。"""
    from src.web import app_missions
    if not proceed:
        return
    root = _pkg()._root(org_id)
    await _mission_chat_ready(root)
    await app_missions.proceed(root, mission_id, proceed)


@router.get(_ORG + "/missions/{mission_id}/decisions", member=member_auth.ALLOW)
async def mission_decisions(org_id: str, mission_id: str, request: Request):
    return await _mission_request(org_id, request, members=True, action=lambda drafts, actor: {
        "decisions": _mission_cards(drafts).decisions(actor, mission_id)})


class _MissionOption(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    option: str = Field(min_length=1, max_length=120)


@router.post(_ORG + "/missions/{mission_id}/decisions/approve-provisional", member=member_auth.ALLOW)
async def approve_mission_provisional(org_id: str, mission_id: str, request: Request):
    """agent 按建议先做了的决定：一次全部确认。"""
    return await _mission_request(org_id, request, members=True, action=lambda drafts, actor: {
        "decisions": _mission_cards(drafts).approve_provisional(actor, mission_id)})


@router.post(_ORG + "/missions/{mission_id}/decisions/{decision_id}/choose", member=member_auth.ALLOW)
async def choose_mission_decision(org_id: str, mission_id: str, decision_id: str, body: _MissionOption,
                                  request: Request):
    """拍板。阻塞的问题都有了答案、没有在做的一步时，agent 接着做。"""
    proceed: Dict[str, Any] = {}

    def choose(drafts, actor):
        _may_drive(drafts, actor, drafts.get(actor, mission_id))
        view, go = _mission_cards(drafts).choose(actor, mission_id, decision_id, body.option)
        if go:
            proceed["trigger"] = "decision"
        return view

    response = await _mission_request(org_id, request, members=True, action=choose)
    await _mission_proceed(org_id, mission_id, proceed.get("trigger"))
    return response


@router.post(_ORG + "/missions/{mission_id}/decisions/{decision_id}/opinion", member=member_auth.ALLOW)
async def mission_decision_opinion(org_id: str, mission_id: str, decision_id: str, body: _MissionOption,
                                   request: Request):
    """表态：只记下倾向，不拍板。"""
    return await _mission_request(org_id, request, members=True, action=lambda drafts, actor:
                                  _mission_cards(drafts).opinion(actor, mission_id, decision_id, body.option))


@router.get(_ORG + "/missions/{mission_id}/deliveries", member=member_auth.ALLOW)
async def mission_deliveries(org_id: str, mission_id: str, request: Request):
    return await _mission_request(org_id, request, members=True, action=lambda drafts, actor:
                                  _mission_cards(drafts).deliveries(actor, mission_id))


class _MissionCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    checked: bool


@router.put(_ORG + "/missions/{mission_id}/deliveries/{delivery_id}/checks/{item_id}", member=member_auth.ALLOW)
async def check_mission_delivery(org_id: str, mission_id: str, delivery_id: str, item_id: str, body: _MissionCheck,
                                 request: Request):
    return await _mission_request(org_id, request, members=True, action=lambda drafts, actor:
                                  _mission_cards(drafts).check(actor, mission_id, delivery_id, item_id, body.checked))


def _mission_wiki_page(drafts, actor, mission_id, delivery, note, reader):
    """交付写成的 Wiki 页面：目标、交付说明、核对清单、验收意见。私有频道的只给频道里的人看。"""
    row = drafts.get(actor, mission_id)
    lines = [f"# {row['title']}", "", f"**目标**：{row['goal']}" if row.get("goal") else "", "", "## 交付", "",
             delivery["summary"], ""]
    if delivery["checklist"]:
        lines += ["## 核对清单", ""] + [f"- [{'x' if item['checkedBy'] else ' '}] {item['text']}"
                                       for item in delivery["checklist"]] + [""]
    if note:
        lines += [f"**验收意见**：{note}", ""]
    state = drafts.channels.registry.snapshot()
    channel = state["channels"].get(row["channel_id"]) or {}
    audience = None
    if channel.get("kind") != "public":
        people = [person for person in [reader.owner_id, *(channel.get("joined") or {})]
                  if person in reader.known_people]
        audience = {"mode": "people", "userIds": list(dict.fromkeys(people)) or [reader.owner_id]}
    return {"title": f"Mission：{row['title']}"[:120], "folder": "Mission", "tags": ["mission"],
            "body": "\n".join(lines).strip() + "\n", "audience": audience}


class _MissionAccept(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    saveToWiki: bool = False
    note: str | None = Field(None, max_length=2000)


@router.post(_ORG + "/missions/{mission_id}/deliveries/{delivery_id}/accept", member=member_auth.ALLOW)
async def accept_mission_delivery(org_id: str, mission_id: str, delivery_id: str, body: _MissionAccept,
                                  request: Request):
    """验收通过：Mission 完成。勾了「存到 Wiki」就把交付写成一页 Wiki（主人 2026-11-24 定：成员和 agent
    写的内容按资料处理，Wiki 可以开放）。私有频道里的 Mission，这页只给频道里的人看。"""
    from src.workflow.wiki import WikiError
    stop: Dict[str, Any] = {}

    def accept(drafts, actor):
        cards = _mission_cards(drafts)
        root = drafts.channels.registry.root
        wiki = None
        if body.saveToWiki:
            wiki = _wiki_for(root, actor)
            if not wiki.reader.can_write:
                return _error(403, "forbidden", "你没有编辑 Wiki 的权限：取消「存到 Wiki」再完成")
        note = (body.note or "").strip() or None
        delivery, _, stop["task"] = cards.conclude(actor, mission_id, delivery_id, "accepted", note)
        if wiki is not None and not cards.wiki_page_of(mission_id):
            try:
                page = wiki.create(_mission_wiki_page(drafts, actor, mission_id, delivery, note, wiki.reader))
                cards.mark_saved(delivery_id, page["id"])
            except (WikiError, OSError, ValueError) as error:
                return _error(409, "mission.wiki_failed", f"Mission 已经完成，但没能存到 Wiki：{error}")
        return _mission_full(drafts, actor, mission_id)

    response = await _mission_request(org_id, request, members=True, action=accept)
    if stop.get("task"):
        await _stop_mission_step(_pkg()._root(org_id), stop["task"])
    return response


class _MissionChanges(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    note: str = Field(min_length=1, max_length=2000)


@router.post(_ORG + "/missions/{mission_id}/deliveries/{delivery_id}/changes", member=member_auth.ALLOW)
async def request_mission_changes(org_id: str, mission_id: str, delivery_id: str, body: _MissionChanges,
                                  request: Request):
    """提出修改：Mission 回到进行中，agent 带着意见接着做。"""
    proceed: Dict[str, Any] = {}
    note = body.note.strip()
    if not note:
        return _error(400, "mission.delivery_note_required", "请写下要改什么")

    def changes(drafts, actor):
        _may_drive(drafts, actor, drafts.get(actor, mission_id))
        _, go, _ = _mission_cards(drafts).conclude(actor, mission_id, delivery_id, "changes_requested", note)
        if go:
            proceed["trigger"] = "changes"
        return None

    response = await _mission_request(org_id, request, members=True, action=changes)
    if response.status_code >= 300:
        return response
    await _mission_proceed(org_id, mission_id, proceed.get("trigger"))
    return await _mission_request(org_id, request, members=True, action=lambda drafts, actor: _mission_full(drafts, actor, mission_id))


def _grantable(drafts, mission_id, user_id, role):
    """给「决定」身份前：这个人要能在这个频道里叫这个 agent 办事（拍板会让 agent 接着干活）。"""
    from src.agents.principal import MEMBER, Principal
    from src.web import app_members
    from src.workflow.members.registry import Damaged, Missing, Refused
    if role != "decide":
        return None
    row = drafts.get(drafts_owner(drafts), mission_id)
    who = Principal(MEMBER, user_id, drafts.channels.registry.root)
    try:
        allowed = (drafts.channels.can_call_agents(who, row["channel_id"])
                   and app_members.usable_level(drafts.channels.registry.root, row["staff_id"], who) != "none")
    except (Missing, Refused, Damaged, ValueError):
        allowed = False
    if not allowed:
        return _error(409, "mission.cannot_decide", "这个人不能让这个 agent 办事，不能给他拍板权")
    return None


def drafts_owner(drafts):
    from src.agents.principal import OWNER, Principal
    return Principal(OWNER, drafts.channels.owner_id, drafts.channels.registry.root)


class _MissionParticipant(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    userId: str = Field(min_length=1, max_length=128)
    role: Literal["decide", "comment"]


class _MissionParticipantRole(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    role: Literal["decide", "comment"]


@router.post(_ORG + "/missions/{mission_id}/participants")
async def add_mission_participant(org_id: str, mission_id: str, body: _MissionParticipant, request: Request):
    def add(drafts, actor):
        refused = _grantable(drafts, mission_id, body.userId, body.role)
        return refused or _mission_people(drafts).set_participant(actor, mission_id, body.userId, body.role, create=True)

    return await _mission_request(org_id, request, add)


@router.patch(_ORG + "/missions/{mission_id}/participants/{user_id}")
async def set_mission_participant(org_id: str, mission_id: str, user_id: str, body: _MissionParticipantRole,
                                  request: Request):
    def change(drafts, actor):
        refused = _grantable(drafts, mission_id, user_id, body.role)
        return refused or _mission_people(drafts).set_participant(actor, mission_id, user_id, body.role, create=False)

    return await _mission_request(org_id, request, change)


@router.delete(_ORG + "/missions/{mission_id}/participants/{user_id}", status_code=204)
async def remove_mission_participant(org_id: str, mission_id: str, user_id: str, request: Request):
    def remove(drafts, actor):
        _mission_people(drafts).remove_participant(actor, mission_id, user_id)
        return Response(status_code=204)

    return await _mission_request(org_id, request, remove)


@router.get(_ORG + "/missions/{mission_id}/join-requests", member=member_auth.ALLOW)
async def mission_join_requests(org_id: str, mission_id: str, request: Request):
    """所有者看到全部待处理的；成员只看到自己的。"""
    return await _mission_request(org_id, request, members=True, action=lambda drafts, actor: {
        "requests": _mission_people(drafts).join_requests(actor, mission_id)})


@router.post(_ORG + "/missions/{mission_id}/join-requests", member=member_auth.ALLOW)
async def request_mission_join(org_id: str, mission_id: str, request: Request):
    return await _mission_request(org_id, request, members=True,
                                  action=lambda drafts, actor: _mission_people(drafts).request_join(actor, mission_id))


class _MissionJoinDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    role: Literal["decide", "comment"] | None = None


@router.post(_ORG + "/missions/{mission_id}/join-requests/{user_id}/{outcome}")
async def decide_mission_join(org_id: str, mission_id: str, user_id: str, outcome: Literal["accept", "decline"],
                              body: _MissionJoinDecision, request: Request):
    def decide(drafts, actor):
        role = body.role or "comment"
        refused = _grantable(drafts, mission_id, user_id, role) if outcome == "accept" else None
        return refused or _mission_people(drafts).decide_join(actor, mission_id, user_id, outcome, role)

    return await _mission_request(org_id, request, decide)


@router.post(_ORG + "/missions/{mission_id}/suggestions/{message_id}/{outcome}", member=member_auth.ALLOW)
async def decide_mission_suggestion(org_id: str, mission_id: str, message_id: str,
                                    outcome: Literal["accept", "decline"], request: Request):
    """有拍板权的人采纳或谢绝一条建议。采纳的交给 agent；进行中、没有在做的一步时马上接着做。"""
    proceed: Dict[str, Any] = {}

    def decide(drafts, actor):
        if outcome == "accept":
            _may_drive(drafts, actor, drafts.get(actor, mission_id))
        answer, go = _mission_people(drafts).decide_suggestion(actor, mission_id, message_id, outcome)
        if go:
            proceed["trigger"] = "suggestion"
        return answer

    response = await _mission_request(org_id, request, members=True, action=decide)
    await _mission_proceed(org_id, mission_id, proceed.get("trigger"))
    return response


# ── 写代码的 Mission 要用的设置：等连接电脑那条线（主人 2026-11-23 定），如实拒绝或回空 ──

def _no_computer():
    return _error(409, "mission.no_computer", "Mission 暂时只在这个家的服务上由原生 agent 做，不连电脑、不写代码")


class _MissionMachine(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    machineId: str = Field(min_length=1, max_length=128)
    repoDir: str | None = Field(None, max_length=1024)


@router.put(_ORG + "/missions/{mission_id}/machine")
async def set_mission_machine(org_id: str, mission_id: str, body: _MissionMachine, request: Request):
    return await _mission_request(org_id, request, lambda drafts, actor: (drafts.get(actor, mission_id), _no_computer())[1])


class _MissionExecutor(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    executor: Literal["claude", "codex", "agent"]


@router.put(_ORG + "/missions/{mission_id}/executor")
async def set_mission_executor(org_id: str, mission_id: str, body: _MissionExecutor, request: Request):
    """只有原生 agent 自己做（executor 固定是 agent）；选 Claude 或 Codex 要连电脑。"""
    def choose(drafts, actor):
        view = _mission_full(drafts, actor, mission_id)
        return view if body.executor == "agent" else _no_computer()

    return await _mission_request(org_id, request, choose)


@router.post(_ORG + "/missions/{mission_id}/worktree/retry")
async def retry_mission_worktree(org_id: str, mission_id: str, request: Request):
    return await _mission_request(org_id, request, lambda drafts, actor: (
        drafts.get(actor, mission_id), _error(409, "mission.no_worktree", "Mission 没有项目副本，不需要重新准备"))[1])


class _MissionCommandApproval(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    commandApproval: Literal["always", "low_risk_auto", "never"]


@router.put(_ORG + "/missions/{mission_id}/command-approval")
async def set_mission_command_approval(org_id: str, mission_id: str, body: _MissionCommandApproval, request: Request):
    """只有「每次都问」：Mission 里不新增免确认（确认门由内核决定）。"""
    def choose(drafts, actor):
        drafts.get(actor, mission_id)
        if body.commandApproval != "always":
            return _error(409, "mission.approval_fixed", "Mission 里需要确认的操作每次都问，不提供自动放行")
        return {"commandApproval": "always"}

    return await _mission_request(org_id, request, choose)


@router.delete(_ORG + "/missions/{mission_id}/command-rules/{rule_id}")
async def remove_mission_command_rule(org_id: str, mission_id: str, rule_id: str, request: Request):
    return await _mission_request(org_id, request, lambda drafts, actor: (
        drafts.get(actor, mission_id), _error(404, "mission.rule_not_found", "Mission 没有自动放行规则"))[1])


@router.get(_ORG + "/missions/{mission_id}/commands")
async def mission_commands(org_id: str, mission_id: str, request: Request):
    """原生 agent 在 Mission 里只用团队安全工具，不跑命令：没有命令卡，也没有放行规则。"""
    return await _mission_request(org_id, request, lambda drafts, actor: (
        drafts.get(actor, mission_id), {"commands": [], "rules": []})[1])


class _MissionCommandRetry(BaseModel):
    model_config = ConfigDict(extra="allow")


@router.post(_ORG + "/missions/{mission_id}/commands/retry")
async def retry_mission_command(org_id: str, mission_id: str, body: _MissionCommandRetry, request: Request):
    return await _mission_request(org_id, request, lambda drafts, actor: (
        drafts.get(actor, mission_id), _error(409, "mission.no_commands", "Mission 里不跑命令，没有可以重试的"))[1])


class _MissionCommandDecision(BaseModel):
    model_config = ConfigDict(extra="allow")


@router.post(_ORG + "/missions/{mission_id}/commands/{command_id}/decide")
async def decide_mission_command(org_id: str, mission_id: str, command_id: str, body: _MissionCommandDecision,
                                 request: Request):
    return await _mission_request(org_id, request, lambda drafts, actor: (
        drafts.get(actor, mission_id), _error(404, "mission.command_not_found", "没有这张命令卡"))[1])


@router.get(_ORG + "/missions/{mission_id}/reviews")
async def mission_reviews(org_id: str, mission_id: str, request: Request):
    """代码审查（PR）只来自写代码的 Mission：现在没有。"""
    return await _mission_request(org_id, request, lambda drafts, actor: (
        drafts.get(actor, mission_id), {"reviews": []})[1])


class _MissionReviewDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    note: str | None = Field(None, max_length=2000)


@router.post(_ORG + "/missions/{mission_id}/reviews/{review_id}/{outcome}")
async def decide_mission_review(org_id: str, mission_id: str, review_id: str, outcome: str,
                                body: _MissionReviewDecision, request: Request):
    return await _mission_request(org_id, request, lambda drafts, actor: (
        drafts.get(actor, mission_id), _error(404, "mission.review_not_found", "没有这项审查"))[1])


@router.get(_ORG + "/threads/{thread_id}/mission", member=member_auth.ALLOW)
async def thread_mission_draft(org_id: str, thread_id: str, request: Request):
    return await _mission_request(org_id, request, members=True, action=lambda drafts, actor: _mission_full(
        drafts, actor, drafts.get(actor, thread_id, by_thread=True)["id"]))


@router.get(_ORG + "/threads/{thread_id}/tasks", member=member_auth.ALLOW)
async def mission_draft_thread_tasks(org_id: str, thread_id: str, request: Request):
    def read(drafts, actor):
        from src.web import app_missions
        from src.workflow.members.mission_runs import MissionRuns
        mission_id = drafts.get(actor, thread_id, by_thread=True)["id"]
        row, _, steps = MissionRuns(drafts).details(actor, mission_id)
        # 这个 Mission 派过的每一步；话题里别的事（比如被 @ 的回答）不在这里
        return {"tasks": app_missions.thread_tasks(drafts.channels.registry.root, row, steps)}

    return await _mission_request(org_id, request, members=True, action=read)


@router.get(_ORG + "/missions/{mission_id}/files")
async def mission_draft_files(org_id: str, mission_id: str, request: Request):
    def read(drafts, actor):
        drafts.get(actor, mission_id)
        # 草案存于频道数据库，尚未创建隔离目录或任何 Mission 文件。
        return {"files": [], "editedOnMachine": []}

    return await _mission_request(org_id, request, read)


@router.get(_ORG + "/missions/{mission_id}/plan", member=member_auth.ALLOW)
async def mission_draft_plan(org_id: str, mission_id: str, request: Request):
    def read(drafts, actor):
        from src.workflow.members.mission_runs import MissionRuns
        row, plans, _ = MissionRuns(drafts).details(actor, mission_id)
        return {"missionId": row["id"], "current": plans[0] if plans else None, "history": plans[1:]}

    return await _mission_request(org_id, request, members=True, action=read)


@router.get(_ORG + "/missions/{mission_id}/summary", member=member_auth.ALLOW)
async def mission_draft_summary(org_id: str, mission_id: str, request: Request):
    def read(drafts, actor):
        from src.web import app_missions
        from src.workflow.members.mission_runs import MissionRuns
        from src.workflow.members.mission_runs import MissionCards
        runs = MissionRuns(drafts)
        row, plans, steps = runs.details(actor, mission_id)
        pending = MissionCards(runs).counts(mission_id)
        text = row["goal"]
        note = app_missions.pending_note(row) if row["current_status"] in ("paused", "awaiting_close") else None
        if row["current_status"] == "awaiting_close":
            note = app_missions.pending_note({"pause_reason": "planned_done"})
        return {"missionId": row["id"], "text": text + ("\n\n" + note if note else ""),
                "plan": _mission_progress(plans[0]["items"] if plans else ()),
                "running": app_missions.running(drafts.channels.registry.root, mission_id, steps),
                "pendingDecisions": pending["decisions"], "provisionalDecisions": pending["provisional"],
                "pendingReviews": 0}

    return await _mission_request(org_id, request, members=True, action=read)


@router.get(_ORG + "/missions/{mission_id}/brain")
async def mission_draft_brain(org_id: str, mission_id: str, request: Request):
    def read(drafts, actor):
        from src.llm import desktop_models, endpoints
        from src.llm.client import LLMConfig
        from src.llm.providers import DEFAULT_PROVIDER, chat_target, providers
        from src.memory.write_policy import redact_secret_like

        configured = desktop_models.assigned(drafts.assigned_model(actor, mission_id))
        with endpoints.LOCK:
            target = chat_target(configured)
            if target is not None:
                available, model = True, target[1]
            elif endpoints.is_endpoint_model(configured):
                available, model = False, None
            else:
                available = providers()[DEFAULT_PROVIDER].usable
                model = configured or LLMConfig().model
        display_model = redact_secret_like(model)[0][:160] if model else None
        return {"missionId": mission_id, "brain": None, "model": None,
                "effectiveBrain": "model", "effectiveModel": display_model,
                "options": [{"kind": "model", "available": available, "defaultModel": display_model,
                             "models": [{"value": display_model, "label": display_model}] if display_model else []}],
                "canSetBrain": False, "canSetModel": False}

    return await _mission_request(org_id, request, read)


@router.get(_ORG + "/missions/{mission_id}/participants", member=member_auth.ALLOW)
async def mission_draft_participants(org_id: str, mission_id: str, request: Request):
    return await _mission_request(org_id, request, members=True,
                                  action=lambda drafts, actor: _mission_people(drafts).participants(actor, mission_id))


@router.get(_ORG + "/missions/{mission_id}/settings")
async def mission_draft_settings(org_id: str, mission_id: str, request: Request):
    def read(drafts, actor):
        row = drafts.get(actor, mission_id)
        return {
            "missionId": row["id"],
            "rules": [],
            "stats": {"auto": 0, "asked": 0, "blocked": 0},
            "agentDefault": {
                "commandApproval": "always",
                "canSet": False,
                "ownerId": drafts.channels.history.person_id(row["owner"]),
            },
        }

    return await _mission_request(org_id, request, read)


def _issue_card(root, who, issue):
    issue_id = issue["id"]
    return {**issue, "conversation": app_issue_chat.IssueChat(root).cards(who, {issue_id}).get(issue_id)}


async def _board(org_id: str, request: Request, action, *, edit: bool = False, dispatch: bool = False,
                 card: bool = False):
    from src.workflow.board.store import BoardError, CriterionChanged, NotFound
    from src.workflow.members.registry import Damaged, Refused
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if edit and not app_board.can_edit(root, who):
        return _error(403, "forbidden", "你没有编辑看板的权限")
    try:
        if dispatch:
            await _pkg()._dispatch_ready(root)
            result = action(root, who)
        else:
            result = await asyncio.to_thread(action, root, who)
        if card:
            # Card details may carry task conversation summaries. Apply the same owner proof as chat.
            if not who.is_owner or app_staff.owner_proof(request):
                try:
                    result = await asyncio.to_thread(_issue_card, root, who, result)
                except (Damaged, OSError):
                    if not edit:
                        raise
                    # The board mutation has already completed. Retrying it cannot repair a failed summary read.
                    logging.getLogger(__name__).warning("看板已更新，本次响应省略任务对话摘要")
                    result.pop("conversation", None)
                    return JSONResponse(result, headers={"Cache-Control": "no-store"})
                if result["conversation"] is not None:
                    return JSONResponse(result, headers={"Cache-Control": "no-store"})
        return result
    except (NotFound, LookupError) as error:
        return _error(404, "not_found", str(error))
    except (Refused, PermissionError) as error:
        return _error(403, "forbidden", str(error))
    except CriterionChanged as error:
        return _error(409, "issue.criterion_changed", str(error))
    except (Damaged, OSError):
        return _error(409, "unavailable", "看板记录读写失败")
    except (BoardError, ValueError) as error:
        return _error(400, "invalid", str(error))


@router.get(_ORG + "/issues", member=member_auth.ALLOW)
async def list_issues(org_id: str, request: Request, q: str = "", projectId: str = ""):  # noqa: N803
    def listing(root, who):
        rows = app_board.listing(root, who, q=q, project_id=projectId)
        if not who.is_owner or app_staff.owner_proof(request):
            summaries = app_issue_chat.IssueChat(root).cards(who, {row["id"] for row in rows})
            for row in rows:
                row["conversation"] = summaries.get(row["id"])
            if summaries:
                return JSONResponse({"issues": rows}, headers={"Cache-Control": "no-store"})
        return {"issues": rows}
    return await _board(org_id, request, listing)


@router.get(_ORG + "/issues/by-number/{number}", member=member_auth.ALLOW)
async def issue_by_number(org_id: str, number: int, request: Request):
    return await _board(org_id, request, lambda root, who: app_board.get(root, who, number), card=True)


@router.post(_ORG + "/issues", member=member_auth.ALLOW)
async def create_issue(org_id: str, body: Dict[str, Any], request: Request):
    return await _board(org_id, request, lambda root, who: app_board.create(root, who, body), edit=True)


@router.patch(_ORG + "/issues/{issue_id}", member=member_auth.ALLOW)
async def update_issue(org_id: str, issue_id: str, body: Dict[str, Any], request: Request):
    return await _board(org_id, request, lambda root, who: app_board.update(root, who, issue_id, body),
                        edit=True, card=True)


@router.delete(_ORG + "/issues/{issue_id}", status_code=204, member=member_auth.ALLOW)
async def delete_issue(org_id: str, issue_id: str, request: Request):
    result = await _board(org_id, request, lambda root, who: app_board.delete(root, who, issue_id), edit=True)
    return result if isinstance(result, JSONResponse) else Response(status_code=204)


@router.post(_ORG + "/issues/{issue_id}/share", member=member_auth.ALLOW)
async def share_issue(org_id: str, issue_id: str, request: Request):
    return await _board(org_id, request, lambda root, who: app_board.set_audience(
        root, who, issue_id, {"mode": "everyone"}), edit=True, card=True)


@router.put(_ORG + "/issues/{issue_id}/audience", member=member_auth.ALLOW)
async def set_issue_audience(org_id: str, issue_id: str, body: Dict[str, Any], request: Request):
    return await _board(org_id, request, lambda root, who: app_board.set_audience(root, who, issue_id, body),
                        edit=True, card=True)


@router.put(_ORG + "/issues/{issue_id}/criteria/{criterion_id}", member=member_auth.ALLOW)
async def set_issue_criterion(org_id: str, issue_id: str, criterion_id: str, body: Dict[str, Any],
                              request: Request):
    return await _board(org_id, request, lambda root, who: app_board.set_criterion(
        root, who, issue_id, criterion_id, body.get("done"), expected_text=body.get("expectedText")), edit=True, card=True)


@router.get(_ORG + "/issues/{issue_id}/activity", member=member_auth.ALLOW)
async def issue_activity(org_id: str, issue_id: str, request: Request):
    return await _board(org_id, request, lambda root, who: {"activity": app_board.activity(root, who, issue_id)})


@router.post(_ORG + "/issues/{issue_id}/comments", member=member_auth.ALLOW)
async def comment_issue(org_id: str, issue_id: str, body: Dict[str, Any], request: Request):
    return await _board(org_id, request, lambda root, who: app_board.comment(root, who, issue_id, body), edit=True)


class _OpenIssueConversation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


@router.post(_ORG + "/issues/{issue_id}/conversation", member=member_auth.ALLOW)
async def open_issue_conversation(org_id: str, issue_id: str, request: Request,
                                  body: _OpenIssueConversation | None = None):
    return await _issue_chat_call(request, org_id, lambda chat, actor: chat.open(actor, issue_id))


@router.post(_ORG + "/issues/{issue_id}/ask-agent", member=member_auth.ALLOW)
async def ask_agent_on_issue(org_id: str, issue_id: str, body: Dict[str, Any], request: Request):
    proof = app_staff.owner_proof(request)
    return await _board(org_id, request, lambda root, who: app_board.ask_agent(
        root, who, issue_id, body.get("agentId"), owner_proof=proof, staff_of=_staff_of),
                        edit=True, dispatch=True, card=True)


@router.get(_ORG + "/issue-columns", member=member_auth.ALLOW)
async def issue_columns(org_id: str, request: Request):
    from src.workflow.board.store import Board
    return await _board(org_id, request, lambda root, who: {"columns": Board(root).columns()})


@router.post(_ORG + "/issue-columns", member=member_auth.ALLOW)
async def add_issue_column(org_id: str, body: Dict[str, Any], request: Request):
    from src.workflow.board.store import Board
    return await _board(org_id, request, lambda root, who: {"columns": Board(root).add_column(body)}, edit=True)


@router.patch(_ORG + "/issue-columns/{column_id}", member=member_auth.ALLOW)
async def update_issue_column(org_id: str, column_id: str, body: Dict[str, Any], request: Request):
    from src.workflow.board.store import Board
    return await _board(org_id, request, lambda root, who: {"columns": Board(root).update_column(column_id, body)},
                        edit=True)


@router.delete(_ORG + "/issue-columns/{column_id}", member=member_auth.ALLOW)
async def delete_issue_column(org_id: str, column_id: str, request: Request, moveTo: str = ""):  # noqa: N803
    from src.workflow.board.store import Board
    return await _board(org_id, request, lambda root, who: {
        "columns": Board(root).delete_column(column_id, moveTo or None)}, edit=True)


@router.get(_ORG + "/issue-projects", member=member_auth.ALLOW)
async def issue_projects(org_id: str, request: Request):
    def read(root, who):
        from src.workflow.board.store import Board
        issues = [issue for issue in Board(root).issues() if app_board.can_see(issue, who)]
        open_ones = [issue for issue in issues if issue["status"] not in ("done", "canceled")]
        projects = [{**project, "open": sum(1 for issue in open_ones if issue["projectId"] == project["id"])}
                    for project in Board(root).projects()]
        return {"projects": projects, "unfiled": sum(1 for issue in open_ones if not issue["projectId"])}
    return await _board(org_id, request, read)


@router.post(_ORG + "/issue-projects", member=member_auth.ALLOW)
async def create_issue_project(org_id: str, body: Dict[str, Any], request: Request):
    from src.workflow.board.store import Board
    return await _board(org_id, request, lambda root, who: {**Board(root).create_project(body), "open": 0},
                        edit=True)


@router.patch(_ORG + "/issue-projects/{project_id}", member=member_auth.ALLOW)
async def update_issue_project(org_id: str, project_id: str, body: Dict[str, Any], request: Request):
    from src.workflow.board.store import Board
    return await _board(org_id, request, lambda root, who: Board(root).update_project(project_id, body), edit=True)


@router.delete(_ORG + "/issue-projects/{project_id}", status_code=204, member=member_auth.ALLOW)
async def delete_issue_project(org_id: str, project_id: str, request: Request):
    from src.workflow.board.store import Board
    result = await _board(org_id, request, lambda root, who: Board(root).delete_project(project_id), edit=True)
    return result if isinstance(result, JSONResponse) else Response(status_code=204)


@router.get(_ORG + "/me/issues-view", member=member_auth.ALLOW)
async def issues_view(org_id: str, request: Request):
    return await _sidebar(org_id, request, lambda root, who: {"view": app_prefs.issues_view(root, who)})


@router.put(_ORG + "/me/issues-view", member=member_auth.ALLOW)
async def set_issues_view(org_id: str, body: Dict[str, Any], request: Request):
    if set(body) != {"view"}:
        return _error(400, "invalid", "要给 view")
    return await _sidebar(org_id, request, lambda root, who: {
        "view": app_prefs.set_issues_view(root, who, body["view"])})
