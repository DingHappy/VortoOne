"""助理派活台账：任务单经主人下发后交给这个项目的开发专员（staff 的协作任务与共享池）。

分工（参考 Muse）：助理负责收、派、跟、报，不自己改代码；活由固定项目的开发专员去做。

安全边界：
- 助理的工具只能**提议**（status=proposed）。下发由人点（Desktop、手机或 IM 的按钮）；污点回合提出的任务单带
  ``tainted`` 标记，界面上提示。
- 目标只能是常驻电脑登记表（resident_projects）里、绑定了开发专员的项目；下发前核对专员和岗位没有变化。

旧方式下发的任务单（交给常驻电脑上的项目运行时）随运行时退役（ADR-015 W3，2026-12-01）：不再下发、
不再开 PR；刷新时没结束的标成失败，写明原因。
"""
from __future__ import annotations

import json
import asyncio
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from src.workflow.workbench.resident_projects import load_resident_projects
from src.workflow.pipeline.pipeline_storage import PipelineBusy, pipeline_lock, write_json
from src.workflow.tasks.submissions import submission_task_id
from src.utils.ids import safe_id
from src.utils.state_dir import state_dir

MAX_TITLE = 60
MAX_GOAL = 4000
MAX_CRITERIA = 10
_MAX_ENTRIES = 200
_LOCK = threading.RLock()
_TERMINAL = {"done", "failed", "cancelled"}
_RETIRED = ("这张任务单是旧方式下发的：交给常驻电脑上的项目运行时，它已退役（ADR-015 W3）。"
            "请重新提议，交给这个项目的开发专员。")


@contextmanager
def _transaction(root: str):
    with _LOCK:
        try:
            with pipeline_lock(root, "assistant-ledger", kind="dispatch"):
                yield
        except PipelineBusy as error:
            raise DispatchError("任务单正在更新，请稍后核对状态") from error



