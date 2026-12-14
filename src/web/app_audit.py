"""新版 Desktop 的「审计」页：把共享审计台账投影成界面要的行。

台账（`src/gateway/audit.py`）只存元数据：工具名、打过码的参数、确认门的放行与拒绝。这里不补造台账里没有的东西：
- 工具调用归到干活的那个：会话是 ``staff:<agent>`` 的归那个 agent，其余归主助理；台账不记它成功与否，所以 ``outcome`` 是 null，不写成「完成」
- 确认门的决定：用户按的算主人，超时、预授权、系统的算系统；台账里没有对应的任务、频道与审批卡，这几栏留空
- 事件和 Hook 行是内部记录，不列
- 「等待中」只看实时确认（审批页），台账里没有正在等的调用，所以筛「等待中」时是空的
- 管理动作（ADR-039 决定 7）：改设置、管身份组和成员、发邀请，由路由记成 ``admin_action`` 事件，列成「谁做了什么」

分两部分（决定 7）：管理动作是「团队审计」，持有「看审计」的成员看得到；工具调用和确认门的决定是「所有者个人」，
参数里有主人对话里的路径和命令，台账也分不出哪些发生在团队频道里，所以只给所有者看。
"""
from __future__ import annotations

import csv
import io
import json
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from src.gateway.audit import append_audit, audit_snapshot, entries_between

TOOL_CALL = "tool.call"
ADMIN_EVENT = "admin_action"                # 与 routers/app_api/_common.py 的 ADMIN_AUDIT_EVENT 同名
OUTCOMES = frozenset({"done", "failed", "refused", "pending"})
ACTOR_TYPES = frozenset({"person", "agent", "system"})
KINDS = frozenset({"tool", "change"})
MAX_LIMIT = 100
DEFAULT_LIMIT = 50
_READ = 500                       # 台账一次最多读这么多行（`audit_snapshot` 的上限）
_PERSON_SOURCES = frozenset({"user", "unknown"})
EXPORT_FORMATS = frozenset({"csv", "jsonl"})
EXPORT_MAX_ROWS = 100_000          # 一次最多导出这么多条，多了让人缩短时间段
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CSV_COLUMNS = ("id", "at", "actorType", "actorId", "actorName", "action", "targetType", "targetId", "outcome", "details")


class AuditQueryError(ValueError):
    pass


def _base(entry: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": entry["id"], "at": entry["ts"], "runId": None, "channelId": None, "channel": None,
            "onBehalfOf": None, "approval": None, "secret": None}


def _tool_row(entry: Dict[str, Any], agent: Dict[str, Any]) -> Dict[str, Any]:
    details: Dict[str, Any] = {}
    if entry.get("args"):
        details["input"] = entry["args"]
    return {**_base(entry), "actor": {"type": "agent", **agent}, "action": TOOL_CALL,
            "target": {"type": "tool", "id": entry.get("tool") or None}, "details": details, "outcome": None}


def _decision_row(entry: Dict[str, Any], owner: Dict[str, Any]) -> Dict[str, Any]:
    if entry.get("approval_outcome") == "expired" or entry.get("decision_source") == "timeout":
        action = "approval.expired"
    else:
        action = "approval.approved" if entry.get("decision") == "allowed" else "approval.refused"
    # 旧记录没有 decision_source：那时确认门只问人
    source = entry.get("decision_source", "user")
    actor = ({"type": "person", **owner} if source in _PERSON_SOURCES and action != "approval.expired"
             else {"type": "system", "id": None, "name": None})
    details: Dict[str, Any] = {"operation": entry.get("operation") or ""}
    if entry.get("tainted"):
        details["tainted"] = True
    for key in ("operation_kind", "risk", "approval_scope"):
        if entry.get(key) and entry[key] != "unknown":
            details[key] = entry[key]
    return {**_base(entry), "actor": actor, "action": action, "target": {"type": "approval", "id": None},
            "details": details, "outcome": None}


