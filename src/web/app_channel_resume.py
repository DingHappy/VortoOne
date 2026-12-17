"""Bind an explicit owner reply to a live channel blocker. No polling or new Work on a mismatch."""
from __future__ import annotations

from src.web import app_channel_tasks, app_views
from src.workflow.board.channel_additions import recovery_quotes
from src.workflow.board.channel_deliveries import blocked_project, can_continue_delivery, review_card
from src.workflow.board.channel_tasks import channel_delivery_id, require_review_basis, task_origin
from src.workflow.board.requirement_review import recovery_requests
from src.workflow.board.store import Board, WorkChanged
from src.workflow.members.channel_request import resume_instruction
from src.workflow.members.delivery_cards import DeliveryCards
from src.workflow.tasks.tasks import TaskLedger

STALE = "这条阻碍已变化或无法核对，请从最新提醒回到原话题。"


def resolve(root, service, actor, channel, message, staff, match):
    """Use the number as a lookup hint. Admission rechecks the snapshot under the task lock."""
    thread, anchor = message["threadId"], (message.get("meta") or {}).get("replyTo")
    if (actor.is_member or not thread or not anchor or match[1] != staff or len(match[2]) > 16
            or message.get("author") != {"type": "person", "id": actor.id} or message.get("channelId") != channel):
        raise WorkChanged(STALE)
    if not resume_instruction(message["body"]):
        raise WorkChanged("请补充具体要求后再恢复。只想讨论时，请取消关联。")
    board = Board(root)
    try:
        issue = board.by_number(int(match[2]))
    except ValueError:
        raise WorkChanged(STALE) from None
    agent = app_views.member_agent_id(root, staff)
    if (issue["channelId"] != channel or issue["assignee"] != {"type": "agent", "id": agent}
            or (issue.get("source") or {}).get("type") != "message"):
        raise WorkChanged(STALE)
    job = board.read_message_task(issue["id"])
    if not job or job["review_actor_id"] != actor.id or board.additions_pending(issue["id"]):
        raise WorkChanged(STALE)
    block = delivery = None
    stop = next(app_channel_tasks.blocked_work(board, actor, issue_id=issue["id"]), None)
    if stop:
        _, task, source, _ = stop
        block = (task.id, task.collaboration["round"])
        binding = blocked_project(root, task, actor, block[1])
        if not binding or binding[1] != staff:
            raise WorkChanged(STALE)
        _, _, project = binding
    else:
        review = next(app_channel_tasks.waiting_reviews(root, actor, issue_id=issue["id"]), None)
        if not review or not review[2].get("blocker"):
            raise WorkChanged(STALE)
        source = review[2]
    if (not source.get("allowResume") or source["messageId"] != anchor
            or source["threadId"] != thread or source["channelId"] != channel):
        raise WorkChanged(STALE)
    if issue["status"] == "in_review":
        prior = TaskLedger(root).load(job["task_id"], strict_io=True)
        delivery = channel_delivery_id(prior)
        card = review_card(service, prior, delivery)
        if (not card or task_origin(prior).get("specId")
                or not can_continue_delivery(root, actor, issue, prior, service, message_id=card["message"])):
            raise WorkChanged(STALE)
        require_review_basis(root, actor, prior)
        project = card["project"]
    elif not block or DeliveryCards(service.registry.directory).latest(channel, thread, project=project):
        # A failed first attempt must not implicitly inherit a neighbouring branch.
        raise WorkChanged(STALE)
    with service.history.database() as conn:
        conn.execute("BEGIN")
        original = service.history.find(conn, channel, issue["source"]["messageId"])
        current = service.history.find(conn, channel, message["id"])
        if (service.history.author(original["author"]) != message["author"] or (original["thread"] or original["id"]) != thread
                or current["reply_to"] != anchor or current["body"] != message["body"]):
            raise WorkChanged(STALE)
        requests = recovery_requests(service.history, conn, original, current, agent, staff)
        quotes = recovery_quotes(service, conn, channel, requests)
    body = ("沿用原工作的范围和限制。按最后一条补充继续，已完成的部分无需重做。\n"
            + "\n".join(row["body"] for row in requests))
    return {"delivery": delivery, "body": body, "agent": agent, "quotes": quotes,
            "claim": dict(issue=issue, actor_id=actor.id, thread=thread, project=project, job=job, block=block)}
