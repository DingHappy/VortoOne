"""给私人助理和快捷回答的当前工作区事实。只投影本人可见的名称、状态和可执行动作。"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import Counter

from src.agents.principal import OWNER, Principal
from src.agents.tool import Tool
from src.web import app_board, app_members, app_views as views
from src.workflow.board.store import Board
from src.workflow.members.registry import MemberRegistry, Refused
from src.workflow.staff.initiators import initiator_of
from src.workflow.tasks.tasks import TaskLedger, is_private_channel_draft, is_private_managed_codex

_SECTIONS = frozenset({"team", "waiting", "running", "board", "goals"})
_PREVIEW = 5
_LOG = logging.getLogger(__name__)
_PRIVATE = re.compile(r"(?i)(?:/(?:Users|home|private|var|tmp)/|[a-z]:[\\/])\S+|"
                      r"\b(?:task-)?[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b|\btask-[0-9a-f]{10}\b")


def _label(text, maximum=66):
    """标题是外部资料，去掉换行、常见本机路径和内部编号。"""
    value = _PRIVATE.sub("…", " ".join(str(text or "").split()))
    return value if len(value) <= maximum else value[:maximum - 1] + "…"


def _authorize(root, actor):
    if actor.home != root or (not actor.is_member and actor != Principal(OWNER, views.owner_id(root), root)):
        raise Refused("需要当前工作区的本人身份")
    if actor.is_member:
        with MemberRegistry(root).while_actor_current(actor):
            pass


def _team(root, agents):
    people = app_members.members(root)
    return {"peopleCount": len(people), "people": [_label(p["name"], 24) for p in people[:_PREVIEW]],
            "agentsCount": len(agents),
            "agents": [{"name": _label(a["name"], 24), "personalCodex": bool(a.get("personalCodex")),
                        "canTalk": a["canTalk"]} for a in agents[:_PREVIEW]]}


def _waiting(page, agents):
    if page is None:
        return None
    names = {a["id"]: _label(a["name"], 24) for a in agents}
    rows = page["items"]
    items = []
    for row in rows[:_PREVIEW]:
        agent = next((names[a["id"]] for a in row["actors"] if a["type"] == "agent" and a["id"] in names), "")
        items.append({"kind": row["kind"], "title": _label(row["latest"].get("title")), "agent": agent,
                      "actions": list(row.get("allowedActions") or []), "number": row["source"].get("issueNumber")})
    return {"total": page["counts"]["waiting"], "counts": dict(Counter(row["kind"] for row in rows)), "items": items}


def _running(root, actor, agents):
    """只计本人交代且还看得见的专员执行。后台例行、等待确认和私人草稿均不计入。"""
    from src.web import app_channels
    scan = TaskLedger(root).scan()
    if not scan.complete:
        return None  # 有破损或超过安全扫描上限时不能把局部读数当成全量
    names = {a["handle"]: _label(a["name"], 24) for a in agents}
    viewer = actor.id if actor.is_member else None
    total = queued = 0
    working = {}
    for task in scan.tasks:
        # 等审批的专员任务已处于 blocked，不能再算作执行中。
        if task.kind != "delegation" or task.status not in {"running", "queued"}:
            continue
        dispatch = task.collaboration.get("dispatch") or {}
        handle = dispatch.get("member")
        if (dispatch.get("source") != "staff" or handle not in names or dispatch.get("routine")
                or is_private_channel_draft(task) or is_private_managed_codex(task)):
            continue
        initiator = initiator_of(task)
        if (initiator.id if initiator else None) != viewer:
            continue
        channel = dispatch.get("channel")
        if channel and not app_channels.channels(root).can_read(actor, channel["id"]):
            continue
        if task.status == "queued":
            queued += 1
        else:
            total += 1
            working[handle] = names[handle]
    return {"total": total, "agents": sorted(working.values())[:_PREVIEW], "queued": queued}


def _board(root, actor):
    rows = [issue for issue in Board(root).read_issues() if app_board.can_see(issue, actor)]
    return {"total": len(rows), "counts": dict(Counter(row["status"] for row in rows)),
            "items": [{"title": _label(row["title"]), "number": row["number"], "status": row["status"]}
                      for row in rows[:_PREVIEW]]}


def _goals(root, actor):
    from src.workflow.members.personal_space import space_root
    from src.workflow.workbench.personal_goals import PersonalGoals
    personal = space_root(root, actor.id) if actor.is_member else root
    rows = [goal for goal in PersonalGoals(personal).list() if goal["status"] != "achieved"]
    return {"total": len(rows), "items": [_label(goal["objective"]) for goal in rows[:_PREVIEW]]}


async def overview(root: str, actor: Principal, *, sections=None) -> dict:
    """无跨回合缓存。先按可见性统计全量，再取展示项。未读到的分区返回 None，不能解释为零。"""
    selected = _SECTIONS if sections is None else frozenset(sections)
    if not selected <= _SECTIONS:
        raise ValueError("没有这个工作区分区")
    await asyncio.to_thread(_authorize, root, actor)
    page = None
    if "waiting" in selected:
        from src.web.app_member_realtime import _inbox_page
        try:
            page = await _inbox_page(root, actor, filter_name="waiting")
        except Exception:  # noqa: BLE001 - 单项不可用不应阻断其他分区
            _LOG.warning("私人助理未能读取待办")

    def read():
        agents = None
        if selected & {"team", "running", "waiting"}:
            try:
                agents = [a for a in app_members.directory_agents(root, actor) if not a.get("assistantKind")]
            except Exception:  # noqa: BLE001
                _LOG.warning("私人助理未能读取专员名录")
        readers = {"team": lambda: _team(root, agents) if agents is not None else None,
                   "waiting": lambda: _waiting(page, agents or []),
                   "running": lambda: _running(root, actor, agents) if agents is not None else None,
                   "board": lambda: _board(root, actor), "goals": lambda: _goals(root, actor)}
        result = {}
        for name in selected:
            try:
                result[name] = readers[name]()
            except Exception:  # noqa: BLE001 - 不把诊断内容、文件路径或不完整读数传给模型
                _LOG.warning("私人助理未能读取 %s", name)
                result[name] = None
        _authorize(root, actor)
        return result

    return await asyncio.to_thread(read)


_KIND = {"approval": "待批准", "mention": "待回复", "proposal_waiting": "待审建议",
         "mission_decision": "待决定", "mission_delivery": "待看交付", "mission_blocked": "工作受阻",
         "work_review": "待复核", "work_blocked": "任务受阻"}
_ACTION = {"check": "核对", "accept": "验收", "rework": "返工", "peer": "请人复核",
           "request_changes": "要求修改", "choose": "选择", "save_wiki": "保存到知识库"}
_STATUS = {"todo": "待开始", "in_progress": "进行中", "in_review": "待复核", "done": "已完成",
           "canceled": "已取消", "cancelled": "已取消", "backlog": "待安排"}


def _summary(data):
    """只给模型展示层语义，不传原始收件箱、任务报告、项目路径或用于操作的内部引用。"""
    result = {}
    waiting = data["waiting"]
    if waiting is not None:
        result["首页等你处理"] = {
            "总数": waiting["total"],
            "分类": {_KIND.get(k, k): n for k, n in waiting["counts"].items()},
            "优先显示": [{"标题": item["title"], "专员": item["agent"], "类型": _KIND.get(item["kind"], "待处理"),
                         "在原卡可选": [_ACTION[a] for a in item["actions"] if a in _ACTION]}
                        for item in waiting["items"]]}
    team = data["team"]
    if team is not None:
        result["团队"] = {"成员数含本人": team["peopleCount"], "成员示例": team["people"],
                        "可见专员数不含私人助理": team["agentsCount"],
                        "专员示例": [{"名字": a["name"], "个人Codex": a["personalCodex"], "可对话": a["canTalk"]}
                                     for a in team["agents"]]}
    running = data["running"]
    if running is not None:
        result["本人交给专员的工作"] = {"执行中": running["total"], "排队": running["queued"],
                                    "正在执行的专员示例": running["agents"]}
    board = data["board"]
    if board is not None:
        result["可见工作面板"] = {
            "卡片总数含已结束": board["total"], "分类": {_STATUS.get(k, k): n for k, n in board["counts"].items()},
            "最近更新": [{"标题": row["title"], "状态": _STATUS.get(row["status"], "未知")} for row in board["items"]]}
    goals = data["goals"]
    if goals is not None:
        result["未达成的个人目标"] = {"总数": goals["total"], "示例": goals["items"]}
    titles = {"waiting": "等你处理", "team": "团队", "running": "专员执行", "board": "工作面板", "goals": "个人目标"}
    missing = [titles[k] for k, v in data.items() if v is None]
    if missing:
        result["暂未核实"] = sorted(missing)
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


def status_tool(root: str, actor: Principal, *, session=None) -> Tool:
    """宿主固定身份。只有主会话和本人的私人助理能读取工作区，其余会话保留旧汇总。"""
    async def handler(_args: dict) -> str:
        if session is not None and (not (key := session()) or key != views.main_chat_key(root)):
            from src.scheduling.work_status import work_status
            return await asyncio.to_thread(work_status, root)
        try:
            return _summary(await overview(root, actor))
        except (ValueError, OSError):
            return "当前无法核实这个工作区的情况，请勿根据以前的对话推断。"

    return Tool("work_status", "问最近有什么任务、谁在忙、等我处理几件、团队里有谁，优先用它一次核实。"
                "主会话按本人权限查首页待办、专员执行、面板、个人目标和可见团队。其他会话仅提供原在办摘要。",
                {}, handler, untrusted_source=True, operation_kind="read")
