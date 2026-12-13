"""Keep a message-linked board issue and its staff execution consistent."""
from __future__ import annotations

import json
import re
from hashlib import sha256
from typing import Any, Dict

from src.workflow.board.store import Board, WorkChanged
from src.workflow.tasks.collaboration import MAX_ROUNDS, MANAGED_WORK_REVIEW, CollaborationService
from src.workflow.tasks.tasks import TASK_STATE_LOCK, TaskLedger, is_private_channel_draft

_STATES = {"queued": "todo", "running": "in_progress", "blocked": "paused", "paused": "paused",
           "done": "in_review", "failed": "failed", "interrupted": "failed", "cancelled": "canceled"}
_PEER_SETTLED = {"done", "failed", "cancelled", "interrupted"}


class ManagedDeliveryConflict(WorkChanged):
    """The selected delivery cannot replace the current Work submission."""


def is_managed_delivery(task):
    return bool(task and task.collaboration.get("dispatch", {}).get("source") == MANAGED_WORK_REVIEW)


def review_actor(job):
    return job.get("review_actor_id") or job["actor_id"]


def _current_receipt(task):
    return task.collaboration["managed_work_reviews"][-1]


def channel_delivery_id(task):
    return _current_receipt(task).get("channelDeliveryId") if is_managed_delivery(task) else None


def review_revision(task):
    # Each topic delivery has an independent review-only ledger entry. Its task round
    # remains 1; the Board revision advances along the actual branch lineage.
    if channel_delivery_id(task):
        return _current_receipt(task)["channelRevision"]
    return task.collaboration["round"]


def _rework_note(task):
    return next((m["body"] for m in reversed(task.collaboration["messages"])
                 if m["kind"] == "rework" and m["round"] == task.collaboration["round"]), "")


def work_state(task):
    # A non-empty answer is a submission, including when the agent asks for more information.
    if task.status == "done" and task.collaboration.get("review") == "accepted":
        return "done"
    if task.status == "done" and is_managed_delivery(task) and task.collaboration.get("review") == "rework_requested":
        return "in_progress"
    return _STATES.get(task.status)


def peer_id(task_id, revision):
    """One additional reader per submission. Replays and restarts resolve to the same ledger entry."""
    return "task-peer-" + sha256(f"{task_id}:{revision}".encode()).hexdigest()[:32]


def peer_for(root, task, revision):
    peer = TaskLedger(root).load(peer_id(task.id, revision), strict_io=True)
    origin = task_origin(task)
    if is_managed_delivery(task) and 1 <= revision <= len(task.collaboration["managed_work_reviews"]):
        origin = task.collaboration["managed_work_reviews"][revision - 1].get("origin", origin)
    if peer is not None and (not origin or task_origin(peer) != origin
                             or peer.collaboration["dispatch"]["member"] == task.collaboration["dispatch"]["member"]):
        raise ValueError("复核记录与当前工作不匹配")
    return peer


