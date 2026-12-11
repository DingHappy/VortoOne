"""Keep a message-linked board issue and its staff execution consistent."""
from __future__ import annotations

from hashlib import sha256
from typing import Any, Dict

from src.workflow.board.store import Board
from src.workflow.tasks.tasks import TASK_STATE_LOCK, TaskLedger, is_private_channel_draft

_STATES = {"queued": "todo", "running": "in_progress", "blocked": "paused", "paused": "paused",
           "done": "in_review", "failed": "failed", "interrupted": "failed", "cancelled": "canceled"}
_PEER_SETTLED = {"done", "failed", "cancelled", "interrupted"}


def work_state(task):
    # A non-empty answer is a submission, including when the agent asks for more information.
    if task.status == "done" and task.collaboration.get("review") == "accepted":
        return "done"
    return _STATES.get(task.status)


def peer_id(task_id, revision):
    """One additional reader per submission. Replays and restarts resolve to the same ledger entry."""
    return "task-peer-" + sha256(f"{task_id}:{revision}".encode()).hexdigest()[:32]


def peer_for(root, task, revision):
    peer = TaskLedger(root).load(peer_id(task.id, revision), strict_io=True)
    if peer is not None and (not task_origin(task) or task_origin(peer) != task_origin(task)
                             or peer.collaboration["dispatch"]["member"] == task.collaboration["dispatch"]["member"]):
        raise ValueError("复核记录与当前工作不匹配")
    return peer


def draft_context(root, task):
    """Read only the assigned version or the previous submission and its feedback, never channel history."""
    where = task_origin(task)
    if not where:
        return {}
    job = Board(root).message_task(where["issueId"])
    if not job or not job["follow_dispatch"] or job["actor_id"] != where["actorId"]:
        raise ValueError("工作已移交或停止")
    if job["task_id"] != task.id:
        primary = TaskLedger(root).load(job["task_id"], strict_io=True)
        if (task_origin(primary) != where or work_state(primary) != "in_review"
                or peer_id(primary.id, primary.collaboration["round"]) != task.id
                or primary.collaboration["dispatch"]["member"] == task.collaboration["dispatch"]["member"]):
            raise ValueError("待复核的版本已变化")
        revision = primary.collaboration["round"]
        result = {"submission": primary.result, "version": revision}
        if note := next((message["body"] for message in reversed(primary.collaboration["messages"])
                         if message["round"] == revision and message["kind"] == "followup"), ""):
            result["requestedChanges"] = note
        return result
    revision = task.collaboration["round"]
    if revision == 1:
        return {}
    messages = task.collaboration["messages"]
    peer = peer_for(root, task, revision - 1)
    return {
        "previousSubmission": next((m["body"] for m in reversed(messages)
                                    if m["round"] == revision - 1 and m["kind"] == "submitted"), ""),
        "requestedChanges": next((m["body"] for m in reversed(messages)
                                  if m["round"] == revision and m["kind"] == "followup"), ""),
        "peerFeedback": peer.result if peer and peer.status == "done" else "",
    }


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


def _past_submissions(root, task):
    messages = task.collaboration["messages"]
    changes = {item["round"] - 1: item["body"] for item in messages if item["kind"] == "followup"}
    for item in messages:
        version = item["round"]
        if item["kind"] != "submitted" or version >= task.collaboration["round"]:
            continue
        peer = peer_for(root, task, version)
        row = {"revision": version, "result": item["body"], "requestedChanges": changes.get(version, "")}
        if peer and peer.status == "done":
            row["peer"] = {"handle": peer.collaboration["dispatch"]["member"], "result": peer.result}
        yield row


def dispatch_view(board, issue, *, submission=None, include_result=False, include_history=False, include_binding=False):
    issue_id = issue["id"]
    job = submission if submission is not None else board.message_task(issue_id)
    if not job or not job["task_id"]:
        return None
    task_id = job["task_id"]
    task = TaskLedger(board.root).load(task_id)
    where = task_origin(task)
    linked = (where.get("issueId") == issue_id and where.get("id") == message_channel(issue)
              and where.get("actorId") == job["actor_id"] and isinstance(task.status, str))
    state = (work_state(task) or job["state"]) if linked else job["state"]
    result = {"taskId": task_id, "state": state}
    if linked and include_binding and where.get("specId"):
        result["specId"] = where["specId"]
    if state == "failed":
        result["errorCode"] = "dispatch_failed"
    if linked and include_history and task.collaboration["round"] > 1:
        result["history"] = list(_past_submissions(board.root, task))
    if linked and state in ("in_review", "done") and include_result:
        result["revision"] = task.collaboration["round"]
        text = str(task.result or "").replace("\0", "").strip()
        if text:
            result["result"] = text[:20000]
        if peer := peer_for(board.root, task, result["revision"]):
            result["peer"] = {"handle": peer.collaboration["dispatch"]["member"],
                              "state": "done" if peer.status == "done" else work_state(peer)}
            if peer.status == "done":
                result["peer"]["result"] = peer.result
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
    where = task_origin(task)
    issue_id = where.get("issueId")
    if not issue_id:
        return
    with TASK_STATE_LOCK:
        latest = TaskLedger(root).load(task.id)
        if task_origin(latest).get("issueId") == issue_id and isinstance(latest.status, str) and (
            state := work_state(latest)
        ) is not None:
            Board(root).message_task_progress(issue_id, task.id, state, revision=latest.collaboration["round"])
    from src.utils.ids import workspace_owner_id
    from src.workflow.members import inbox_events
    inbox_events.notify_members(root, (workspace_owner_id(root), where.get("actorId")))


