"""Create member-scoped board tasks from a verified team message."""
from __future__ import annotations

import json
from contextlib import contextmanager
from hashlib import sha256

from src.web import app_board, app_channels, app_members
from src.workflow.board.store import Board, MAX_DESCRIPTION
from src.workflow.members.registry import Missing, Refused
from src.workflow.tasks.tasks import TASK_STATE_LOCK, TaskLedger, is_private_channel_draft

_STATES = {"queued": "todo", "running": "in_progress", "blocked": "in_progress", "paused": "in_progress",
           "done": "done", "failed": "failed", "interrupted": "failed", "cancelled": "canceled"}


@contextmanager
def _source(root, service, actor, channel_id, message_id):
    if not app_board.can_edit(root, actor):
        raise Refused("你没有编辑看板的权限")
    may_assign = actor.is_owner or "assign_work" in app_members.permission_keys(root, actor)
    agents = app_channels.channel_agents(root) if may_assign else {}
    if actor.is_member:
        agents = {key: row for key, row in agents.items() if row["joinable"]
                  and app_members.usable_level(root, key, actor) != "none"}
    with service.registry._locked_state() as state:
        channel, access = service._find(state, actor, channel_id, archived=False, joined=True, permission="post")
        if not app_board.can_edit(root, actor):
            raise Refused("你没有编辑看板的权限")
        with service.history.database() as conn:
            row = service.history.find(conn, channel_id, message_id)
        roster = {(person["type"], person["id"]): person["name"] for person in service._people(state, channel)}
        staff = {}
        if "talk_to_agents" in access.permissions and (actor.is_owner or "assign_work" in app_members.permission_keys(root, actor)):
            for handle in (channel.get("agents") or {}):
                agent = agents.get(handle)
                if agent and agent["joinable"]:
                    roster[("agent", agent["id"])] = agent["name"]
                    staff[agent["id"]] = handle
        source = {"type": "message", "channelId": channel_id, "messageId": row["id"], "threadId": row["thread"]}
        yield source, row["body"], roster, staff


def candidates(root, service, actor, channel_id, message_id):
    with _source(root, service, actor, channel_id, message_id) as (_, _, roster, _):
        return {"candidates": [{"type": kind, "id": key, "name": name} for (kind, key), name in roster.items()]}


def reserve(root, service, actor, channel_id, message_id, client_id, body):
    fingerprint = sha256(json.dumps([channel_id, message_id, body], sort_keys=True).encode()).hexdigest()
    board = Board(root)
    target = body["assignee"]
    with _source(root, service, actor, channel_id, message_id) as (source, text, roster, _):
        if (target["type"], target["id"]) not in roster:
            raise Refused("这位负责人不在频道里，或你无法分派给他")
        fields = body if body["description"].strip() else {**body, "description": text.replace("\0", "")[:MAX_DESCRIPTION]}
        return board.create_from_message(app_board._actor_of(actor), fields, source,
                                         client_id=client_id, fingerprint=fingerprint)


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
    linked = (where.get("issueId") == issue_id and where.get("id") == app_board.message_channel(issue)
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


def launch(root, service, actor, issue, submission):
    """Runs on the event loop thread to enqueue in the existing staff pool."""
    from src.gateway.audit import append_audit
    from src.scheduling.staff_runner import get_staff_service
    from src.workflow.home_identity import ensure_home_identity

    board = Board(root)
    issue_id, task_id = issue["id"], submission["task_id"]
    source = issue["source"]
    channel_id, message_id = source["channelId"], source["messageId"]
    with TASK_STATE_LOCK:
        saved = board.message_task(issue_id)
        if saved is None or saved["task_id"] != task_id or saved["submitted"] or not saved["follow_dispatch"]:
            return
        existing = TaskLedger(root).load(task_id)
        if existing is not None:
            sync(root, existing)
            return
        try:
            current = board.issue(issue_id)
            if current["assignee"] != issue["assignee"]:
                return
            with _source(root, service, actor, channel_id, message_id) as (_, text, _, staff):
                handle = staff.get(current["assignee"]["id"])
                if handle is None:
                    raise Refused("你无法分派给这个智能体")
            where = {"id": channel_id, "actorId": actor.id, "privateDraft": True, "issueId": issue_id}
            if actor.is_owner:
                where["ownerIdentity"] = ensure_home_identity(root)

            def audit():
                return append_audit(root, {"category": "decision", "decision": "allowed",
                    "decision_source": "user" if actor.is_owner else "member", "operation_kind": "execute",
                    "operation": "从频道消息分派任务", "channel": channel_id, "message": message_id,
                    "initiator": actor.id, "task": task_id, "agent": handle}, durable=True)

            assignment = "根据任务说明和验收项完成工作。原频道消息只用于理解任务背景。"
            prompt = app_board.handoff_text(current)[:2900] + "\n\n原频道消息：\n" + text[:1000]
            task = get_staff_service(root).assign_channel_draft(
                f"private-channel-draft:{task_id}",
                {"member": handle, "prompt": prompt.replace("\0", "").strip(),
                 "acceptance": [assignment], "delivery": "review"},
                task_id=task_id, initiator=actor.id if actor.is_member else None, channel=where, audit=audit,
            )
        except (Refused, Missing, LookupError, OSError, ValueError):
            board.message_task_progress(issue_id, task_id, "failed")
            return
        sync(root, task)


def sync(root, task):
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
