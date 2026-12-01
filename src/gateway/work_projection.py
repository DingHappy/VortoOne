"""统一的只读在办事项投影（Framework Review 5.2）。

把分散在注意力中心、任务小组、常驻任务单、个人目标、Codex 观察与定时异常里的「在办事项」
收口为同一份只读、无副作用的结构化快照（``WorkProjection``），同时供：
- ``src/scheduling/work_status.py``（主 agent 的 ``work_status`` 工具文本汇报）；
- 早晚报、手机概览、Desktop 看板或未来的统一工作 API 直接消费 ``.to_dict()``，不再各自拼装。

边界：
- 严格只读，不写状态、不发通知、不修改底层台账；
- 单一来源读取失败时写入 ``unavailable``，其余来源照常返回，绝不把「读不到」伪装成「没有事」。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple, TypeVar

logger = logging.getLogger(__name__)

DEFAULT_PER_SECTION = 8
_DISPATCH_LIVE = {"sending": "下发中", "sent": "已下发", "running": "执行中"}
_TEAM_STATUS = {"active": "进行中", "waiting": "等你决定", "review": "待你验收"}

T = TypeVar("T")


def _clip(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


@dataclass(frozen=True)
class WaitingItem:
    id: str
    kind: str
    title: str

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "title": self.title}


@dataclass(frozen=True)
class TeamWorkItem:
    id: str
    title: str
    status: str
    status_label: str
    tasks_used: int
    rounds_used: int
    waiting_reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "status": self.status,
            "statusLabel": self.status_label,
            "tasksUsed": self.tasks_used,
            "roundsUsed": self.rounds_used,
            "waitingReason": self.waiting_reason,
        }


@dataclass(frozen=True)
class DispatchWorkItem:
    id: str
    title: str
    project: str
    status: str
    status_label: str
    updated_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "project": self.project,
            "status": self.status,
            "statusLabel": self.status_label,
            "updatedAt": self.updated_at,
        }


@dataclass(frozen=True)
class GoalWorkItem:
    id: str
    title: str
    status: str
    status_label: str
    blocker: str = ""
    next_action: str = ""
    due_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "status": self.status,
            "statusLabel": self.status_label,
            "blocker": self.blocker,
            "nextAction": self.next_action,
            "dueAt": self.due_at,
        }


@dataclass(frozen=True)
class CodexWorkItem:
    id: str
    label: str
    status: str
    handed_over: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "status": self.status,
            "handedOver": self.handed_over,
        }


@dataclass(frozen=True)
class ScheduleTroubleItem:
    id: str
    title: str
    failures: int

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "title": self.title, "failures": self.failures}


@dataclass(frozen=True)
class WorkProjection:
    """只读在办事项统一投影。"""

    generated_at: str
    waiting: Tuple[WaitingItem, ...] = ()
    teams: Tuple[TeamWorkItem, ...] = ()
    dispatches: Tuple[DispatchWorkItem, ...] = ()
    goals: Tuple[GoalWorkItem, ...] = ()
    codex: Tuple[CodexWorkItem, ...] = ()
    codex_stale: bool = False
    schedule_trouble: Tuple[ScheduleTroubleItem, ...] = ()
    unavailable: Tuple[str, ...] = field(default_factory=tuple)

    @property
    def counts(self) -> Dict[str, int]:
        live_count = len(self.teams) + len(self.dispatches) + len(self.goals) + len(self.codex)
        return {
            "waiting": len(self.waiting),
            "teams": len(self.teams),
            "dispatches": len(self.dispatches),
            "goals": len(self.goals),
            "codex": len(self.codex),
            "live": live_count,
            "scheduleTrouble": len(self.schedule_trouble),
            "unavailable": len(self.unavailable),
        }

    def to_dict(self) -> Dict[str, Any]:
        return {
            "generatedAt": self.generated_at,
            "counts": self.counts,
            "waiting": [item.to_dict() for item in self.waiting],
            "teams": [item.to_dict() for item in self.teams],
            "dispatches": [item.to_dict() for item in self.dispatches],
            "goals": [item.to_dict() for item in self.goals],
            "codex": {
                "stale": self.codex_stale,
                "items": [item.to_dict() for item in self.codex],
            },
            "scheduleTrouble": [item.to_dict() for item in self.schedule_trouble],
            "unavailable": list(self.unavailable),
        }


def _read_waiting(root: str, limit: int) -> Tuple[WaitingItem, ...]:
    from src.workflow.tasks.attention import attention_items

    return tuple(
        WaitingItem(
            id=str(item.get("target_id") or item.get("id") or ""),
            kind=str(item.get("kind") or ""),
            title=_clip(item.get("title"), 80),
        )
        for item in attention_items(root, limit=limit)
    )


def _read_teams(root: str, limit: int) -> Tuple[TeamWorkItem, ...]:
    from src.workflow.tasks.team import LIVE, TeamService

    service = TeamService(root)
    items: List[TeamWorkItem] = []
    for task in service.list():
        if task.status not in LIVE:
            continue
        view = service.view(task)
        waiting_reason = (
            _clip(view["waiting_reason"], 60)
            if task.status == "waiting" and view.get("waiting_reason") and not view.get("tainted")
            else ""
        )
        items.append(TeamWorkItem(
            id=str(task.id),
            title=_clip(view.get("objective"), 40),
            status=str(task.status),
            status_label=_TEAM_STATUS[task.status],
            tasks_used=int((view.get("used") or {}).get("tasks", 0)),
            rounds_used=int((view.get("used") or {}).get("rounds", 0)),
            waiting_reason=waiting_reason,
        ))
        if len(items) >= limit:
            break
    return tuple(items)


def _read_dispatches(root: str, limit: int) -> Tuple[DispatchWorkItem, ...]:
    from src.workflow.tasks.assistant_dispatch import list_dispatches

    items: List[DispatchWorkItem] = []
    for item in list_dispatches(root):
        raw_status = str(item.get("status") or "")
        label = _DISPATCH_LIVE.get(raw_status)
        if not label:
            continue
        items.append(DispatchWorkItem(
            id=str(item.get("id") or ""),
            title=_clip(item.get("title"), 40),
            project=_clip(item.get("project"), 30),
            status=raw_status,
            status_label=label,
            updated_at=_clip(item.get("updated_at") or item.get("created_at"), 16),
        ))
        if len(items) >= limit:
            break
    return tuple(items)


def _read_goals(root: str, limit: int) -> Tuple[GoalWorkItem, ...]:
    from src.workflow.workbench.personal_goals import PersonalGoals

    items: List[GoalWorkItem] = []
    for goal in PersonalGoals(root).list():
        raw_status = str(goal.get("status") or "")
        if raw_status == "achieved":
            continue
        items.append(GoalWorkItem(
            id=str(goal.get("id") or ""),
            title=_clip(goal.get("objective"), 40),
            status=raw_status or "active",
            status_label="受阻" if raw_status == "blocked" else "进行中",
            blocker=_clip(goal.get("blocker"), 40) if goal.get("blocker") else "",
            next_action=_clip(goal.get("next_action"), 40) if goal.get("next_action") else "",
            due_at=_clip(goal.get("due_at"), 10) if goal.get("due_at") else "",
        ))
        if len(items) >= limit:
            break
    return tuple(items)


def _read_codex(root: str, now: Optional[datetime], limit: int) -> Tuple[Tuple[CodexWorkItem, ...], bool]:
    from src.scheduling.codex_watch import thread_states

    view = thread_states(root, now=now)
    if not view.get("received"):
        return (), False
    items = tuple(
        CodexWorkItem(
            id=str(thread.get("id") or ""),
            label=str(thread.get("label") or ""),
            status=str(thread.get("status") or ""),
            handed_over=bool(thread.get("handed_over")),
        )
        for thread in (view.get("threads") or [])[:limit]
    )
    return items, bool(view.get("stale")) and bool(items)


def _read_schedule_trouble(root: str, limit: int) -> Tuple[ScheduleTroubleItem, ...]:
    from src.scheduling.assistant_watch import schedule_overview

    items = [
        ScheduleTroubleItem(
            id=str(item.get("id") or ""),
            title=_clip(item.get("title"), 40),
            failures=int(item.get("failures") or 0),
        )
        for item in schedule_overview(root)
        if int(item.get("failures") or 0) > 0
    ]
    return tuple(items[:limit])


def collect_work_projection(
    root: str,
    *,
    now: Optional[datetime] = None,
    per_section: int = DEFAULT_PER_SECTION,
) -> WorkProjection:
    """采集全部在办事项来源并生成只读结构化投影。单个来源异常自动隔离记入 unavailable。"""
    limit = max(1, int(per_section))
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    unavailable: List[str] = []

    def _safe_tuple(name: str, loader: Callable[[], Tuple[T, ...]]) -> Tuple[T, ...]:
        try:
            return loader()
        except Exception as error:  # noqa: BLE001 —— 单来源失败不影响其它来源回报
            logger.warning("在办汇总读取 %s 失败：%s", name, type(error).__name__)
            unavailable.append(name)
            return ()

    waiting = _safe_tuple("等你处理", lambda: _read_waiting(root, limit))
    teams = _safe_tuple("任务小组", lambda: _read_teams(root, limit))
    dispatches = _safe_tuple("任务单", lambda: _read_dispatches(root, limit))
    goals = _safe_tuple("个人目标", lambda: _read_goals(root, limit))
    try:
        codex_items, codex_stale = _read_codex(root, now, limit)
    except Exception as error:  # noqa: BLE001 —— 单来源失败不影响其它来源回报
        logger.warning("在办汇总读取 %s 失败：%s", "Codex", type(error).__name__)
        unavailable.append("Codex")
        codex_items, codex_stale = (), False
    trouble = _safe_tuple("定时", lambda: _read_schedule_trouble(root, limit))

    return WorkProjection(
        generated_at=moment.isoformat(timespec="seconds").replace("+00:00", "Z"),
        waiting=waiting,
        teams=teams,
        dispatches=dispatches,
        goals=goals,
        codex=codex_items,
        codex_stale=codex_stale,
        schedule_trouble=trouble,
        unavailable=tuple(unavailable),
    )


def render_work_status(projection: WorkProjection) -> str:
    """将统一结构化投影渲染为面向主 agent 与对话汇报的精简文本。"""
    waiting_lines = [
        f"- {item.title}（{item.kind}，id {item.id}）"
        for item in projection.waiting
    ]
    live_lines: List[str] = []
    for team in projection.teams:
        line = (
            f"- 任务小组「{team.title}」：{team.status_label}，"
            f"已派 {team.tasks_used} 个子任务、{team.rounds_used} 轮"
        )
        if team.waiting_reason:
            line += f"，在等：{team.waiting_reason}"
        live_lines.append(line + f"（id {team.id}）")
    for dsp in projection.dispatches:
        live_lines.append(
            f"- 任务单「{dsp.title}」：{dsp.status_label}，项目 {dsp.project}，"
            f"更新于 {dsp.updated_at}（id {dsp.id}）"
        )
    for goal in projection.goals:
        line = f"- 目标「{goal.title}」：{goal.status_label}"
        if goal.blocker:
            line += f"，阻塞：{goal.blocker}"
        if goal.next_action:
            line += f"，下一步：{goal.next_action}"
        if goal.due_at:
            line += f"，截止 {goal.due_at}"
        live_lines.append(line + f"（id {goal.id}）")
    if projection.codex:
        codex_lines = [
            f"- Codex {c.label}：{c.status}{'，已交给助理' if c.handed_over else ''}（id {c.id}）"
            for c in projection.codex
        ]
        if projection.codex_stale:
            codex_lines.insert(0, "- （Codex 的进度超过 30 分钟没更新，Mac 可能合盖或 Desktop 没开）")
        live_lines.extend(codex_lines)
    trouble_lines = [
        f"- 定时「{item.title}」连续失败 {item.failures} 次（id {item.id}）"
        for item in projection.schedule_trouble
    ]

    parts = [
        f"等你处理（{len(waiting_lines)}）：",
        *(waiting_lines or ["- 没有"]),
        "进行中：",
        *(live_lines or ["- 没有"]),
    ]
    if trouble_lines:
        parts += ["定时异常：", *trouble_lines]
    if projection.unavailable:
        parts.append(f"暂时读不到：{'、'.join(projection.unavailable)}（不代表这些来源没有事）")
    parts.append("每条带 id；要细节用对应工具查（team_open / list_dispatches / personal_goals / codex_status / schedule_list）。")
    return "\n".join(parts)
