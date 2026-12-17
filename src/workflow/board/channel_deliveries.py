"""Bind actual project deliveries to a channel-scoped Board review without dispatching work."""
from __future__ import annotations

import re
from hashlib import sha256

from src.workflow.board.channel_tasks import _current_receipt, _work_scope, channel_delivery_id, review_revision, task_origin
from src.workflow.board.store import Board, MAX_DESCRIPTION, WorkChanged
from src.workflow.members import inbox_events
from src.workflow.members.channel_request import expectation, message_request
from src.workflow.tasks.collaboration import CollaborationService
from src.workflow.tasks.tasks import TASK_STATE_LOCK, TaskLedger


def channel_review_id(delivery):
    return "task-channel-review-" + sha256(delivery.encode()).hexdigest()[:24]


def _asks_for_change(body):
    return expectation(body) == "result"


def _fields(source, agent, project):
    text = source["body"].replace("\0", "").strip()
    request = message_request(text)
    title = re.split(r"[。！；;！？?\n]|\.\s", request, maxsplit=1)[0].strip()
    title = re.sub(r"^(?:请|麻烦|帮我|帮忙|please\s+)\s*", "", title, flags=re.I)
    if len(title) > 56:
        title = title[:55].rstrip() + "…"
    return {"title": title or project, "description": text[:MAX_DESCRIPTION], "assignee": agent}


def _origin(source):
    return {"type": "message", "channelId": source["channel"], "messageId": source["id"], "threadId": source["thread"]}


def intake_work(root: str, task_id: str, channel_id: str) -> dict | None:
    """The caller must first authorize access to the original channel."""
    return Board(root).read_intake(task_id, channel_id)


def _owner_project(root, saved, actor, *, starting=False, project=None):
    from src.workflow.staff.initiators import require_personal_codex_channel
    from src.workflow.staff.registry import StaffRegistry
    from src.workflow.staff.roles import personal_codex_role

    dispatch = saved.collaboration.get("dispatch") or {}
    where = dispatch.get("channel") or {}
    if (dispatch.get("channel_expectation") == "answer" or not actor.is_owner or not where.get("id") or where.get("privateDraft")
            or "channel_mention_agent" in dispatch or dispatch.get("channel_mention_by") != actor.id):
        return None
    registry = StaffRegistry(root)
    member = registry.member(dispatch["member"])
    role = registry.role(member["role"], persist_defaults=False)
    if (member["status"] != "active" or not role["enabled"] or not personal_codex_role(role)
            or not role.get("project_binding") or dispatch.get("role") != role["id"]
            or (project is not None and role["project_binding"] != project)):
        return None
    if starting and (dispatch.get("member_revision") != member["revision"]
                     or dispatch.get("role_revision") != role["revision"]):
        return None
    require_personal_codex_channel(root, saved, member, role)
    return where, member["id"], role["project_binding"]["name"]


def blocked_project(root, task, actor, number):
    """Recheck ownership and the exact stopped round before exposing a channel blocker."""
    if (not task or task.kind != "delegation" or task.status not in {"failed", "interrupted"}
            or task.collaboration["round"] != number):
        return None
    return _owner_project(root, task, actor)


def review_card(service, task, delivery_id):
    """Resolve the live card only for the current receipt of an already authorized review."""
    from src.workflow.members.delivery_cards import DeliveryCards

    where = task_origin(task)
    if not where or not delivery_id or channel_delivery_id(task) != delivery_id:
        return None
    card = DeliveryCards(service.registry.directory).latest(where["id"], where["thread"], card_id=delivery_id)
    if card and card["message"] == _current_receipt(task).get("deliveryMessageId"):
        return card
    return None


def _delivery_execution(root, ledger, owner, card, project):
    """Check the same project, staff and branch lineage for the UI and native session reuse."""
    import os
    from src.utils.ids import app_id

    if card["agent"] != app_id("agent", "member", os.path.realpath(root), card["staff"]):
        return None
    prior = ledger.load(card["task"], strict_io=True)
    if (not prior or prior.kind != "delegation" or prior.status != "done"
            or prior.collaboration["round"] != card["round"]):
        return None
    binding = _owner_project(root, prior, owner, starting=True, project=project)
    delivery = prior.collaboration.get("delivery") or {}
    if (not binding or binding[1:] != (card["staff"], card["project"])
            or binding[0].get("id") != card["channel"] or binding[0].get("thread") != card["thread"]
            or not delivery.get("files") or delivery.get("error")
            or any(delivery.get(key) != card[key] for key in ("branch", "head", "continues"))):
        return None
    return prior