class DispatchError(ValueError):
    """任务单不合法或状态不允许当前操作。"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ledger_path(root: str) -> Path:
    return state_dir(root) / "dispatches" / "ledger.json"


def _load(root: str, *, max_bytes: int | None = None) -> List[Dict[str, Any]]:
    try:
        if max_bytes is None:
            raw = _ledger_path(root).read_bytes()
        else:
            with _ledger_path(root).open("rb") as handle:
                raw = handle.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise ValueError("任务单超过读取上限")
        data = json.loads(raw.decode("utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as error:
        raise DispatchError("任务单台账无法读取，已保留原文件；未创建或下发任务") from error
    items = data.get("dispatches") if isinstance(data, dict) else None
    if (not isinstance(items, list) or any(not isinstance(item, dict) or not isinstance(item.get("id"), str)
                                         or safe_id(item["id"]) != item["id"] or not isinstance(item.get("status"), str)
                                         for item in items)
            or len({item["id"] for item in items}) != len(items)):
        raise DispatchError("任务单台账格式损坏，已保留原文件")
    return items


def _save(root: str, items: List[Dict[str, Any]]) -> None:
    path = _ledger_path(root)
    finished = [item for item in items if item.get("status") in _TERMINAL]
    archived = finished[:-_MAX_ENTRIES] if len(finished) > _MAX_ENTRIES else []
    for item in archived:
        # Hash the identity rather than trusting legacy filenames. Archive first:
        # a failed write never removes an entry from the live ledger.
        import hashlib
        name = hashlib.sha256(str(item["id"]).encode()).hexdigest()
        write_json(path.parent / "archive" / f"{name}.json", item)
    ids = {item["id"] for item in archived}
    write_json(path, {"dispatches": [item for item in items if item["id"] not in ids]})


def _find_project(name: str) -> Dict[str, Any]:
    wanted = str(name or "").strip().lower()
    for project in load_resident_projects():
        if project["name"].lower() == wanted:
            return project
    names = "、".join(project["name"] for project in load_resident_projects()) or "（还没有登记任何项目）"
    raise DispatchError(f"常驻电脑上没有项目「{name}」。可派活的项目：{names}")


# ---- 答过的问题记成项目经验：以后派同一个项目的活时带上，免得同样的问题再问一次 ----
MAX_KNOWN_ANSWERS = 8


MAX_ATTEMPTS = 3


def _retry_context(previous: Dict[str, Any]) -> str:
    """上一次没做成的经过，接在新任务单的目标后面，免得你手抄错误。只取结尾，它是任务输出。"""
    parts = [f"（这是第 {int(previous.get('attempt') or 1) + 1} 次尝试，上一次 {previous['id']} "
             f"{'失败' if previous.get('status') == 'failed' else '没做完'}。）"]
    if previous.get("error"):
        parts.append("上次的错误：\n" + _tail_lines(previous["error"], 600))
    if previous.get("result"):
        parts.append("上次的输出结尾：\n" + _tail_lines(previous["result"], 800))
    return "\n\n".join(parts)


def propose(root: str, *, project: str, title: str, goal: str, criteria: Optional[List[str]] = None,
            session: str = "", tainted: bool = False, retry_of: str = "", retry_note: str = "",
            goal_id: str = "", criterion_id: str = "", _staff_binding=None) -> Dict[str, Any]:
    """助理提出一张任务单（只记账，不执行）。``retry_of``：接着一张没做成的单子再来一次，自动带上它的错误。

    ``retry_note``：助理复盘上次失败后拟的「这次换什么做法」，会写进目标，也单独显示在确认通知里。
    ``goal_id`` / ``criterion_id``：这件活是为哪个个人目标（的哪条验收标准）做的；做完后问你算不算达成。"""
    target = _find_project(project)
    title = " ".join(str(title or "").split())[:MAX_TITLE]
    goal = str(goal or "").strip()
    if not title or not goal:
        raise DispatchError("任务单需要标题和目标")
    link = _goal_link(root, goal_id, criterion_id) if goal_id else None
    brief = goal[:MAX_GOAL]           # 不含重试上下文的目标本身：再重试时从它起头，别一层套一层
    retry_note = " ".join(str(retry_note or "").split())[:600]
    if retry_note:
        goal = goal + "\n\n这次换个做法：" + retry_note
    attempt = 1
    goal = goal[:MAX_GOAL]
    entry = {
        "id": f"dsp-{uuid.uuid4().hex[:10]}",
        "project": target["name"],
        "title": title,
        "goal": goal,
        "criteria": [str(item).strip()[:300] for item in (criteria or []) if str(item).strip()][:MAX_CRITERIA],
        "status": "proposed",
        "tainted": bool(tainted),
        "session": str(session or "")[:80],
        "remote_task_id": "",
        "request_id": f"assistant-{uuid.uuid4().hex}",
        "result": "",
        "error": "",
        "branch": "",
        "attempt": attempt,
        "retry_of": str(retry_of or ""),
        "brief": brief,
        "goal_link": link,
        "retry_note": retry_note,
        "created_at": _now(),
        "updated_at": _now(),
    }
    if _staff_binding is not None:
        from src.gateway.main_conversation import main_chat_key
        entry.update(staff_binding=_staff_binding, staff_owner=main_chat_key(root) or str(session or ''))
    with _transaction(root):
        items = _load(root)
        if retry_of:
            previous = next((item for item in items if item.get("id") == retry_of), None)
            if previous is None:
                raise DispatchError(f"没有任务单 {retry_of}")
            if previous.get("status") not in {"failed", "stopped", "send_failed"}:
                raise DispatchError("只能接着失败或没做完的任务单重派")
            if previous.get("project") != target["name"]:
                raise DispatchError("重试必须保留原任务单的项目")
            child = previous.get("retry_dispatch_id") or next(
                (item["id"] for item in items if item.get("retry_of") == retry_of), "")
            if child:
                raise DispatchError(f"这张任务单已有后续尝试 {child}，请核对该任务，不要从旧失败单重复派")
            attempt = previous.get("attempt", 1)
            if type(attempt) is not int or attempt < 1:
                raise DispatchError("尝试次数记录无效，请先与用户核对")
            if attempt >= MAX_ATTEMPTS:
                raise DispatchError(f"这件事已经试了 {MAX_ATTEMPTS} 次，已达尝试上限：先跟用户商量换个做法或拆小")
            entry["attempt"] = attempt + 1
            entry["goal"] = (goal + "\n\n" + _retry_context(previous))[:MAX_GOAL]
            # 与子单一起落盘，后续子单归档也不能从旧父单再分叉。
            previous["retry_dispatch_id"] = entry["id"]
        if link and link.get("criterion_id") and not retry_of:
            busy = next((item for item in items if (item.get("goal_link") or {}).get("criterion_id") == link["criterion_id"]
                         and (item.get("goal_link") or {}).get("id") == link["id"]
                         and item.get("status") not in _TERMINAL | {"stopped"}), None)
            if busy is not None:
                raise DispatchError(f"这条验收标准已经有任务单 {busy['id']}（{busy.get('status')}），别重复派")
        if sum(item.get("status") not in _TERMINAL for item in items) >= _MAX_ENTRIES:
            raise DispatchError("活动任务单已达上限，请先处理已有任务；未丢弃旧任务")
        items.append(entry)
        _save(root, items)
    return entry


def propose_staff(root: str, *, project: str, **fields) -> Dict[str, Any]:
    """All new callers use registered developer authority; propose remains a legacy adapter."""
    from src.workflow.staff.dispatch import binding
    try:
        frozen = binding(root, project)
        return propose(root, project=project, _staff_binding=frozen, **fields)
    except (ValueError, OSError) as error:
        raise DispatchError(str(error)) from error


def _goal_link(root: str, goal_id: str, criterion_id: str = "") -> Dict[str, str]:
    """任务单挂到个人目标上：只记 id 和标题，进度仍以目标卡为准。"""
    from src.workflow.workbench.personal_goals import PersonalGoals
    try:
        goal = PersonalGoals(root).get(str(goal_id).strip())
    except (KeyError, ValueError, OSError, TypeError) as error:
        raise DispatchError(f"找不到个人目标 {goal_id}") from error
    if goal.get("status") == "achieved":
        raise DispatchError("这个目标已经达成了，不用再为它派活")
    criterion = None
    if criterion_id:
        criterion = next((row for row in goal.get("acceptance_criteria") or [] if row.get("id") == criterion_id), None)
        if criterion is None:
            raise DispatchError(f"目标里没有验收标准 {criterion_id}")
    return {"id": goal["id"], "objective": str(goal.get("objective") or "")[:200],
            "criterion_id": str(criterion["id"]) if criterion else "",
            "criterion": str(criterion.get("text") or "")[:200] if criterion else ""}


def goal_confirm_id(dispatch_id: str) -> str:
    """「算达成这条验收标准」按钮的回调 id。"""
    return "dgl-" + dispatch_id[4:]


def goal_confirm_ready(item: Dict[str, Any]) -> bool:
    link = item.get("goal_link") if isinstance(item.get("goal_link"), dict) else {}
    return item.get("status") == "done" and not item.get("error") and bool(link.get("criterion_id")) \
        and not item.get("goal_confirmed_at")


def confirm_goal(root: str, dispatch_id: str) -> Dict[str, Any]:
    """你确认这张做完的任务单达成了它挂的那条验收标准：记一条你亲自确认的通过证据（和在目标卡上点确认一样）。"""
    from src.workflow.workbench.personal_goals import PersonalGoals
    entry = next((item for item in _load(root) if item.get("id") == dispatch_id), None)
    if entry is None:
        raise DispatchError("没有这张任务单")
    if entry.get("goal_confirmed_at"):
        return entry
    if not goal_confirm_ready(entry):
        raise DispatchError("只有挂了验收标准、成功做完的任务单能这样确认")
    link = entry["goal_link"]
    evidence = entry.get("delivery_evidence") if isinstance(entry.get("delivery_evidence"), dict) else {}
    summary = (f"任务单「{entry.get('title')}」做完（{entry.get('project')}"
               + (f"，分支 {entry['branch']}" if entry.get("branch") else "")
               + (f"，自动验证 {evidence['verification']}" if evidence.get("verification") else "")
               + (f"，PR {entry['pr_url']}" if entry.get("pr_url") else "") + "），用户确认达成这条标准")
    service = PersonalGoals(root)
    try:
        goal = service.get(link["id"])
        service.evidence(link["id"], link["criterion_id"],
                         {"revision": goal["revision"], "summary": summary, "passed": True, "confirmed": True})
    except (KeyError, ValueError, OSError, TypeError) as error:
        raise DispatchError(f"没记上：{error}") from error
    return _update(root, dispatch_id, lambda item: item.update(goal_confirmed_at=_now()))


def record_outcome(root: str, dispatch_id: str, outcome: Dict[str, Any]) -> Dict[str, Any]:
    """记下助理对一张结束的任务单的复盘（逐条验收 / 失败诊断）。只记一次：结束一轮复盘一次。"""
    return _update(root, dispatch_id, lambda item: item.update(outcome={**outcome, "at": _now()}))


def _review_source(item: Dict[str, Any]) -> str:
    import hashlib
    source = {key: item.get(key) for key in ("status", "project", "title", "goal", "brief", "criteria",
                                           "result", "error", "branch", "goal_link", "tainted", "session",
                                           "attempt", "remote_task_id", "request_id")}
    evidence = item.get("delivery_evidence") or {}
    source["verification"] = evidence.get("verification") if isinstance(evidence, dict) else None
    if isinstance(evidence, dict) and ("head" in evidence or "verified_head" in evidence):
        source["delivery_commit"] = [evidence.get("head"), evidence.get("verified_head")]
    return hashlib.sha256(json.dumps(source, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def current_outcome(item: Dict[str, Any]) -> Dict[str, Any]:
    """只读复盘投影：认领后的判断必须仍对应当前材料；旧版未认领记录仍仅供参考。"""
    outcome = item.get("outcome")
    if not isinstance(outcome, dict):
        return {}
    claim = item.get("outcome_review")
    if claim and (not isinstance(claim, dict) or claim.get("status") != "completed"
                  or claim.get("source") != _review_source(item)):
        return {}
    return outcome


def claim_dispatch_review(root: str, dispatch_id: str) -> tuple[Dict[str, Any], bool]:
    """认领一次终态复盘；通知重试、并发巡检和进程恢复不能再次烧模型。"""
    with _transaction(root):
        items = _load(root)
        item = next((value for value in items if value["id"] == dispatch_id), None)
        if item is None:
            raise DispatchError(f"没有这张任务单：{dispatch_id}")
        if item.get("status") not in {"done", "failed"} or item.get("outcome") or item.get("outcome_review"):
            return dict(item), False
        item["outcome_review"] = {"id": uuid.uuid4().hex, "status": "running",
                                  "source": _review_source(item), "at": _now()}
        _save(root, items)
        return dict(item), True


def finish_dispatch_review(root: str, dispatch_id: str, review_id: str,
                           outcome: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """只接收原认领的结果；状态/正文变化时不采用旧判断或起草下一次。"""
    def finish(item: Dict[str, Any]) -> None:
        claim = item.get("outcome_review") or {}
        if claim.get("id") != review_id or claim.get("status") != "running":
            raise DispatchError("复盘认领已变化，请核对当前任务")
        if item.get("outcome") or claim.get("source") != _review_source(item):
            claim["status"] = "superseded"
        elif outcome:
            claim["status"] = "completed"
            item["outcome"] = {**outcome, "at": _now()}
        else:
            claim["status"] = "failed"
        claim["finished_at"] = _now()
    return _update(root, dispatch_id, finish)


def list_dispatches(root: str) -> List[Dict[str, Any]]:
    """最新的在前。"""
    return list(reversed(_load(root)))


def read_dispatch_snapshot(root: str) -> dict:
    """Bounded local read only: never sync, submit, reconcile or archive."""
    try:
        items = _load(root, max_bytes=2 * 1024 * 1024)
    except DispatchError:
        return {"items": [], "status": "unavailable"}
    return {"items": list(reversed(items))[:200], "status": "partial" if len(items) > 200 else "current"}


def _update(root: str, dispatch_id: str, change: Callable[[Dict[str, Any]], None]) -> Dict[str, Any]:
    with _transaction(root):
        items = _load(root)
        for item in items:
            if item.get("id") == dispatch_id:
                change(item)
                item["updated_at"] = _now()
                _save(root, items)
                return dict(item)
    raise DispatchError(f"没有这张任务单：{dispatch_id}")


def cancel(root: str, dispatch_id: str, *, origin: str = "unknown", decision_source: str = "unknown") -> Dict[str, Any]:
    def change(item: Dict[str, Any]) -> None:
        if item.get("status") != "proposed" and not (item.get("status") == "send_failed" and item.get("submission_attempted") is False):
            raise DispatchError("只有还没下发的任务单能撤回")
        from src.agents.approval_records import record_approval
        try:
            record_approval(item, "cancelled", at=_now(), origin=origin, source=decision_source)
        except ValueError as error:
            raise DispatchError("审批记录待核对，未撤回任务单") from error
        item["status"] = "cancelled"
    return _update(root, dispatch_id, change)


def _tail_lines(text: Any, limit: int) -> str:
    """取结尾一段，但从整行开始（别把「vorto/auto-4c82d9d8」截成「uto-4c82d9d8」推到手机上）。"""
    value = str(text or "").strip()
    if len(value) <= limit:
        return value
    tail = value[-limit:]
    cut = tail.find("\n")
    return tail[cut + 1:] if 0 <= cut < len(tail) - 1 else tail


async def approve(root: str, dispatch_id: str, *, origin: str = "unknown", decision_source: str = "unknown") -> Dict[str, Any]:
    """人点了「下发」：交给这个项目的开发专员，记下专员任务 id。旧方式（项目运行时）的任务单已退役，如实拒绝。"""
    def claim(item: Dict[str, Any]) -> None:
        if not item.get('staff_binding'):
            raise DispatchError(_RETIRED)
        if item.get('staff_binding') and decision_source != 'user':
            raise DispatchError('开发专员任务须主人明确批准；自动审核保持关闭')
        if item.get("legacy_submission"):
            raise DispatchError("旧运行时未确认幂等提交，请到项目工作台核对；未再次下发")
        if item.get("status") not in {"proposed", "send_failed", "submission_unknown", "sending"}:
            raise DispatchError("这张任务单已经下发或撤回了")
        if item["status"] != "proposed" and not item.get("request_id"):
            raise DispatchError("旧任务单的提交结果未核实，不能安全重试；请到项目工作台核对")
        from src.agents.approval_records import record_approval
        try:
            record_approval(item, "approved", at=_now(), origin=origin, source=decision_source)
        except ValueError as error:
            raise DispatchError("审批记录待核对，未下发任务单") from error
        item.setdefault("request_id", f"assistant-{uuid.uuid4().hex}")
        if item["status"] == "proposed":
            # 任务归属一个专属会话，开发流水线缺关键信息时才能提问（无主任务问不了，只能瞎猜或失败）。
            # 只在首次下发时定：重试必须沿用同一份提交合同（幂等键包含归属）。
            item.setdefault("remote_session", f"assistant-{dispatch_id[4:]}")
        item.update(status="sending", remote_task_id=submission_task_id(item["request_id"]), error="")
    try:
        with pipeline_lock(root, dispatch_id, kind="assistant-send"):
            return await _send(root, dispatch_id, claim)
    except PipelineBusy as error:
        raise DispatchError("正在下发，请核对状态；未重复提交") from error


async def _send(root: str, dispatch_id: str, claim) -> Dict[str, Any]:
    entry = _update(root, dispatch_id, claim)
    try:
        from src.workflow.staff.dispatch import send
        task = send(root, entry)
        # 回执写回也在这里面：写失败按下发失败记账；重试时专员任务已存在，不会再派一次。
        return _update(root, dispatch_id, lambda item: item.update(status='running', staff_task_id=task.id,
            sent_at=_now(), last_checked_at=_now(), sync_state='current', error='', sync_error=''))
    except Exception as error:  # noqa: BLE001 —— 下发失败记账，可重试
        message = str(error)[:300]
        _update(root, dispatch_id, lambda item: item.update(status="send_failed", error=message, sync_state="unreachable"))
        raise DispatchError(f"下发失败：{message}") from error


async def refresh(root: str, *, dispatch_id: str | None = None) -> List[Dict[str, Any]]:
    """向开发专员查已下发任务的最新状态，写回台账。旧方式（项目运行时）没结束的任务单标成失败并写明原因。"""
    entries = _load(root)
    if dispatch_id is not None and not any(item["id"] == dispatch_id for item in entries):
        raise DispatchError("没有这张任务单")
    candidates = [entry for entry in entries if entry.get("remote_task_id")
                  and entry.get("status") != "cancelled"
                  and (entry["id"] == dispatch_id if dispatch_id else entry.get("status") not in _TERMINAL
                       or isinstance(entry.get("recovery_task"), dict) or entry.get('staff_task_id'))]
    candidates.sort(key=lambda entry: entry.get("last_sync_attempt_at") or entry.get("last_checked_at") or "")
    # Keep a routine poll bounded; subsequent rounds prioritize older snapshots.
    semaphore = asyncio.Semaphore(4)

    async def check(entry):
        if not entry.get("remote_task_id") or entry.get("status") == "cancelled":
            return
        async with semaphore:
            try:
                with pipeline_lock(root, entry["id"], kind="assistant-send"):
                    current = next((item for item in _load(root) if item["id"] == entry["id"]), None)
                    if current is not None and current["status"] != "cancelled":
                        await _refresh_one(root, current)
            except PipelineBusy:
                return
    await asyncio.gather(*(check(entry) for entry in candidates[:20]))
    return list_dispatches(root)


async def _refresh_one(root: str, entry: dict) -> None:
    if not entry.get('staff_binding'):
        # 旧方式下发的：项目运行时已退役，查不到也不会再有结果。没结束的标成失败一次，写明原因。
        if entry.get("status") not in _TERMINAL and entry.get("status") != "stopped":
            _update(root, entry["id"], lambda item: item.update(status="failed", error=_RETIRED, finished_at=_now(),
                    last_checked_at=_now(), last_sync_attempt_at=_now(), sync_state="current", sync_error=""))
        return
    try:
        from src.workflow.staff.dispatch import snapshot
        current = snapshot(root, entry)
    except Exception as error:  # noqa: BLE001 —— 暂时读不到：下次再查
        _update(root, entry["id"], lambda item, error=error: item.update(
            sync_state="unreachable", sync_error=str(error)[:300], last_sync_attempt_at=_now()))
        return
    if current['status'] in {'done', 'failed', 'stopped'} and not entry.get('finished_at'):
        current['finished_at'] = _now()
    _update(root, entry['id'], lambda item: item.update(**current, last_checked_at=_now(),
        last_sync_attempt_at=_now(), sync_state='current', sync_error=''))




def progress_line(item: Dict[str, Any]) -> str:
    """一句话进度：「3/5 步已落地，正在做：补单测」。没有进度就空串。"""
    progress = item.get("progress") if isinstance(item.get("progress"), dict) else None
    if not progress:
        return ""
    if not progress.get("total"):
        return f"还在拆计划：{progress.get('latest')}" if progress.get("latest") else ""
    text = f"{progress.get('landed', 0)}/{progress['total']} 步已落地"
    if progress.get("failed"):
        text += f"，{progress['failed']} 步失败"
    if progress.get("stage") == "integrated":
        text += "，集成测试通过"
    elif progress.get("stage") == "integration_failed":
        text += "，集成测试没过"
    running = [step["title"] for step in progress.get("steps") or [] if step.get("status") == "running" and step.get("title")]
    if running:
        text += "，正在做：" + "、".join(running[:2])
    return text


async def open_pr(root: str, dispatch_id: str) -> Dict[str, Any]:
    """做完的任务单开一个 draft PR（人点按钮 = 人在合并口的确认；合并仍由人在 GitHub 上做）。"""
    entry = next((item for item in _load(root) if item.get("id") == dispatch_id), None)
    if entry is None:
        raise DispatchError("没有这张任务单")
    if entry.get("pr_url"):
        return entry
    _check_pr_ready(entry)
    if entry.get('staff_binding'):
        from src.workflow.staff.dispatch import publish
        try:
            result = await asyncio.to_thread(publish, root, entry)
        except (ValueError, OSError) as error:
            raise DispatchError(str(error)) from error
        if not result.get('ok') or not result.get('url'):
            raise DispatchError(str(result.get('error') or '未返回 PR 地址')[:300])
        return _update(root, dispatch_id, lambda item: item.update(pr_url=result['url'], pr_state='opened', pr_error=''))
    raise DispatchError(_RETIRED)


def _check_pr_ready(entry: Dict[str, Any]) -> None:
    if entry.get("status") != "done" or entry.get("error"):
        raise DispatchError("只有成功做完的任务单能开 PR")
    if not str(entry.get("branch") or "").startswith("vorto/"):
        raise DispatchError("这张任务单没有交付分支")


PR_OPENING_STALE_SECONDS = 600          # 「正在开」超过这么久多半是进程重启丢了：允许再点
_PR_JOBS: set = set()                   # 持有后台任务的引用，免得被回收


def pr_confirm_id(dispatch_id: str) -> str:
    """「开 PR」按钮的回调 id：和「下发」按钮（就是任务单 id）区分开。"""
    return "dpr-" + dispatch_id[4:]


def build_dispatch_tools(root: str, *, is_tainted: Callable[[], bool] = lambda: False,
                         session: "str | Callable[[], Any]" = "",
                         confirm: Any = None) -> list:
    """常驻助理的派活工具：提议任务单、查看进度。没有登记项目时不提供。"""
    from src.agents.tool import Tool

    if not load_resident_projects():
        return []
    names = "、".join(project["name"] for project in load_resident_projects())

    async def _list(_args: dict) -> str:
        items = await refresh(root)
        if not items:
            return "还没有任务单。"
        rows = []
        for item in items[:20]:
            line = f"- [{item['status']}] {item['project']}：{item['title']}（{item['id']}）"
            if int(item.get("attempt") or 1) > 1:
                line += f" 第 {item['attempt']} 次"
            if item.get("sync_state") == "unreachable":
                line += f" 当前无法核实；上次核对：{item.get('last_checked_at') or '尚未核对'}"
            evidence = item.get("delivery_evidence")
            if isinstance(evidence, dict):
                states = {"passed": "该提交验证通过", "failed": "该提交验证失败", "stale": "验证证据已过期", "unknown": "尚无该提交的验证证据"}
                line += f" 提交 {str(evidence.get('head') or '')[:12]}：{states.get(evidence.get('verification'), '验证未知')}"
                line += "；不代表人工验收通过"
            if item["status"] in {"running", "waiting"} and progress_line(item):
                line += f" 进度：{progress_line(item)}"
            link = item.get("goal_link") if isinstance(item.get("goal_link"), dict) else {}
            if link:
                line += f" 为目标「{link.get('objective', '')[:60]}」" + (f"的标准「{link.get('criterion', '')[:60]}」" if link.get("criterion") else "")
                if item.get("goal_confirmed_at"):
                    line += "（用户已确认达成）"
            if item.get("branch"):
                line += f" 分支 {item['branch']}"
            if item.get("pr_url"):
                line += f" PR {item['pr_url']}"
            question = item.get("question")
            if item["status"] == "waiting" and isinstance(question, dict):
                options = "；".join(question.get("options") or [])
                line += f" 在问：{question.get('question', '')[:300]}" + (f"（建议选项：{options}）" if options else "")
            outcome = item.get("outcome") if isinstance(item.get("outcome"), dict) else {}
            if outcome.get("kind") == "acceptance" and outcome.get("criteria"):
                rows = outcome["criteria"]
                line += f" 验收对照（助理判断）{sum(row.get('verdict') == 'met' for row in rows)}/{len(rows)} 条对上"
            elif outcome.get("kind") == "diagnosis":
                line += f" 复盘：{str(outcome.get('diagnosis') or '')[:120]}"
                if outcome.get("draft_id"):
                    line += f"（已起草重试 {outcome['draft_id']}）"
            if item.get("error"):
                line += f" 错误：{item['error'][:120]}"
            elif item.get("result") and item["status"] == "done":
                line += f" 结果：{item['result'][-200:]}"
            rows.append(line)
        return "状态：proposed=等用户确认下发，running=在做，waiting=在等人，done=执行结束待审查，不代表验收通过，failed=失败\n" + "\n".join(rows)

    async def _stats(args: dict) -> str:
        from src.workflow.tasks.dispatch_stats import dispatch_stats, stats_text
        try:
            days = min(365, max(1, int(args.get("days") or 30)))
        except (TypeError, ValueError):
            days = 30
        return stats_text(dispatch_stats(root, datetime.now(timezone.utc), days))

    return [
        Tool("dispatch_stats",
             "派活的成绩：最近 N 天下发多少、做成多少、第一次就成的比例、重试后成的、问了用户几次、通常多久做完、"
             "验收标准对上多少。用户问「派活效果怎么样」「成功率多少」时用。",
             {"days": "统计最近几天，默认 30"}, _stats, read_only=True, operation_kind='read'),
        Tool("list_dispatches",
             "查看派出去的任务单：哪些等用户确认、在做、做完了（含结果和分支）、失败了。向用户汇报进度时先调它。",
             {}, _list, untrusted_source=True, operation_kind='read'),
    ]
