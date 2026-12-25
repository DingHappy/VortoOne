"""Human task handoffs shared by the native board and paired desktops."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext

from src.workflow.board.store import BoardError, WorkChanged
from src.workflow.members.registry import MemberRegistry, Refused
from src.workflow.tasks.tasks import TASK_STATE_LOCK


@contextmanager
def actor_access(board, who, *, write: bool):
    """Keep the roster stable until commit. Board writers take the ledger lock first."""
    with (TASK_STATE_LOCK if write else nullcontext()), MemberRegistry(board.root).while_actor_current(who) as state:
        yield state


def audience_includes(issue, who) -> bool:
    """Manual issues follow the board audience. Channel issues require a separate live channel check."""
    audience = issue.get("audience") or {}
    people = [(issue.get("createdBy") or {}).get("id"), (issue.get("assignee") or {}).get("id")]
    return audience.get("mode") == "everyone" or who.id in (audience.get("userIds") or []) or who.id in people


def _actor_of(who):
    return {"type": "person", "id": who.id}


def may_review(issue, who, assigned_by, approves):
    me = _actor_of(who)
    # An assignee cannot approve work sent by someone else, even with a general approval role.
    if issue["assignee"] == me:
        return assigned_by == me and issue["createdBy"] == me
    return assigned_by == me or approves


def actions_for(issue, who, meta, edit, approves):
    if not edit:
        return []
    assigned_by, protected = meta
    actions = ["comment"]
    if protected or (issue["assignee"] or {}).get("type") != "person":
        return actions
    stage = issue["status"]
    if stage in ("todo", "in_progress") and issue["assignee"] == _actor_of(who):
        actions += ["start" if stage == "todo" else "submit", "criterion"]
    if stage == "in_review" and may_review(issue, who, assigned_by, approves):
        actions += ["accept", "return", "criterion"]
    return actions


def describe_workbench(board, who, rows, *, edit: bool, approves: bool = False):
    if not rows:
        return
    meta = board.workbench_meta(rows)
    for row in rows:
        context = meta[row["id"]]
        row["assignedBy"] = context[0]
        row["workbenchActions"] = actions_for(row, who, context, edit, approves)


def apply_workbench_action(board, who, issue_id, body, *, authorize_scope, edit: bool, approves: bool = False):
    """Recheck the transport's audience and the current task action inside the board write."""
    body = dict(body)
    action = body.get("action")
    base = {"action", "expectedUpdatedAt"}
    if action == "criterion":
        base |= {"text", "criterionId", "done"}
        if (type(body.get("done")) is not bool or not isinstance(body.get("criterionId"), str)
                or not isinstance(body.get("text"), str) or not body["text"]):
            raise BoardError("验收项有误")
    elif action in ("comment", "return") or (action == "submit" and "text" in body):
        base.add("text")
        text = body.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > 2000 or "\0" in text:
            raise BoardError("请填写 1 至 2000 字反馈")
        body["text"] = text.strip()
    elif action not in ("start", "submit", "accept"):
        raise BoardError("不支持的任务操作")
    if set(body) != base or not isinstance(body.get("expectedUpdatedAt"), str) or not body["expectedUpdatedAt"]:
        raise BoardError("请核对任务操作和版本")

    def authorize(issue, meta):
        authorize_scope(issue, body)
        if issue["updatedAt"] != body["expectedUpdatedAt"]:
            raise WorkChanged("任务已变化，请刷新后再操作")
        if action not in actions_for(issue, who, meta, edit, approves):
            raise Refused("你不能对这项任务执行该操作")

    return board.workbench_action(issue_id, _actor_of(who), body, authorize)
