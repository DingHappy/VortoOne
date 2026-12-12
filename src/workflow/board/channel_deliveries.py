"""Bind actual project deliveries to a channel-scoped Board review without dispatching work."""
from __future__ import annotations

import re
from hashlib import sha256

from src.workflow.board.channel_tasks import _current_receipt, _work_scope, channel_delivery_id, review_revision, task_origin
from src.workflow.board.store import Board, MAX_DESCRIPTION, MAX_TITLE, WorkChanged
from src.workflow.tasks.collaboration import CollaborationService
from src.workflow.tasks.tasks import TASK_STATE_LOCK, TaskLedger


def delivery_work(root: str, card_id: str) -> dict | None:
    """Public work pointer. The caller must first authorize the original delivery card."""
    from src.utils.ids import workspace_owner_id
    from src.workflow.home_identity import ensure_home_identity

    link = Board(root).read_channel_delivery(card_id)
    if not link:
        return None
    task = TaskLedger(root).load(link["task_id"], strict_io=True)
    where = task_origin(task)
    current = bool(link["follow_dispatch"] and channel_delivery_id(task) == card_id
                   and link["revision"] == link["current_revision"] == review_revision(task)
                   and where.get("id") == link["channel_id"] and where.get("issueId") == link["issue_id"]
                   and where.get("actorId") == link["review_actor_id"] == workspace_owner_id(root)
                   and where.get("ownerIdentity") == ensure_home_identity(root))
    accepted = current and link["state"] == "done" and task.collaboration.get("review") == "accepted"
    return {"issueId": link["issue_id"], "issueNumber": link["number"], "revision": link["revision"],
            "current": current, "state": link["state"], "accepted": accepted}


def register_delivery(root, task, card_id, *, actor, service, agent_id, mentions) -> dict | None:
    """Project an already posted, direct owner request. Do not accept or run it again."""
    from src.workflow.members import inbox_events
    from src.workflow.members.delivery_cards import DeliveryCards
    from src.workflow.staff.codex_channel_sessions import has_channel_session
    from src.workflow.staff.initiators import require_personal_codex_channel
    from src.workflow.staff.registry import StaffRegistry
    from src.workflow.staff.roles import personal_codex_role

    if not has_channel_session(root, task.id):
        return None
    with TASK_STATE_LOCK:
        saved = TaskLedger(root).load(task.id, strict_io=True)
        if not saved or saved.kind != "delegation" or saved.status != "done":
            return None
        state = saved.collaboration
        dispatch, delivery = state.get("dispatch") or {}, state.get("delivery") or {}
        where = dispatch.get("channel") or {}
        if (not where.get("id") or where.get("privateDraft") or "channel_mention_agent" in dispatch
                or dispatch.get("channel_mention_by") != actor.id or not delivery.get("head")
                or not delivery.get("files") or delivery.get("error") or state.get("round") != task.collaboration.get("round")):
            return None
        registry = StaffRegistry(root)
        member = registry.member(dispatch["member"])
        role = registry.role(member["role"], persist_defaults=False)
        if not (member["status"] == "active" and role["enabled"] and personal_codex_role(role) and role.get("project_binding")):
            return None
        require_personal_codex_channel(root, saved, member, role)
        with service.registry.while_actor_current(actor) as current:
            service.check_task_mention(saved, state=current)
            service._find(current, actor, where["id"], archived=False, joined=True, permission="post")
            card = DeliveryCards(service.registry.directory).latest(
                where["id"], where["thread"], card_id=card_id, project=role["project_binding"]["name"])
            agent = {"type": "agent", "id": agent_id(root, member["id"])}
            if (not card or card["task"] != saved.id or card["round"] != state["round"]
                    or card["staff"] != member["id"] or card["agent"] != agent["id"]
                    or any(card[key] != delivery.get(key) for key in ("branch", "head", "continues"))):
                return None
            with service.history.database() as history:
                history.execute("BEGIN")
                source = service.history.find(history, where["id"], where["message"])
                reply = service.history.find(history, where["id"], card["message"])
                if (member["id"] not in mentions(source["body"])
                        or (source["mission_card"] or "").startswith("spec:handoff:")
                        or service.history.author(reply["author"]) != agent or reply["reply_to"] != source["id"]
                        or reply["client"] != f"{saved.id}:{state['round']}"):
                    return None
                created = _attach_topic_review(root, actor, service.history, history, source, card, agent)
    if created:
        inbox_events.notify_members(root, (actor.id,))
    return delivery_work(root, card_id)


def _attach_topic_review(root, actor, history, db, source, card, agent):
    """Register the shared delivery itself, never the private session or its transcript."""
    from src.workflow.home_identity import ensure_home_identity
    from src.workflow.members.team_context import resolved_context, work_facts, work_source

    board, ledger = Board(root), TaskLedger(root)
    channel, thread, delivery = card["channel"], card["thread"], card["id"]
    origin = {"type": "message", "channelId": channel, "messageId": source["id"], "threadId": source["thread"]}
    text = source["body"].replace("\0", "").strip()
    title = re.sub(r"^@\S+\s*", "", " ".join(text.split()))[:MAX_TITLE] or card["project"]
    fields = {"title": title, "description": text[:MAX_DESCRIPTION], "assignee": agent}
    with board.channel_delivery_write(card, {"type": "person", "id": actor.id}, fields, origin) as reserved:
        if not reserved:
            return False
        conn, issue, previous = reserved
        original = work_source(history, db, issue, channel, thread)
        if original is None:
            raise WorkChanged("原工作、话题或可见范围已变化")
        work, _ = work_facts(board, issue, original)
        context = resolved_context(root, history, db, channel, thread, work=work, where={"deliveryId": delivery},
                                   full_spec=False)
        spec = context["facts"].get("approvedHandoff") or {}
        where = {"id": channel, "thread": thread, "message": original["id"], "issueId": issue["id"],
                 "privateDraft": True, "actorId": actor.id, "ownerIdentity": ensure_home_identity(root)}
        if spec.get("id"):
            where["specId"] = spec["id"]
        revision = previous["revision"] + 1 if previous else 1
        if previous:
            prior = ledger.load(previous["task_id"], strict_io=True)
            if (channel_delivery_id(prior) != previous["delivery_id"] or task_origin(prior) != where
                    or review_revision(prior) != previous["revision"] or prior.collaboration["review"] != "pending"):
                raise WorkChanged("上次交付已变化，请检查原工作")
        task_id = "task-channel-review-" + sha256(delivery.encode()).hexdigest()[:24]
        receipt = {"commandId": delivery, "deliveryId": delivery, "channelDeliveryId": delivery,
                   "channelRevision": revision, "evidenceVersion": context["evidenceVersion"],
                   "specVersion": spec.get("version"), "workScope": _work_scope(issue), "artifact": None}
        summary = f"{card['project']} · {card['branch']} · {card['head'][:12]}"
        carrier = ledger.load(task_id, strict_io=True)
        if carrier:
            # Crash after a successful ledger write but before the Board transaction committed.
            if (task_origin(carrier) != where or channel_delivery_id(carrier) != delivery
                    or carrier.collaboration["review"] != "pending" or carrier.result != summary
                    or any(_current_receipt(carrier).get(key) != value for key, value in receipt.items())):
                raise WorkChanged("未完成的交付与当前工作不一致")
        else:
            CollaborationService(root, f"private-channel-draft:{task_id}").submit_managed_work_review(
                task_id, title, card["staff"], where, summary, receipt, expected_round=None)
        board.attach_channel_review(conn, card, issue, task_id, revision, actor.id, summary)
        return True