def draft_context(root, task):
    """Read only the assigned version or the previous submission and its feedback, never channel history."""
    where = task_origin(task)
    if not where:
        return {}
    job = Board(root).message_task(where["issueId"])
    if not job or not job["follow_dispatch"] or review_actor(job) != where["actorId"]:
        raise ValueError("工作已移交或停止")
    if job["task_id"] != task.id:
        primary = TaskLedger(root).load(job["task_id"], strict_io=True)
        if (task_origin(primary) != where or work_state(primary) != "in_review"
                or peer_id(primary.id, primary.collaboration["round"]) != task.id
                or primary.collaboration["dispatch"]["member"] == task.collaboration["dispatch"]["member"]):
            raise ValueError("待复核的版本已变化")
        revision = primary.collaboration["round"]
        result = {"submission": primary.result, "version": revision}
        if is_managed_delivery(primary):
            from src.agents.principal import OWNER, Principal
            require_review_basis(root, Principal(OWNER, where["actorId"], root), primary)
            if artifact := _current_receipt(primary)["artifact"]:
                result["delivery"] = artifact
        if note := next((message["body"] for message in reversed(primary.collaboration["messages"])
                         if message["round"] == revision and message["kind"] == "followup"), ""):
            result["requestedChanges"] = note
        return result
    revision = task.collaboration["round"]
    if revision == 1:
        return {}
    messages = task.collaboration["messages"]
    peer = peer_for(root, task, revision - 1)
    prior = ([m["body"] for m in messages if m["kind"] == "followup" and m["round"] < revision]
             if task.id.startswith("task-report-") else [])
    return {
        **({"priorRequirements": prior} if prior else {}),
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
    if is_managed_delivery(task):
        changes.update({item["round"]: item["body"] for item in messages if item["kind"] == "rework"})
    for item in messages:
        version = item["round"]
        if item["kind"] != "submitted" or version >= task.collaboration["round"]:
            continue
        peer = peer_for(root, task, version)
        row = {"revision": version, "result": item["body"], "requestedChanges": changes.get(version, "")}
        if is_managed_delivery(task):
            if artifact := task.collaboration["managed_work_reviews"][version - 1]["artifact"]:
                row["artifact"] = artifact
        if peer and peer.status == "done":
            row["peer"] = {"handle": peer.collaboration["dispatch"]["member"], "result": peer.result}
        yield row


def dispatch_view(board, issue, *, submission=None, include_result=False, include_history=False, include_binding=False,
                  report_details=False):
    issue_id = issue["id"]
    job = submission if submission is not None else board.message_task(issue_id)
    if not job or not job["task_id"]:
        return None
    task_id = job["task_id"]
    task = TaskLedger(board.root).load(task_id)
    where = task_origin(task)
    linked = (where.get("issueId") == issue_id and where.get("id") == message_channel(issue)
              and where.get("actorId") == review_actor(job) and isinstance(task.status, str))
    state = (work_state(task) or job["state"]) if linked else job["state"]
    result = {"taskId": task_id, "state": state}
    report = task_id.startswith("task-report-")
    if report:
        result["textDelivery"] = True
        if linked:
            result["revision"] = task.collaboration["round"]
        if not report_details:
            include_history = False
            include_result = include_result and linked and state == "done" and task.collaboration["review"] == "accepted"
    managed = linked and is_managed_delivery(task)
    if (job["follow_dispatch"] and (report or (managed and channel_delivery_id(task)))
            and board.additions_pending(issue_id)):
        # Pending input is a property of the work even while the reviewer is
        # being resolved or a new submission is being attached.
        result["pendingAdditions"] = True
    if managed and (delivery_id := channel_delivery_id(task)):
        revision = review_revision(task)
        result.update(channelDeliveryId=delivery_id, revision=revision)
        if include_result:
            result.update(result=task.result, reviewState=task.collaboration["review"])
        if include_history and revision > 1:
            result["history"] = board.channel_delivery_history(issue_id, revision)
        if include_binding and where.get("specId"):
            result["specId"] = where["specId"]
        return result
    if managed:
        result["managedCodex"] = True
        if job["revision"] != task.collaboration["round"]:
            # An interrupted submit may leave the non-executable ledger one revision ahead.
            result["state"], result["revision"] = job["state"], job["revision"]
            if include_result:
                result["reviewState"] = "rework_requested"
                previous = next((row for row in _past_submissions(board.root, task)
                                 if row["revision"] == job["revision"]), None)
                if previous:
                    result.update({key: previous[key] for key in ("result", "requestedChanges", "artifact")
                                   if key in previous})
            if include_binding and where.get("specId"):
                result["specId"] = where["specId"]
            return result
        if include_result:
            if artifact := _current_receipt(task)["artifact"]:
                result["artifact"] = artifact
            result["reviewState"] = task.collaboration["review"]
            if note := _rework_note(task):
                result["requestedChanges"] = note
    if linked and include_binding and where.get("specId"):
        result["specId"] = where["specId"]
    if state == "failed":
        result["errorCode"] = "dispatch_failed"
    if linked and include_history and task.collaboration["round"] > 1:
        result["history"] = list(_past_submissions(board.root, task))
    if linked and (state in ("in_review", "done") or managed) and include_result:
        result["revision"] = task.collaboration["round"]
        text = str(task.result or "").replace("\0", "").strip()
        if text:
            result["result"] = text[:20000]
        if (not report or report_details) and (peer := peer_for(board.root, task, result["revision"])):
            result["peer"] = {"handle": peer.collaboration["dispatch"]["member"],
                              "state": "done" if peer.status == "done" else work_state(peer)}
            if peer.status == "done":
                result["peer"]["result"] = peer.result
    return result


def _managed_carrier_id(issue_id):
    return "task-codex-review-" + sha256(issue_id.encode()).hexdigest()[:24]


def _source_matches(issue, where):
    return (message_channel(issue) == where["id"] == issue.get("channelId")
            and issue["source"].get("messageId") == where["message"]
            and issue.get("audience") == {"mode": "people", "userIds": [], "channelId": where["id"]})


def _work_scope(issue):
    scope = {key: issue.get(key) for key in ("title", "description", "projectId", "assignee", "audience", "source")}
    scope["criteria"] = [{key: row.get(key) for key in ("id", "text")} for row in issue["criteria"]]
    return sha256(json.dumps(scope, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _managed_preview(ledger, issue, job, member_id):
    task_id = job["task_id"] if job else None
    task = ledger.load(task_id, strict_io=True) if task_id else None
    managed = is_managed_delivery(task)
    state = work_state(task) if managed else job["state"] if task_id else None
    if managed and task.collaboration["review"] == "rework_requested":
        state = "rework_requested"
    reason = None
    if issue["status"] in {"done", "canceled"}:
        reason = "工作已完成或取消"
    elif task_id:
        if not managed:
            if task or job["state"] != "failed" or not job["follow_dispatch"]:
                reason = "工作已有其他派发，暂不能提交这份交付"
        elif (not job["follow_dispatch"] or task_id != _managed_carrier_id(issue["id"])
              or task_origin(task).get("issueId") != issue["id"]
              or task_origin(task).get("actorId") != review_actor(job)
              or task.collaboration["dispatch"]["member"] != member_id):
            reason = "工作已移交或由其他智能体提交"
        elif task.collaboration["review"] != "rework_requested":
            reason = "请先完成或退回当前提交"
        elif task.collaboration["round"] >= MAX_ROUNDS:
            reason = "已达到修订轮次上限"
    return {"taskId": task_id, "revision": job["revision"] if task_id else None, "state": state,
            "canSubmit": reason is None, "reason": reason,
            **({"deliveryIds": [receipt["deliveryId"] for receipt in task.collaboration["managed_work_reviews"]]} if managed else {}),
            **({"requestedChanges": _rework_note(task)} if state == "rework_requested" else {})}


def managed_delivery_preview(root, actor, member, where):
    from src.utils.ids import workspace_owner_id
    from src.workflow.members.registry import Refused

    board = Board(root)
    issue = board.read_issue(where["issueId"])
    if not actor.is_owner or actor.id != workspace_owner_id(root):
        raise Refused("只有工作区所有者能提交本机 Codex 交付")
    if not issue or not _source_matches(issue, where):
        raise WorkChanged("工作来源已变化，请重新打开原工单")
    return _managed_preview(TaskLedger(root), issue, board.read_message_task(issue["id"]), member["id"])


def _shared_artifact(artifact):
    from src.utils.paths import is_sensitive_repo_path

    if artifact is None:
        return None
    if (not isinstance(artifact, dict) or set(artifact) != {"project", "head", "base", "digest", "files", "verified"}
            or not isinstance(artifact["project"], str) or not 0 < len(artifact["project"]) <= 120
            or not all(isinstance(artifact[key], str) and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", artifact[key])
                       for key in ("head", "base"))
            or not isinstance(artifact["digest"], str) or not re.fullmatch(r"[0-9a-f]{64}", artifact["digest"])
            or artifact["verified"] is not None and type(artifact["verified"]) is not bool
            or not isinstance(artifact["files"], list) or not 0 < len(artifact["files"]) <= 500):
        raise ManagedDeliveryConflict("交付的公开产物信息无效")
    for filename in artifact["files"]:
        if (not isinstance(filename, str) or not 0 < len(filename) <= 1024
                or any(part in {"", ".", "..", ".git"} for part in filename.split("/"))
                or "\\" in filename or any(ord(char) < 32 for char in filename) or is_sensitive_repo_path(filename)):
            raise ManagedDeliveryConflict("交付包含无法公开的路径")
    return artifact


def submit_managed_delivery(root, actor, member, role, where, *, work_version, expected_task_id, expected_revision,
                            command_id, delivery_id, summary, validate):
    """Attach one owner-selected, sanitized result to the existing Work review pipeline."""
    from src.gateway.audit import append_audit
    from src.utils.ids import workspace_owner_id
    from src.workflow.home_identity import ensure_home_identity
    from src.workflow.members.channels import TeamChannels
    from src.workflow.members.registry import Refused
    from src.workflow.members.team_context import work_source

    owner_id = workspace_owner_id(root)
    if not actor.is_owner or actor.id != owner_id:
        raise Refused("只有工作区所有者能提交本机 Codex 交付")
    summary = summary.replace("\0", "").strip()
    if not summary or len(summary) > 8000:
        raise ManagedDeliveryConflict("请提供本人确认的提交说明")
    issue_id = where["issueId"]
    task_id = _managed_carrier_id(issue_id)
    signature = sha256(json.dumps([where, member["id"], work_version, expected_task_id, expected_revision,
                                    delivery_id, summary], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    channels = TeamChannels(root, owner_id)
    board, ledger = Board(root), TaskLedger(root)
    with TASK_STATE_LOCK, channels.registry.while_actor_current(actor) as state, \
            board.message_task_write(issue_id) as (conn, issue, job):
        channels._find(state, actor, where["id"], archived=False, joined=True, permission="post")
        with channels.history.database() as history:
            source = work_source(channels.history, history, issue, where["id"], where["thread"])
        if source is None or source["id"] != where["message"]:
            raise WorkChanged("原工作、话题或可见范围已变化")
        carrier = ledger.load(task_id, strict_io=True)
        if carrier and (not is_managed_delivery(carrier) or task_origin(carrier).get("actorId") != actor.id
                        or carrier.collaboration["dispatch"]["member"] != member["id"]):
            raise ManagedDeliveryConflict("已有不同的交付来源")
        receipts = carrier.collaboration["managed_work_reviews"] if carrier else []
        replay = next((row for row in receipts if row["commandId"] == command_id), None)
        if replay and replay["signature"] != signature:
            raise ManagedDeliveryConflict("这次提交的内容已变化")
        if replay and job and job["task_id"] == task_id and job["revision"] >= replay["revision"]:
            if job["follow_dispatch"]:
                return {"taskId": task_id, "revision": replay["revision"], "state": "in_review"}
            raise ManagedDeliveryConflict("工作已移交，无法恢复此提交")
        issue_stamp = sha256(json.dumps(issue, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        current = _managed_preview(ledger, issue, job, member["id"])
        if (current["taskId"], current["revision"]) != (expected_task_id, expected_revision):
            raise WorkChanged("工作提交版本已变化，请重新预览")
        if not replay and not current["canSubmit"]:
            raise ManagedDeliveryConflict(current["reason"])
        context, artifact = validate(state, repairing=bool(replay))
        if replay:
            if (replay["issueStamp"] != issue_stamp or replay["evidenceVersion"] != context["evidenceVersion"]
                    or replay["revision"] != carrier.collaboration["round"]):
                raise WorkChanged("未完成的提交已失效，请重新核对工作依据")
            revision = replay["revision"]
        else:
            if context["version"] != work_version:
                raise WorkChanged("工作内容已变化，请重新预览")
            if any(row["deliveryId"] == delivery_id for row in receipts) or (carrier and (not job or job["task_id"] != task_id)):
                raise ManagedDeliveryConflict("这份交付已经提交或有待核对的登记")
            artifact = _shared_artifact(artifact)
            origin = {**where, "privateDraft": True, "actorId": actor.id, "ownerIdentity": ensure_home_identity(root)}
            spec = context["facts"].get("approvedHandoff") or {}
            if spec.get("id"):
                origin["specId"] = spec["id"]
            if not append_audit(root, {"category": "decision", "decision": "allowed", "decision_source": "user",
                                       "operation": "提交本机 Codex 交付待验收", "channel": where["id"],
                                       "task": task_id, "agent": member["id"], "role": role["id"],
                                       "initiator": actor.id}, durable=True):
                raise OSError("交付确认审计未保存")
            work = CollaborationService(root, f"private-channel-draft:{task_id}")
            task = work.submit_managed_work_review(task_id, issue["title"], member["id"], origin, summary, {
                "commandId": command_id, "deliveryId": delivery_id, "signature": signature,
                "issueStamp": issue_stamp, "evidenceVersion": context["evidenceVersion"],
                "specVersion": spec.get("version"), "workScope": _work_scope(issue), "artifact": artifact,
            }, expected_round=expected_revision if carrier else None)
            revision = task.collaboration["round"]
        board.attach_managed_review(conn, issue, task_id, revision, actor.id)
    from src.workflow.members import inbox_events
    inbox_events.notify_members(root, (actor.id,))
    return {"taskId": task_id, "revision": revision, "state": "in_review"}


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
            board = Board(root)
            revision = review_revision(latest)
            if is_managed_delivery(latest):
                job = board.read_message_task(issue_id)
                if not job or (job["task_id"], job["revision"]) != (task.id, revision):
                    return  # The original, authorized submit command must finish attaching this revision.
            board.message_task_progress(issue_id, task.id, state, revision=revision)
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
            or where.get("actorId") != review_actor(job) or task.status != "done"
            or review_revision(task) != revision or (channel_delivery_id(task) and job["revision"] != revision)):
        raise WorkChanged("交付版本已变化，请刷新")
    return task


def peer_in_progress(peer):
    return bool(peer and peer.status not in _PEER_SETTLED)


def require_review_basis(root, actor, task, *, for_continuation=False, state=None):
    """A linked review stays on the approved handoff recorded for its submission."""
    from src.workflow.board.store import WorkChanged
    from src.workflow.members.registry import Damaged, Missing
    from src.workflow.members.team_context import read_context

    where = task_origin(task)
    if (not for_continuation and (channel_delivery_id(task) or task.id.startswith("task-report-"))
            and Board(root).additions_pending(where["issueId"])):
        raise WorkChanged("仍有补充要求尚未处理，请回到原话题查看新版")
    if not (where.get("specId") or where.get("message")):
        return None
    try:
        # A reserved continuation temporarily owns the Board pointer. Check the immutable
        # review receipt against the same evidence even while that pointer is in flight.
        binding = dict(where)
        if not for_continuation or task.id.startswith("task-report-"):
            binding.update(workTaskId=task.id, workRevision=review_revision(task))
        if delivery_id := channel_delivery_id(task):
            from src.workflow.home_identity import ensure_home_identity
            if where.get("ownerIdentity") != ensure_home_identity(root):
                raise ValueError("工作区所有者已变化")
            binding["deliveryId"] = delivery_id
        context = read_context(root, actor, binding, full_spec=False, state=state)
        basis = context["facts"].get("approvedHandoff")
        if is_managed_delivery(task):
            receipt = _current_receipt(task)
            issue = Board(root).read_issue(where["issueId"])
            if (context["evidenceVersion"] != receipt["evidenceVersion"]
                    or (basis or {}).get("version") != receipt["specVersion"]
                    or not issue or _work_scope(issue) != receipt["workScope"]):
                raise ValueError("提交时核对的工作依据已变化")
        if not where.get("specId"):
            return None
        if not isinstance(basis, dict) or basis.get("id") != where["specId"]:
            raise ValueError("规格版本已变化")
        return basis
    except Damaged:
        raise
    except (Missing, ValueError) as error:
        raise WorkChanged("本次提交的来源或批准规格已变化，请重新确认工作依据。") from error


def review_verification_blocker(root, task, basis, issue):
    """Check only the current submission's immutable evidence. Never block rework or peer review."""
    from src.workflow.specs import project_test_blocker, requires_project_tests

    if not is_managed_delivery(task):
        return None
    required = (basis or {}).get("projectTestsRequired") or requires_project_tests(
        item["text"] for item in issue["criteria"])
    if not required:
        return None
    if delivery_id := channel_delivery_id(task):
        from src.workflow.members.delivery_cards import DeliveryCards
        from src.workflow.members.registry import MemberRegistry

        # require_review_basis checked membership, the topic and the exact card first.
        card = DeliveryCards(MemberRegistry(root).directory).get(delivery_id)
        verified = card["verified"]
    else:
        verified = (_current_receipt(task).get("artifact") or {}).get("verified")
    return project_test_blocker(True, verified)


def review_message_task(board, actor, issue_id, channel_id, handles, decision, staff_service, record_audit,
                        *, report_batch=False, approves=None, approver="工作区所有者"):
    """Check the submitted version, decide and project the result as one ledger transaction.

    approves：这个人能不能验收（所有者，或持有「批准」的成员，ADR-039 决定 6），由 web 层判定后传进来；
    不传按「只有所有者」。approver 是写进验收记录的称呼。本机 Codex 的话题交付仍只由原所有者验收。"""
    if approves is None:
        approves = actor.is_owner
    from src.workflow.board.store import WorkChanged
    from src.workflow.members.registry import Refused

    root = board.root
    action, version = decision.action, decision.revision
    with TASK_STATE_LOCK:
        job = board.message_task(issue_id)
        issue = board.issue(issue_id)
        task = submitted_task(root, issue_id, channel_id, job, decision.taskId, version)
        where = task_origin(task)
        managed = is_managed_delivery(task)
        if channel_delivery_id(task) and (action != "accept" or actor.id != review_actor(job)):
            raise Refused("请由原所有者验收，修改请在原话题里直接提出")
        if action == "accept":
            if not approves:
                raise Refused("只有所有者和有批准权限的人可以验收")
            if any(not item["done"] for item in issue["criteria"]):
                raise ValueError("请先核对全部验收项")
        elif actor.id != review_actor(job):
            raise Refused("只有原发起人能继续派发这项工作")
        elif not managed and handles.get((issue.get("assignee") or {}).get("id")) != task.collaboration["dispatch"]["member"]:
            raise Refused("原负责人已变化或不可用")
        if action != "accept" and not managed:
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
        if managed and action == "rework" and task.collaboration["review"] == "rework_requested":
            from src.gateway.audit import _clip_text

            if _rework_note(task) != _clip_text(decision.note.strip(), 4000):
                raise WorkChanged("本版已有不同的退回意见")
            sync_message_task(root, task)
            return
        if task.collaboration["review"] != "pending":
            raise WorkChanged("这份交付已不再等待验收")
        if managed and action == "rework":
            # Returning an exact old revision never accepts stale evidence or grants execution.
            from src.workflow.members.team_context import read_context

            read_context(root, actor, {key: where[key] for key in ("id", "issueId", "thread", "message")},
                         full_spec=False)
        else:
            basis = require_review_basis(root, actor, task, for_continuation=report_batch and action == "rework"
                                         and task.id.startswith("task-report-"))
            if action == "accept" and (blocker := review_verification_blocker(root, task, basis, issue)):
                from src.workflow.specs import project_test_reason
                raise WorkChanged(project_test_reason(blocker))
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
                task.id, task.collaboration["round"], "accept", f"{approver}验收通过", owner_approved=True)
        elif managed:
            if version >= MAX_ROUNDS or not decision.note.strip():
                raise ValueError("请核对剩余修订轮次并填写修改意见")
            if not audit():
                raise OSError("退回记录未能保存")
            task = CollaborationService(root, task.owner_session).review(
                task.id, version, "rework", decision.note.strip(), owner_approved=True)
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
