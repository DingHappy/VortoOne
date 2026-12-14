"""所有者转让的预检：还有哪些事在以所有者的身份跑（ADR-039 第 3 步，docs/MULTI_ADMIN_TRANSFER_DESIGN.md 第 4 节第 4 项）。

转让前这些都要先停，命令才往下走；不做「自动改成新所有者的身份继续跑」——那等于替新所有者批准了他没看过的事。

「以所有者的身份」的判据和执行时一致：没记成员发起人的任务与例行工作按所有者权限跑（``workflow/staff/initiators``）。
Mission 的每一步都以所有者的身份派活，没收尾的都算。所有者自己连的电脑（不是成员配对的）也算。
还没批完的 agent 与岗位批准也算：那是等所有者拍板的事。

只读：不建文件、不改任何记录。哪一处读不了，就按「说不清」拦下，不当成没有。
"""
from __future__ import annotations

from typing import Any, Dict, List

from src.utils.state_dir import state_dir

KINDS = ("routines", "missions", "tasks", "computers", "approvals")


def _member_record(value: Any) -> bool:
    return isinstance(value, dict) and value.get("kind") == "member" and isinstance(value.get("id"), str) \
        and bool(value["id"])


def _routines(root: str) -> List[Dict[str, str]]:
    from src.workflow.staff.routines import Routines

    found = []
    for item in Routines(root).list():
        if item.get("retired") or not item.get("enabled"):
            continue
        if isinstance(item.get("initiator"), str) and item["initiator"]:
            continue                       # 例行工作记的是成员 id（登记处读入时已核对格式）
        found.append({"id": str(item.get("id", "")), "name": str(item.get("name", ""))})
    return found


def _missions(root: str) -> List[Dict[str, str]]:
    from src.workflow.members.channel_history import ChannelHistory

    history = ChannelHistory(state_dir(root) / "members", "")
    with history.database() as conn:
        if conn is None:
            return []
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if not {"mission_runs", "mission_drafts"} <= tables:
            return []
        rows = conn.execute(
            "SELECT run.mission_id, draft.title, run.status FROM mission_runs AS run"
            " JOIN mission_drafts AS draft ON draft.id = run.mission_id"
            " WHERE run.status IN ('active', 'paused', 'awaiting_close') ORDER BY draft.created, run.mission_id")
        return [{"id": row[0], "name": row[1], "status": row[2]} for row in rows]


def _tasks(root: str) -> List[Dict[str, str]]:
    from src.workflow.tasks.tasks import ACTIVE_TASK, TaskLedger

    found = []
    for task in TaskLedger(root).list():
        if task.status not in ACTIVE_TASK:
            continue
        initiator = (task.collaboration.get("dispatch") or {}).get("initiator") \
            if isinstance(task.collaboration, dict) else None
        if _member_record(initiator):
            continue                       # 成员发起的，按他自己的权限跑，不随所有者换人
        found.append({"id": task.id, "name": task.kind, "status": task.status})
    return found


def _computers(root: str) -> List[Dict[str, str]]:
    from src.gateway.connected_computers import ConnectedComputers

    computers = ConnectedComputers(root)
    if not computers.path.exists() and not computers.path.is_symlink():
        return []
    return [{"id": str(item.get("connector_id", "")), "name": str(item.get("name", ""))}
            for item in computers.list() if item.get("active")]


def _approvals(root: str) -> List[Dict[str, str]]:
    """还没批完的 agent 与岗位批准：要所有者拍板的事不留给新人替前任拍。"""
    from src.workflow.staff.approvals import StaffApprovals

    if not (state_dir(root) / "staff" / "proposals.json").exists():
        return []
    return [{"id": str(item.get("id", "")), "name": str(item["snapshot"].get("kind", "")), "status": item["status"]}
            for item in StaffApprovals(root).list() if item.get("status") in {"pending", "applying", "cancelling"}]


_READERS = {"routines": _routines, "missions": _missions, "tasks": _tasks, "computers": _computers,
            "approvals": _approvals}


def running_as_owner(root: str) -> Dict[str, Any]:
    """还在以所有者身份跑的事，按类列出。``clear`` 为真才能往下转让；读不了的类记进 ``unreadable``，也算没清。"""
    found: Dict[str, Any] = {}
    unreadable: List[str] = []
    for kind in KINDS:
        try:
            found[kind] = _READERS[kind](root)
        except Exception:                   # noqa: BLE001 - 读不了就拦下，不当成「没有」
            found[kind] = []
            unreadable.append(kind)
    return {**found, "unreadable": unreadable,
            "clear": not unreadable and not any(found[kind] for kind in KINDS)}
