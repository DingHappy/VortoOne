"""Read and recheck the shared evidence used by an existing channel task."""
from __future__ import annotations

from src.agents.principal import OWNER, Principal
from src.utils.ids import workspace_owner_id
from src.workflow.members.registry import Refused
from src.workflow.staff.initiators import initiator_of


class ChannelEvidenceChanged(ValueError):
    def __init__(self):
        super().__init__("团队共享依据已更新，请按当前版本重新核对后继续。")


def context_actor(root, task):
    """Restore the original member or the workspace owner who commissioned the task."""
    dispatch = task.collaboration["dispatch"]
    actor = initiator_of(task) or Principal(OWNER, workspace_owner_id(root), root)
    requester = dispatch.get("channel_mention_by")
    if requester is not None and requester != actor.id:
        raise Refused("任务的发起身份已变化")
    return actor


def active_work_scope(root, task, project) -> str | None:
    """After channel admission only. No Board work pointer means no import reuse."""
    import hashlib
    import json
    import os
    import sqlite3
    from src.workflow.board.store import Board

    dispatch = task.collaboration["dispatch"]
    where = dispatch.get("channel") or {}
    actor = dispatch.get("channel_mention_by")
    if (not actor or dispatch.get("channel_mention_agent") or dispatch.get("mission")
            or dispatch.get("channel_expectation") != "result" or where.get("privateDraft")
            or not where.get("id") or not where.get("thread") or not dispatch.get("member")):
        return None
    try:
        current = Board(root).read_intake(task.id, where["id"])
        # For in_progress only, read_intake requires this exact running task.
        if not current or current["state"] != "in_progress":
            return None
        binding = [os.path.realpath(root), project, actor, dispatch["member"], dispatch.get("member_revision"),
                   dispatch.get("role"), dispatch.get("role_revision"), where["id"], where["thread"],
                   current["issueId"]]
        return hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return None


def load_context(root, task, work, *, full_spec):
    from src.workflow.members.team_context import read_context, render_context

    dispatch = task.collaboration["dispatch"]
    where = dispatch.get("channel") or {}
    if not where.get("id") or (where.get("privateDraft") and not where.get("issueId")):
        return task, ""
    context = read_context(root, context_actor(root, task), where, full_spec=full_spec, legacy_handoff=True,
                           exclude_decision_task_id=task.id if dispatch.get("mission") else None)
    number = task.collaboration["round"]
    receipt = {"round": number, "version": context["evidenceVersion"]}
    task = work.update_staff_action(task.id, number, lambda current: current.collaboration.update(sharedContext=receipt))
    return task, render_context(context)


def require_current_context(root, task, *, state=None, successor=None):
    """Before returning or publishing, check that the originally read evidence is still valid."""
    from src.workflow.members.team_context import read_context

    collaboration = task.collaboration or {}
    dispatch = collaboration.get("dispatch") or {}
    where = dispatch.get("channel") or {}
    if not where.get("id") or (where.get("privateDraft") and not where.get("issueId")):
        return
    receipt = collaboration.get("sharedContext")
    # Older completed tasks have no read receipt. Their explicit version bindings still apply.
    if receipt is None and not any(where.get(key) for key in ("specId", "deliveryId", "issueId")):
        return
    if successor is not None and (task.status != "done" or successor["task"] != task.id or not receipt):
        raise ChannelEvidenceChanged()
    try:
        context = read_context(root, context_actor(root, task), where, full_spec=False, state=state, legacy_handoff=True,
                               successor=successor,
                               exclude_decision_task_id=task.id if dispatch.get("mission") else None)
    except ValueError as error:
        raise ChannelEvidenceChanged() from error
    if receipt is not None and (not isinstance(receipt, dict) or receipt.get("round") != collaboration.get("round")
                                or receipt.get("version") != context["evidenceVersion"]):
        raise ChannelEvidenceChanged()