def _admin_row(entry: Dict[str, Any], people: Dict[str, str]) -> Optional[Dict[str, Any]]:
    data = entry.get("data") or {}
    action, actor = str(data.get("action") or ""), str(data.get("actor") or "")
    if "." not in action or not actor:
        return None
    target = data.get("target") if isinstance(data.get("target"), dict) else {}
    details: Dict[str, Any] = {"item": str(data.get("item") or "")}
    if action == "role.permission_set" and target.get("row"):
        details["row"] = str(target["row"])
    for key in ("export", "retention"):               # 导出审计（时间段、格式、条数）、改保留期限（从几个月到几个月）
        if isinstance(data.get(key), dict):
            details[key] = data[key]
    return {**_base(entry), "actor": {"type": "person", "id": actor, "name": people.get(actor)}, "action": action,
            "target": {"type": action.split(".", 1)[0], "id": next(iter(target.values()), None)},
            "details": details, "outcome": "done"}


def _project(entries: List[Dict[str, Any]], owner: Dict[str, Any], agent: Dict[str, Any],
             agents: Dict[str, Dict[str, Any]], *, personal: bool, people: Dict[str, str]) -> List[Dict[str, Any]]:
    rows = []
    for entry in entries:
        if entry["category"] == "event" and entry.get("event") == ADMIN_EVENT:
            row = _admin_row(entry, people)
            if row is not None:
                rows.append(row)
        elif not personal:
            continue                              # 团队审计只有管理动作
        elif entry["category"] == "tool":
            session = str(entry.get("session") or "")
            who = agent
            if session.startswith("staff:"):
                handle = session[len("staff:"):]
                who = agents.get(handle) or {"id": None, "name": handle}     # 删掉的 agent 也不算到主助理头上
            rows.append(_tool_row(entry, who))
        elif entry["category"] == "decision":
            rows.append(_decision_row(entry, owner))
    return rows


def _rows(root: str, owner: Dict[str, Any], agent: Dict[str, Any], agents: Dict[str, Dict[str, Any]], *,
          personal: bool = True, people: Optional[Dict[str, str]] = None) -> tuple[List[Dict[str, Any]], str]:
    snapshot = audit_snapshot(root, _READ)        # 新的在前
    return _project(snapshot["entries"], owner, agent, agents, personal=personal, people=people or {}), \
        snapshot["status"]


def _filter(rows: List[Dict[str, Any]], *, actor_type: str = "", actor_id: str = "", via: str = "",
            outcome: str = "", kind: str = "") -> List[Dict[str, Any]]:
    if actor_type:
        rows = [row for row in rows if row["actor"]["type"] == actor_type]
    if actor_id:
        rows = [row for row in rows if row["actor"]["id"] == actor_id]
    if via:
        rows = [row for row in rows if row["actor"]["type"] == "agent" and row["actor"]["id"] == via]
    if outcome:
        wanted = set(outcome.split(","))
        rows = [row for row in rows if row["outcome"] in wanted]
    if kind:
        rows = [row for row in rows if (row["action"] == TOOL_CALL) == (kind == "tool")]
    return rows


def check_query(*, actor_type: str = "", outcome: str = "", kind: str = "", limit: Optional[int] = None) -> None:
    if actor_type and actor_type not in ACTOR_TYPES:
        raise AuditQueryError("actorType 只能是 person、agent 或 system")
    if kind and kind not in KINDS:
        raise AuditQueryError("kind 只能是 tool 或 change")
    if outcome and not set(outcome.split(",")) <= OUTCOMES:
        raise AuditQueryError("outcome 只能是 done、failed、refused、pending")
    if limit is not None and not 1 <= limit <= MAX_LIMIT:
        raise AuditQueryError(f"limit 要在 1 到 {MAX_LIMIT} 之间")