def submitted_task(root, issue_id, channel_id, job, task_id, revision):
    """Resolve the same task/revision for review actions and for their inbox projection."""
    from src.workflow.board.store import WorkChanged

    if not job or not job["follow_dispatch"] or job["task_id"] != task_id:
        raise WorkChanged("工作已移交或发生了变化，请刷新")
    task = TaskLedger(root).load(task_id, strict_io=True)
    where = task_origin(task)
    if (where.get("issueId") != issue_id or where.get("id") != channel_id
            or where.get("actorId") != job["actor_id"] or task.status != "done"
            or task.collaboration["round"] != revision):
        raise WorkChanged("交付版本已变化，请刷新")
    return task


def peer_in_progress(peer):
    return bool(peer and peer.status not in _PEER_SETTLED)


def require_review_basis(root, actor, task):
    """A linked review stays on the approved handoff recorded for its submission."""
    from src.workflow.board.store import WorkChanged
    from src.workflow.members.registry import Damaged, Missing
    from src.workflow.members.team_context import read_context

    where = task_origin(task)
    if not (where.get("specId") or where.get("message")):
        return None
    try:
        binding = {**where, "workTaskId": task.id, "workRevision": task.collaboration["round"]}
        context = read_context(root, actor, binding, full_spec=False)
        if not where.get("specId"):
            return None
        basis = context["facts"].get("approvedHandoff")
        if not isinstance(basis, dict) or basis.get("id") != where["specId"]:
            raise ValueError("规格版本已变化")
        return basis
    except Damaged:
        raise
    except (Missing, ValueError) as error:
        raise WorkChanged("本次提交的来源或批准规格已变化，请重新确认工作依据。") from error


def review_message_task(board, actor, issue_id, channel_id, handles, decision, staff_service, record_audit):
    """Check the submitted version, decide and project the result as one ledger transaction."""
    from src.workflow.board.store import WorkChanged
    from src.workflow.members.registry import Refused

    root = board.root
    action, version = decision.action, decision.revision
    with TASK_STATE_LOCK:
        job = board.message_task(issue_id)
        issue = board.issue(issue_id)
        task = submitted_task(root, issue_id, channel_id, job, decision.taskId, version)
        where = task_origin(task)
        if action == "accept":
            if not actor.is_owner:
                raise Refused("只有所有者可以验收")
            if any(not item["done"] for item in issue["criteria"]):
                raise ValueError("请先核对全部验收项")
        elif actor.id != job["actor_id"]:
            raise Refused("只有原发起人能继续派发这项工作")
        elif handles.get(issue["assignee"]["id"]) != task.collaboration["dispatch"]["member"]:
            raise Refused("原负责人已变化或不可用")
        if action != "accept":
            member, role = staff_service.execution_identity(task)
            staff_service.check(member, role, task=task)
        peer = peer_for(root, task, version)
        if action != "peer" and peer_in_progress(peer):
            raise ValueError("复核还在进行中")

        def audit():
            return record_audit(task)

        if task.collaboration["review"] == "accepted":
            if action != "accept":
                raise WorkChanged("本次交付已经验收")
            sync_message_task(root, task)
            return
        if task.collaboration["review"] != "pending":
            raise WorkChanged("这份交付已不再等待验收")
        require_review_basis(root, actor, task)
        if action == "peer":
            handle = handles.get(decision.agentId)
            if not handle or handle == task.collaboration["dispatch"]["member"]:
                raise Refused("请另选一位当前频道中可用的智能体")
            if peer and peer.collaboration["dispatch"]["member"] != handle:
                raise WorkChanged("这一版已邀请其他智能体复核")
            tid = peer_id(task.id, version)
            staff_service.assign_channel_draft(
                f"private-channel-draft:{tid}", {"member": handle, "prompt": task.prompt,
                "acceptance": ["逐项复核所附结果，指出错误、缺失证据或反例，给出可验证的修改建议。没有发现问题时如实说明。"],
                "delivery": "review"}, task_id=tid, initiator=actor.id if actor.is_member else None,
                channel=where, audit=audit)
        elif action == "accept":
            if not audit():
                raise OSError("验收记录未能保存")
            task = staff_service.collaboration(task.owner_session).review(
                task.id, version, "accept", "工作区所有者验收通过", owner_approved=True)
        else:
            from src.workflow.usage_month import check_channel, check_member
            if not decision.note.strip():
                raise ValueError("请写下需要修改的内容")
            check_channel(root, channel_id)
            if actor.is_member:
                check_member(root, actor.id)
            if not audit():
                raise OSError("退回记录未能保存")
            task = staff_service.followup(task.owner_session, task.id, version, decision.note.strip())
        sync_message_task(root, task)
