"""Keep a message-linked board issue and its staff execution consistent."""
from __future__ import annotations

from typing import Any, Dict

from src.workflow.board.store import Board
from src.workflow.tasks.tasks import TASK_STATE_LOCK, TaskLedger, is_private_channel_draft

_STATES = {"queued": "todo", "running": "in_progress", "blocked": "in_progress", "paused": "in_progress",
           "done": "done", "failed": "failed", "interrupted": "failed", "cancelled": "canceled"}


def message_channel(issue: Dict[str, Any]) -> str | None:
    from src.workflow.members.channels import is_team_channel

    source = issue.get("source") or {}
    channel_id = source.get("channelId") if source.get("type") == "message" else None
    return channel_id if isinstance(channel_id, str) and is_team_channel(channel_id) else None


def task_origin(task):
    if task is None or task.kind != "delegation" or not is_private_channel_draft(task):
        return {}
    where = task.collaboration["dispatch"]["channel"]
    return where if isinstance(where.get("issueId"), str) else {}


def dispatch_view(board, issue, *, submission=None, include_result=False):
    issue_id = issue["id"]
    job = submission if submission is not None else board.message_task(issue_id)
    if not job or not job["task_id"]:
        return None
    task_id = job["task_id"]
    task = TaskLedger(board.root).load(task_id)
    where = task_origin(task)
    linked = (where.get("issueId") == issue_id and where.get("id") == message_channel(issue)
              and where.get("actorId") == job["actor_id"] and isinstance(task.status, str))
    state = _STATES.get(task.status, job["state"]) if linked else job["state"]
    result = {"taskId": task_id, "state": state}
    if state == "failed":
        result["errorCode"] = "dispatch_failed"
    if linked and state == "done" and include_result:
        text = str(task.result or "").replace("\0", "").strip()
        if text:
            result["result"] = text[:20000]
    return result


def launch_message_task(board, issue, task_id, start):
    """Enqueue at most one execution for the reserved issue and retain its current state."""
    issue_id = issue["id"]
    with TASK_STATE_LOCK:
        saved = board.message_task(issue_id)
        if saved is None or saved["task_id"] != task_id or saved["submitted"] or not saved["follow_dispatch"]:
            return
        existing = TaskLedger(board.root).load(task_id)
        if existing is not None:
            sync_message_task(board.root, existing)
            return
        try:
            current = board.issue(issue_id)
            if current["assignee"] != issue["assignee"]:
                return
            task = start(current)
        except (LookupError, OSError, ValueError):
            board.message_task_progress(issue_id, task_id, "failed")
            return
        sync_message_task(board.root, task)


def sync_message_task(root, task):
    """Project the latest durable lifecycle state instead of a potentially stale callback."""
    issue_id = task_origin(task).get("issueId")
    if not issue_id:
        return
    with TASK_STATE_LOCK:
        latest = TaskLedger(root).load(task.id)
        if task_origin(latest).get("issueId") == issue_id and isinstance(latest.status, str) and (
            state := _STATES.get(latest.status)
        ) is not None:
            Board(root).message_task_progress(issue_id, task.id, state)