def page(root: str, *, owner: Dict[str, Any], agent: Dict[str, Any], actor_type: str = "", actor_id: str = "",
         via: str = "", outcome: str = "", waiting: bool = False, kind: str = "", before: str = "",
         limit: Optional[int] = None, agents: Optional[Dict[str, Dict[str, Any]]] = None,
         personal: bool = True, people: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """一页审计行，新的在前；``next`` 是下一页的 ``before``。``status`` 为 partial 时台账有读不全的地方。

    ``personal`` 为假时只有团队审计（管理动作），给持有「看审计」的成员；``people`` 是人的 id 到名字。"""
    check_query(actor_type=actor_type, outcome=outcome, kind=kind, limit=limit)
    rows, status = _rows(root, owner, agent, agents or {}, personal=personal, people=people)
    rows = [] if waiting else _filter(rows, actor_type=actor_type, actor_id=actor_id, via=via, outcome=outcome,
                                      kind=kind)
    if before:
        ids = [row["id"] for row in rows]
        rows = rows[ids.index(before) + 1:] if before in ids else []
    size = limit or DEFAULT_LIMIT
    return {"rows": rows[:size], "next": rows[size - 1]["id"] if len(rows) > size else None, "status": status}


def export_range(since: str, until: str, *, today: Optional[date] = None) -> tuple[str, str]:
    """核对导出的时间段：``YYYY-MM-DD``，含两头，按 UTC；不给就是最近 30 天。"""
    end = today or datetime.now(timezone.utc).date()
    since = since or (end - timedelta(days=29)).isoformat()
    until = until or end.isoformat()
    for value in (since, until):
        if not _DAY.match(value):
            raise AuditQueryError("时间段要写成 YYYY-MM-DD")
        try:
            date.fromisoformat(value)
        except ValueError as error:
            raise AuditQueryError("时间段里有不存在的日期") from error
    if since > until:
        raise AuditQueryError("开始日期不能晚于结束日期")
    return since, until


def _cell(value: Any) -> str:
    """CSV 单元格。以 = + - @ 或制表、回车开头的加一个单引号：表格软件会把它们当公式执行，
    而工具参数、成员名字都可能是别人写的（CSV 注入）。"""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _csv(rows: List[Dict[str, Any]]) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(CSV_COLUMNS)
    for row in rows:
        actor, target = row["actor"], row["target"]
        writer.writerow([_cell(item) for item in (
            row["id"], row["at"], actor.get("type"), actor.get("id"), actor.get("name"), row["action"], target.get("type"),
            target.get("id"), row["outcome"],
            json.dumps(row["details"], ensure_ascii=False, sort_keys=True) if row["details"] else "")])
    return ("\ufeff" + out.getvalue()).encode("utf-8")      # 带 BOM，Excel 才认得出中文


def _jsonl(rows: List[Dict[str, Any]]) -> bytes:
    return "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows).encode("utf-8")


def export(root: str, *, owner: Dict[str, Any], agent: Dict[str, Any], fmt: str, since: str, until: str,
           actor_type: str = "", actor_id: str = "", via: str = "", outcome: str = "", kind: str = "",
           agents: Optional[Dict[str, Dict[str, Any]]] = None, personal: bool = True,
           people: Optional[Dict[str, str]] = None, today: Optional[date] = None) -> Dict[str, Any]:
    """导出一段时间里的审计（主人 2026-12-14 定：CSV 与 JSON Lines 都给，谁能看就能导出）。

    范围和审计页一样：``personal`` 为假时只有团队审计。行与审计页同一套投影，旧的在前；筛选条件同审计页
    （「等待中」不适用，导出的是台账里已经记下的）。返回 ``body``（字节）、``rows`` 条数、时间段和
    ``status``：``truncated`` 是超过 ``EXPORT_MAX_ROWS`` 截断了，``partial`` 是台账有读不全的地方。"""
    if fmt not in EXPORT_FORMATS:
        raise AuditQueryError("format 只能是 csv 或 jsonl")
    check_query(actor_type=actor_type, outcome=outcome, kind=kind)
    since, until = export_range(since, until, today=today)
    entries, status = entries_between(root, since, until, limit=EXPORT_MAX_ROWS)
    rows = _filter(_project(entries, owner, agent, agents or {}, personal=personal, people=people or {}),
                   actor_type=actor_type, actor_id=actor_id, via=via, outcome=outcome, kind=kind)
    return {"body": _csv(rows) if fmt == "csv" else _jsonl(rows), "rows": len(rows), "since": since,
            "until": until, "status": status}


def record(root: str, actor: str, *, by_member: bool, action: str, extra: Dict[str, Any]) -> None:
    """审计本身的管理动作（导出、改保留期限）记进团队审计，格式同 routers/app_api/_common 的管理动作。
    只记元数据：导出记时间段、格式、条数，不记导出的内容。"""
    append_audit(root, {"category": "event", "event": ADMIN_EVENT, "session": "app", "data": {
        "actor": actor, "byMember": by_member, "item": "space.view_audit", "action": action, **extra}},
        durable=True)
