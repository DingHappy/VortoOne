"""Receive direct owner additions against an exact work and continue after delivery."""
from __future__ import annotations

from hashlib import sha256

from src.workflow.board.channel_deliveries import _owner_project
from src.workflow.board.store import Board, WorkChanged
from src.workflow.members import channel_threads
from src.workflow.members.channel_request import PROMPT_BOUNDARY, message_request, referenced_action, requests_addition
from src.workflow.members.delivery_cards import DeliveryCards
from src.workflow.staff.channel_context import context_actor
from src.workflow.staff.service import ASSIGNMENT_PROMPT_LIMIT, channel_mention_task_id
from src.workflow.tasks.tasks import TASK_STATE_LOCK, TaskLedger

WITHDRAW = {"撤回这条补充", "withdraw this addition"}
RECHECK = "补充要求或原工作已变化，暂未继续。"
UNRESOLVED = "有补充要求尚未处理。请核对原话题，或回复相应补充并 @ 我发送「撤回这条补充」。"


def batch_digest(ids):
    return sha256("\0".join(ids).encode()).hexdigest()


def _digest(row):
    return sha256(row["body"].encode()).hexdigest()


def _bound_messages(service, conn, rows, where, actor, staff):
    """Always re-read the actual messages, including earlier items of a batch."""
    result = []
    channel_threads.read(conn, where["thread"]).allow_reply()
    for record in rows:
        row = service.history.find(conn, where["id"], record["message_id"])
        if (record["staff"] != staff or record["actor_id"] != actor.id
                or row["thread"] != where["thread"] or row["sequence"] != record["sequence"]
                or service.history.author(row["author"]) != {"type": "person", "id": actor.id}
                or _digest(row) != record["digest"]):
            raise WorkChanged(RECHECK)
        result.append(service.history.message(row, row["author"], conn=conn))
    return result


def _original_request(board, service, conn, issue_id, where, actor):
    issue = board.read_issue(issue_id)
    if not issue or not issue["source"].get("messageId"):
        raise WorkChanged(RECHECK)
    row = service.history.find(conn, where["id"], issue["source"]["messageId"])
    if ((row["thread"] or row["id"]) != where["thread"]
            or service.history.author(row["author"]) != {"type": "person", "id": actor.id}):
        raise WorkChanged(RECHECK)
    return service.history.message(row, row["author"], conn=conn)


def _batch_quotes(service, conn, channel, inputs):
    """Only keep visible, direct references outside the current batch. No ambient history."""
    included = {item["id"] for item in inputs}
    quotes, selected = {}, set()
    for item in inputs:
        target = (item.get("meta") or {}).get("replyTo")
        if not target or target in included:
            continue
        if target not in quotes:
            parent = service.history.find(conn, channel, target)
            text = PROMPT_BOUNDARY.sub("", parent["body"]).strip()
            if parent["sequence"] >= item["sequence"] or not text:
                raise WorkChanged(RECHECK)
            quotes[target] = text
        if referenced_action(item["body"]):
            selected.add(target)
    # A casual reply must not be mistaken for material explicitly selected for modification.
    return ([text for key, text in quotes.items() if key not in selected],
            [text for key, text in quotes.items() if key in selected])


def recovery_quotes(service, conn, channel, requests):
    """Only a reference explicitly selected by the owner can survive a stop.

    In particular, the replies naming the blocker are routing pointers, never requirements.
    """
    selected = [service.history.message(row, row["author"], conn=conn)
                for row in requests if referenced_action(row["body"])]
    return _batch_quotes(service, conn, channel, selected)


def _check_budget(inputs, quotes):
    # With 12 additions and an 80-character channel title, two independently wrapped
    # reference groups cost up to 682 characters including the instructions and numbering.
    overhead = 700 if all(quotes) else 600
    size = sum(len(m["body"]) for m in inputs) + sum(len(q) for group in quotes for q in group)
    if len(inputs) > 13 or size > ASSIGNMENT_PROMPT_LIMIT - overhead:
        raise WorkChanged("本轮补充内容太长，请待本轮交付后再发。")