def _review_followup(dispatch):
    # The server resolves the reply from a real delivery message. Textual
    # mentions of a work number alone cannot nominate a predecessor.
    return dispatch.get("channel_expectation") == "open" and bool(dispatch["channel"].get("deliveryId"))


def previous_work_delivery(root, task, project, branch, head) -> dict | None:
    """Only the exact prior owner delivery of an admitted, still-running project Work."""
    import sqlite3
    from src.agents.principal import OWNER, Principal
    from src.utils.ids import workspace_owner_id
    from src.workflow.board.channel_tasks import require_review_basis
    from src.workflow.members.channels import TeamChannels
    from src.workflow.members.delivery_cards import DeliveryCards

    if not branch or not head or not project:
        return None
    try:
        with TASK_STATE_LOCK:
            ledger = TaskLedger(root)
            current = ledger.load(task.id, strict_io=True)
            if (not current or current.kind != "delegation" or current.status != "running"
                    or (current.collaboration["dispatch"].get("channel_expectation") != "result"
                        and not _review_followup(current.collaboration["dispatch"]))
                    or any(current.collaboration[key] != task.collaboration[key] for key in ("round", "dispatch"))):
                return None
            owner = Principal(OWNER, workspace_owner_id(root), root)
            binding = _owner_project(root, current, owner, starting=True, project=project)
            if not binding:
                return None
            where, staff, name = binding
            service = TeamChannels(root, owner.id)
            service.check_task_mention(current)
            card = DeliveryCards(service.registry.directory).latest(
                where["id"], where["thread"], project=name, card_id=where.get("deliveryId"))
            if (not card or card["staff"] != staff or card["branch"] != branch or card["head"] != head
                    or where.get("deliveryRevision") not in {None, card["round"]}
                    or where.get("continuationOf") not in {None, card["task"]}):
                return None
            review_id = channel_review_id(card["id"])
            link = Board(root).read_work_predecessor(current.id, owner.id, review_id, card)
            if not link:
                return None
            review = ledger.load(review_id, strict_io=True)
            origin = task_origin(review)
            if (channel_delivery_id(review) != card["id"] or review_revision(review) != link["revision"]
                    or review.collaboration["review"] != "pending" or origin.get("issueId") != link["issueId"]
                    or origin.get("id") != card["channel"] or origin.get("thread") != card["thread"]
                    or origin.get("actorId") != owner.id or not origin.get("message")
                    or _current_receipt(review).get("deliveryMessageId") != card["message"]):
                return None
            require_review_basis(root, owner, review, for_continuation=True)
            return card if _delivery_execution(root, ledger, owner, card, project) else None
    except (OSError, sqlite3.Error, ValueError, LookupError, TypeError, AttributeError, RuntimeError):
        # Failure to prove lineage only disables reuse. Normal dispatch still checks its own authority.
        return None


def register_intake(root, task, *, actor, service, agent_id, mentions) -> dict | None:
    """Mirror an admitted owner request. Never alter the queued task or its evidence."""
    from src.workflow.members import channel_threads
    from src.workflow.members.delivery_cards import DeliveryCards

    if not actor.is_owner:
        return None
    with TASK_STATE_LOCK:
        saved = TaskLedger(root).load(task if isinstance(task, str) else task.id, strict_io=True)
        if not saved or saved.kind != "delegation" or saved.status not in {"queued", "running"}:
            return None
        binding = _owner_project(root, saved, actor, starting=True)
        if not binding:
            return None
        where, staff, project = binding
        channel, thread = where["id"], where["thread"]
        agent = {"type": "agent", "id": agent_id(root, staff)}
        with service.registry.while_actor_current(actor) as current:
            if where.get("continuationOf"):
                service.check_task_mention(saved, state=current, reattaching=True)
            else:
                service.check_task_mention(saved, state=current)
            service._find(current, actor, channel, archived=False, joined=True, permission="post")
            with service.history.database() as history:
                history.execute("BEGIN")
                source = service.history.find(history, channel, where["message"])
                if (staff not in mentions(source["body"])
                        or (not where.get("continuationOf") and not _asks_for_change(source["body"])
                            and not _review_followup(saved.collaboration["dispatch"]))
                        or (source["mission_card"] or "").startswith("spec:handoff:")
                        or channel_threads.read(history, thread).archived_at):
                    return None
                predecessor = DeliveryCards(service.registry.directory).latest(
                    channel, thread, card_id=where.get("deliveryId"), project=project)
                if where.get("deliveryId") and not predecessor:
                    return None
                if _review_followup(saved.collaboration["dispatch"]):
                    if (predecessor["message"] != source["reply_to"] or predecessor["staff"] != staff
                            or predecessor["agent"] != agent["id"] or predecessor["state"] != "open"):
                        return None
                    prior = delivery_work(root, predecessor["id"])
                    if not prior or not prior["current"] or prior["state"] != "in_review":
                        return None
                board = Board(root)
                number = saved.collaboration["round"]
                retry = number > 1 and any(item.get("kind") == "retried" and item.get("round") == number
                                           for item in saved.collaboration.get("messages", []))
                board.begin_intake(saved.id, {"type": "person", "id": actor.id}, _fields(source, agent, project),
                                   _origin(source), project, predecessor, retry_round=number if retry else None)
                inbox_events.notify_member(root, actor.id)
                return board.read_intake(saved.id, channel)


def finish_intake(root, task) -> dict | None:
    """Only settle a still-pending pointer. A replay cannot reopen an attached review."""
    if not task.id.startswith("task-channel-") or task.status not in {"done", "failed", "interrupted", "cancelled"}:
        return None
    where = (task.collaboration.get("dispatch") or {}).get("channel") or {}
    channel = where.get("id")
    if not channel:
        return None
    board = Board(root)
    work = board.read_intake(task.id, channel)
    if not work or work["state"] != "in_progress":
        return work
    with TASK_STATE_LOCK:
        saved = TaskLedger(root).load(task.id, strict_io=True)
        if saved and saved.status == task.status and saved.collaboration["round"] == task.collaboration["round"]:
            landed = saved.status == "done" and (saved.collaboration.get("delivery") or {}).get("branch")
            quota = saved.collaboration.get("quota")
            limited = saved.status == "failed" and isinstance(quota, dict) and quota.get("engine") == "codex"
            blocked = saved.status in {"failed", "interrupted"} and not limited
            if board.finish_intake(task.id, work["issueId"], restore=not landed, canceled=saved.status == "cancelled",
                                   quota_round=saved.collaboration["round"] if limited else None,
                                   blocked_round=saved.collaboration["round"] if blocked else None):
                inbox_events.notify_member(root, saved.collaboration["dispatch"].get("channel_mention_by"))
        return board.read_intake(task.id, channel)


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
    pending = Board(root).additions_pending(link["issue_id"])
    current = current and not pending
    accepted = current and link["state"] == "done" and task.collaboration.get("review") == "accepted"
    return {"issueId": link["issue_id"], "issueNumber": link["number"], "title": link["title"],
            "revision": link["revision"],
            "current": current, "state": link["state"], "accepted": accepted,
            **({"pendingAdditions": True} if pending else {})}


def can_continue_delivery(root, actor, issue, review, service, *, message_id=None) -> bool:
    """An unquoted reply must be unambiguous. A targeted one must match the exact receipt."""
    import sqlite3
    from src.workflow.members.delivery_cards import DeliveryCards
    from src.workflow.staff.projects import target

    try:
        where = task_origin(review)
        if (not actor.is_owner or issue["status"] != "in_review" or where.get("actorId") != actor.id
                or review.collaboration["review"] != "pending" or where.get("issueId") != issue["id"]):
            return False
        if message_id is not None and (not message_id or message_id != _current_receipt(review).get("deliveryMessageId")):
            return False
        card = DeliveryCards(service.registry.directory).latest(
            where["id"], where["thread"], card_id=channel_delivery_id(review) if message_id else None)
        if (not card or card["state"] != "open" or card["id"] != channel_delivery_id(review)
                or card["message"] != _current_receipt(review).get("deliveryMessageId")
                or card["staff"] != review.collaboration["dispatch"]["member"]
                or issue.get("assignee") != {"type": "agent", "id": card["agent"]}):
            return False
        prior = _delivery_execution(root, TaskLedger(root), actor, card, target(card["project"]))
        if not prior:
            return False
        service.check_task_mention(prior)
        work = delivery_work(root, card["id"])
        return bool(work and work["current"] and work["state"] == "in_review"
                    and work["issueId"] == issue["id"] and work["revision"] == review_revision(review))
    except (OSError, sqlite3.Error, ValueError, LookupError, TypeError, AttributeError, RuntimeError):
        # A failed continuity check must never change the original review permissions.
        return False