def receive(root, service, actor, message, staff, agent_id, expected, *, override=False):
    """Return None to leave ordinary mentions, questions and other topics untouched."""
    channel, thread = message["channelId"], message["threadId"]
    if not thread:
        return None
    reply = (message.get("meta") or {}).get("replyTo")
    board = Board(root)
    with TASK_STATE_LOCK:
        if board.has_addition(channel, staff, message["id"]):
            return "replay"
        if message_request(message["body"]).casefold() in WITHDRAW:
            if not reply:
                return "unavailable"
            if board.withdraw_addition(channel=channel, thread=thread, staff=staff, actor_id=actor.id, message_id=reply):
                from src.workflow.members import inbox_events
                inbox_events.notify_member(root, actor.id)
                return "withdrawn"
            return "unavailable"
        if not requests_addition(message["body"], expected):
            return None
        ledger = TaskLedger(root)
        if ledger.has_record(channel_mention_task_id(channel, message["id"], staff)):
            return None
        for task in ledger.active_channel_records(channel):
            dispatch = task.collaboration["dispatch"]
            where = dispatch["channel"]
            if (dispatch.get("member") != staff or where.get("thread") != thread
                    or not dispatch.get("channel_mention_by") or dispatch.get("channel_mention_agent")
                    or where.get("privateDraft") or where.get("specId") or task.status not in {"queued", "running"}):
                continue
            binding = _owner_project(root, task, actor, starting=True)
            if not binding:
                return None
            # A discussion, a quote or a mention of a different task cannot override
            # an active job. Only the direct author's original message is eligible.
            if override:
                raise WorkChanged("本轮补充沿用成员设置，请取消临时模型选择后再发。")
            with service.registry.while_actor_current(actor) as state, service.history.database() as conn:
                sequence = service.check_task_mention(task, state=state)
                service._find(state, actor, channel, archived=False, joined=True, permission="post")
                conn.execute("BEGIN")
                channel_threads.read(conn, thread).allow_reply()
                row = service.history.find(conn, channel, message["id"])
                if (row["sequence"] <= sequence or row["thread"] != thread or row["body"] != message["body"]
                        or (row["reply_to"] or None) != reply or row["mission_card"] or row["media"]
                        or service.history.author(row["author"]) != {"type": "person", "id": actor.id}):
                    raise WorkChanged(RECHECK)
                # Keep all owner constraints intact. Never trim a batch to fit a prompt.
                work = board.read_intake(task.id, channel)
                if not work or work["state"] != "in_progress":
                    return None
                original = _original_request(board, service, conn, work["issueId"], where, actor)
                prior = board.pending_additions(task.id)
                previous = _bound_messages(service, conn, prior, where, actor, staff)
                inputs = [original, *previous, message]
                quotes = _batch_quotes(service, conn, channel, inputs)
                _check_budget(inputs, quotes)
                saved = board.record_addition(
                    task_id=task.id, number=task.collaboration["round"], channel=channel, thread=thread,
                    project=binding[2], actor_id=actor.id, agent_id=agent_id, staff=staff,
                    message_id=row["id"], sequence=row["sequence"],
                    reply_to=reply, digest=_digest(row), execution_message=where["message"])
                if saved:
                    return "received"
                raise WorkChanged("无法确定补充属于哪项工作，请核对后回复对应的原始请求。")
    return None


def _basis(root, actor, entry, *, state=None):
    from src.workflow.board.channel_deliveries import channel_review_id
    from src.workflow.board.channel_tasks import channel_delivery_id, require_review_basis, review_revision, task_origin

    review = TaskLedger(root).load(channel_review_id(entry["delivery_id"]), strict_io=True)
    if (not review or task_origin(review).get("issueId") != entry["issue_id"]
            or review.collaboration.get("review") != "pending" or review_revision(review) != entry["revision"]
            or channel_delivery_id(review) != entry["delivery_id"]):
        raise WorkChanged(RECHECK)
    require_review_basis(root, actor, review, for_continuation=True, state=state)