def verified_receipt_delivery(root, actor, card, row, *, channel_id, thread) -> dict | None:
    """Match a visible channel receipt to the current review and owner project before shortening it."""
    work = delivery_work(root, card["id"])
    if not work or not work["current"] or work["state"] != "in_review":
        return None
    task = TaskLedger(root).load(card["task"], strict_io=True)
    if not task or task.status != "done" or task.result.strip() != row["body"]:
        return None
    binding = _owner_project(root, task, actor, starting=True)
    delivery = task.collaboration.get("delivery") or {}
    if (not binding or binding[1:] != (card["staff"], card["project"]) or binding[0].get("id") != channel_id
            or binding[0].get("thread") != thread or binding[0].get("message") != row["meta"].get("replyTo")
            or card["round"] != task.collaboration["round"]
            or any(card[key] != delivery.get(key) for key in ("branch", "head", "continues"))):
        return None
    return delivery


def register_delivery(root, task, card_id, *, actor, service, agent_id, mentions) -> dict | None:
    """Project an already posted, direct owner request. Do not accept or run it again."""
    from src.workflow.members.delivery_cards import DeliveryCards
    from src.workflow.staff.codex_channel_sessions import has_channel_session

    if not has_channel_session(root, task.id):
        return None
    with TASK_STATE_LOCK:
        saved = TaskLedger(root).load(task.id, strict_io=True)
        if not saved or saved.kind != "delegation" or saved.status != "done":
            return None
        state = saved.collaboration
        delivery = state.get("delivery") or {}
        if (not delivery.get("head") or not delivery.get("files") or delivery.get("error")
                or state.get("round") != task.collaboration.get("round")):
            return None
        binding = _owner_project(root, saved, actor)
        if not binding:
            return None
        where, staff, project = binding
        with service.registry.while_actor_current(actor) as current:
            service.check_task_mention(saved, state=current)
            service._find(current, actor, where["id"], archived=False, joined=True, permission="post")
            card = DeliveryCards(service.registry.directory).latest(
                where["id"], where["thread"], card_id=card_id, project=project)
            agent = {"type": "agent", "id": agent_id(root, staff)}
            if (not card or card["task"] != saved.id or card["round"] != state["round"]
                    or card["staff"] != staff or card["agent"] != agent["id"]
                    or any(card[key] != delivery.get(key) for key in ("branch", "head", "continues"))):
                return None
            with service.history.database() as history:
                history.execute("BEGIN")
                source = service.history.find(history, where["id"], where["message"])
                reply = service.history.find(history, where["id"], card["message"])
                if (staff not in mentions(source["body"])
                        or (source["mission_card"] or "").startswith("spec:handoff:")
                        or service.history.author(reply["author"]) != agent or reply["reply_to"] != source["id"]
                        or reply["client"] != f"{saved.id}:{state['round']}"):
                    return None
                created = _attach_topic_review(root, actor, service.history, history, source, card, agent,
                                               delivery.get("requirementLocations", {}), where.get("deliveryId"))
    if created:
        inbox_events.notify_members(root, (actor.id,))
    return delivery_work(root, card_id)


def _attach_topic_review(root, actor, history, db, source, card, agent, locations, reply_delivery):
    """Register the shared delivery itself, never the private session or its transcript."""
    from src.workflow.home_identity import ensure_home_identity
    from src.workflow.members.team_context import resolved_context, work_facts, work_source

    board, ledger = Board(root), TaskLedger(root)
    channel, thread, delivery = card["channel"], card["thread"], card["id"]
    origin = _origin(source)
    fields = _fields(source, agent, card["project"])
    title = fields["title"]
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
        prior = None
        if previous:
            prior = ledger.load(previous["task_id"], strict_io=True)
            if (channel_delivery_id(prior) != previous["delivery_id"] or task_origin(prior) != where
                    or review_revision(prior) != previous["revision"] or prior.collaboration["review"] != "pending"):
                raise WorkChanged("上次交付已变化，请检查原工作")
        from src.workflow.board.requirement_review import requirements

        task_id = channel_review_id(delivery)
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
            receipt["deliveryMessageId"] = card["message"]
            receipt["requirements"] = requirements(conn, issue["id"], card, original, source, history, db,
                                                   prior, locations, reply_delivery)
            CollaborationService(root, f"private-channel-draft:{task_id}").submit_managed_work_review(
                task_id, title, card["staff"], where, summary, receipt, expected_round=None)
        board.attach_channel_review(conn, card, issue, task_id, revision, actor.id, summary)
        return True