def check_batch(root, task, service, conn, current, reattaching, *, stopped_issue=None):
    """Recheck all input references at queue recovery, execution and publication."""
    dispatch = task.collaboration["dispatch"]
    where = dispatch["channel"]
    board = Board(root)
    batch = board.pending_additions(where["continuationOf"])
    if not batch and task.status == "done":
        # A replay of an already attached delivery has no remaining inputs to claim.
        existing = board.read_intake(task.id, where["id"])
        if existing and existing["state"] in {"in_review", "done"}:
            return
    if (not batch or any(row["next_task"] != task.id or row["delivery_id"] != where["deliveryId"] for row in batch)
            or batch[-1]["message_id"] != where["message"]
            or batch_digest(row["message_id"] for row in batch) != where["additionSet"]):
        raise WorkChanged(RECHECK)
    work = board.read_intake(task.id, where["id"])
    resuming = (task.status == "failed" and task.collaboration.get("quota")) or (
        reattaching and task.status == "queued" and task.collaboration["round"] > 1)
    # Only a read of the current failure marker can inspect a batch after restoration.
    # Dispatch, publication and reattachment still require their original active pointer.
    stopped = (stopped_issue == batch[0]["issue_id"] and task.status in {"failed", "interrupted"}
               and not reattaching)
    if (not work or work["issueId"] != batch[0]["issue_id"] or
            (work["state"] not in {"in_progress", "failed"} and not (
                (resuming or stopped) and work["state"] == "in_review"))):
        raise WorkChanged(RECHECK)
    actor = context_actor(root, task)
    messages = _bound_messages(service, conn, batch, where, actor, dispatch["member"])
    original = _original_request(board, service, conn, work["issueId"], where, actor)
    _batch_quotes(service, conn, where["id"], [original, *messages])
    if task.status in {"queued", "running"} or resuming:
        _basis(root, actor, batch[0], state=current)


def resume(root, service, task_id, launch):
    """Only the exact attached review can become the base of the next attempt.

    Called on the scheduling loop, both after publishing and on recovery.
    A reserved ID is safe to resume only if no corresponding job has ever existed.
    """
    board = Board(root)
    ledger = TaskLedger(root)
    with TASK_STATE_LOCK:
        rows = board.pending_additions(task_id)
        if not rows:
            return False
        first = rows[0]
        if first["next_task"] and ledger.has_record(first["next_task"]):
            return True
        try:
            return _launch(root, service, task_id, launch, board, ledger, rows)
        except Exception:
            # A crash may have left only the Board reservation. Restore the prior
            # pointer if recovery failed before the worker ever recorded this attempt.
            pending = board.pending_additions(task_id)
            reserved = pending and pending[0]["next_task"]
            if reserved and not ledger.has_record(reserved):
                board.finish_intake(reserved, first["issue_id"], restore=True, canceled=False)
            raise


def _launch(root, service, task_id, launch, board, ledger, rows):
    first = rows[0]
    task = ledger.load(task_id, strict_io=True)
    if not task or task.status != "done" or not first["delivery_id"]:
        return True
    actor = context_actor(root, task)
    binding = _owner_project(root, task, actor, starting=True)
    if not binding or first["source_round"] != task.collaboration["round"]:
        raise WorkChanged(RECHECK)
    where, staff, project = binding
    channel, thread = where["id"], where["thread"]
    card = DeliveryCards(service.registry.directory).latest(channel, thread, card_id=first["delivery_id"],
                                                           project=project)
    if (not card or card["state"] != "open" or card["task"] != task_id
            or card["head"] != task.collaboration["delivery"]["head"]):
        raise WorkChanged(RECHECK)
    _basis(root, actor, first)
    with service.registry.while_actor_current(actor) as state, service.history.database() as conn:
        service.check_task_mention(task, state=state)
        service._find(state, actor, channel, archived=False, joined=True, permission="post")
        conn.execute("BEGIN")
        messages = _bound_messages(service, conn, rows, where, actor, staff)
        original = _original_request(board, service, conn, first["issue_id"], where, actor)
        quotes = _batch_quotes(service, conn, channel, [original, *messages])
    next_id = channel_mention_task_id(channel, messages[-1]["id"], staff)
    if ledger.has_record(next_id):
        raise WorkChanged(RECHECK)
    board.reserve_additions(task_id, [item["id"] for item in messages], next_id, card, first["revision"])
    launch(actor, channel, thread, staff, original["body"], messages, card, quotes)
    return True
