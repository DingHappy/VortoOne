"""A read-only index of work explicitly associated with a team channel."""
from __future__ import annotations

import re

from src.web import app_board, app_channel_agents, app_views as views
from src.workflow.board.channel_tasks import dispatch_view
from src.workflow.board.store import Board, STAGES
from src.workflow.members.mission_drafts import MissionDrafts
from src.workflow.members.person_mention_proxy import shared_recipient
from src.workflow.members.registry import Missing
from src.workflow.members.team_context import shared_background
from src.workflow.staff.registry import StaffRegistry
from src.workflow.tasks.tasks import TaskLedger, is_private_channel_draft

_RECENT_TASKS = 500  # Same retained window as the general staff work view.
_TASK_STATES = {"queued": "todo", "running": "in_progress", "blocked": "paused", "paused": "paused",
                "done": "done", "failed": "failed", "interrupted": "failed", "cancelled": "canceled"}
_MISSION_STATES = {"proposed": "todo", "active": "in_progress", "paused": "paused",
                   "awaiting_close": "in_review", "done": "done", "canceled": "canceled"}
_OPEN_STATES = {"todo", "in_progress", "in_review", "paused"}
_LEADING_MENTIONS = re.compile(r"^(?:@[A-Za-z0-9][A-Za-z0-9_-]*[\s,:，：]*)+")


def _title(body, fallback):
    body = _LEADING_MENTIONS.sub("", app_channel_agents.clean(body, 500))
    return body[:120].strip() or fallback


def _item(identifier, title, state, kind, updated, *, assignee=None, **links):
    return {"id": identifier, "title": title, "state": state, "kind": kind, "updatedAt": views._iso(updated),
            **({"assigneeName": assignee} if assignee else {}),
            **{key: value for key, value in links.items() if value is not None}}


def _links(sources, thread_id=None, message_id=None):
    thread = sources.get(thread_id)
    return {"threadId": thread_id if thread is not None and thread["thread"] is None else None,
            "messageId": message_id if message_id in sources else None}


def _review_hint(board, actor, issue, run, *, private=False):
    """A transient, viewer-specific label, never a substitute for the actual review action."""
    import sqlite3
    from src.utils.state_dir import state_dir
    from src.workflow.home_identity import HomeIdentityError, IDENTITY_DIRECTORY

    job = issue["_channel_task"]
    try:
        # Only local Codex reviews require a machine identity. Reading a hint
        # must not create one, including when a member commissioned a text draft.
        if run.get("channelDeliveryId") and not (state_dir(board.root) / IDENTITY_DIRECTORY / "identity.json").is_file():
            return None
        options = app_board.review_options(board, issue, actor, job, run, reviewer_only=True)
        if not options or board.read_message_task(issue["id"]) != job:
            return None  # The Board may have advanced while checking the submission.
        if private and run.get("channelDeliveryId") and (options.get("canAccept") or options.get("verificationBlocker")):
            from src.web import app_channel_tasks, app_channels

            task = TaskLedger(board.root).load(run["taskId"], strict_io=True)
            stop = app_channel_tasks.check_stop(app_channels.channels(board.root), task, run["channelDeliveryId"],
                                                options.get("verificationBlocker"))
            if stop and board.read_message_task(issue["id"]) == job:
                return {"blockedPhase": stop["blocker"]}
    except (Missing, HomeIdentityError, OSError, ValueError, sqlite3.Error):
        return None
    if options.get("pendingAdditions"):
        return {"reviewHint": "updating"}
    if options.get("basisChanged"):
        return {"reviewHint": "changed"}
    if options.get("canAccept"):
        review = options.get("requirementReview", {})
        missing = review.get("unavailableCount", 0) + sum("evidence" not in row for row in review.get("items", []))
        concerns = sum(row.get("concern") == "unconfirmed" for row in review.get("items", []))
        concerns += len(options.get("reportReview", {}).get("items", []))
        return {"reviewHint": "yours", **({"unlocatedRequirements": missing} if missing else {}),
                **({"reviewConcerns": concerns} if concerns else {})}
    return None


def _private_issue(board, work):
    """Match the exact channel source and revision of an already authorized overview row."""
    issue = board.read_issue(work["id"])
    source = (issue or {}).get("source") or {}
    if (not issue or issue["status"] != work["status"] or issue["number"] != work["number"]
            or issue.get("updatedAt") != work.get("updatedAt") or issue.get("assignee") != work.get("assignee")
            or source.get("channelId") != work.get("channelId") or source.get("messageId") != work.get("messageId")):
        return None
    return issue


def private_work_review(board, actor, work):
    """Use the channel card's reviewer-only counts for one already visible private query."""
    issue = _private_issue(board, work)
    if not issue or issue["status"] != "in_review":
        return None
    from src.web.app_channel_tasks import _project_phase, blocked_work

    if stop := next(blocked_work(board, actor, issue_id=issue["id"]), None):
        return {"blockedPhase": _project_phase(stop[1])}
    job = board.read_message_task(issue["id"])
    if not job or not job["follow_dispatch"]:
        return None
    run = dispatch_view(board, issue, submission=job)
    if not run or not run.get("channelDeliveryId") or run["state"] != "in_review":
        return None
    hint = _review_hint(board, actor, {**issue, "_channel_task": job}, run, private=True)
    if hint:
        return {**hint, "revision": run["revision"]}


def _private_phase(board, row):
    from src.web.app_channel_tasks import project_progress

    issue = _private_issue(board, row)
    job = board.read_message_task(row["id"]) if issue else None
    if not job or not job["follow_dispatch"] or not (job["task_id"] or "").startswith("task-channel-"):
        return None
    task = TaskLedger(board.root).load(job["task_id"], strict_io=True)
    progress = project_progress(board.root, task, row["channelId"])
    if progress and progress["issueNumber"] == row["number"] and board.read_message_task(row["id"]) == job:
        return progress["phase"]
    return None


def private_work_signals(root, actor, agent_id, works):
    """Bound the extra reads on the polling path. Keep hints out of session bindings and saved questions."""
    import sqlite3

    board = Board(root)
    limits = {"review": 5, "phase": 5}
    hints = {}
    for row in sorted(works, key=lambda item: item.get("updatedAt") or "", reverse=True):
        if row.get("assignee") != {"type": "agent", "id": agent_id} or not row.get("messageId"):
            continue
        if row["status"] not in {"in_review", "in_progress", "todo", "failed", "paused"}:
            continue
        kind = "review" if row["status"] == "in_review" else "phase"
        if not limits[kind]:
            continue
        limits[kind] -= 1
        try:
            value = private_work_review(board, actor, row) if kind == "review" else _private_phase(board, row)
        except (Missing, OSError, ValueError, sqlite3.Error):
            continue
        if kind == "review" and value and "blockedPhase" in value:
            hints[row["id"]] = {"phase": value["blockedPhase"]}
        elif value:
            hints[row["id"]] = {kind: value}
    return [{**row, **hints.get(row["id"], {})} for row in works]


def status_items(root, service, actor, channel_id, agent_id, message, number):
    """Only Board work shareable with the entire channel, never the viewer's personal receipts."""
    from src.workflow.members.team_context import work_source

    board = Board(root)
    with service.history.database() as conn:
        thread = message.get("threadId") if not number else None
        if not number and not thread and (reply := (message.get("meta") or {}).get("replyTo")):
            source = service.history.find(conn, channel_id, reply)
            thread = source["thread"] or source["id"]

        def eligible(issue):
            if number and str(issue["number"]) != number:
                return False
            if not number and not thread and (issue.get("assignee") != {"type": "agent", "id": agent_id}
                                              or issue["status"] not in _OPEN_STATES):
                return False
            return work_source(service.history, conn, issue, channel_id, thread) is not None

        issues, _ = board.channel_work(channel_id, actor_id=actor.id, actor_kind=actor.kind,
                                       can_see=eligible, limit=3)

    items = []
    for issue in issues:
        job = issue.get("_channel_task")
        run = dispatch_view(board, issue, submission=job) if job and job["follow_dispatch"] else None
        items.append({"issueNumber": issue["number"], "title": issue["title"],
                      "state": run["state"] if run else issue["status"],
                      "taskId": run and run["taskId"], "pending": run and run.get("pendingAdditions"),
                      "revision": run and run.get("revision")})
    return items


def read(root, service, actor, channel_id, *, limit):
    people = {(person["type"], person["id"]): person["name"] for person in service.roster(actor, channel_id)}
    staff = {person["id"]: person["name"] for person in StaffRegistry(root).members()}
    people.update({("agent", views.member_agent_id(root, key)): name for key, name in staff.items()})

    limit_with_extra = limit + 1
    missions = MissionDrafts(service).channel_work(actor, channel_id, limit=limit_with_extra)
    board = Board(root)
    issues, receipts = board.channel_work(
        channel_id, actor_id=actor.id, actor_kind=actor.kind,
        can_see=lambda issue: app_board.can_see(issue, actor, readable_channel=channel_id), limit=limit_with_extra,
    )
    tasks = TaskLedger(root).list(limit=_RECENT_TASKS)
    runs = []
    source_ids = [row["thread_id"] for row in missions]
    for issue in issues:
        source_ids.extend((issue["source"].get("threadId"), issue["source"].get("messageId")))
    for task in tasks:
        dispatch = task.collaboration.get("dispatch") if isinstance(task.collaboration, dict) else None
        where = dispatch.get("channel") if isinstance(dispatch, dict) else None
        if (task.kind != "delegation" or not isinstance(where, dict) or where.get("id") != channel_id
                or dispatch.get("source") != "staff" or not isinstance(dispatch.get("member"), str)
                or dispatch.get("mission") or not isinstance(task.status, str) or task.status not in _TASK_STATES):
            continue
        if receipts.get(task.id, {}).get("channel_delivery"):
            continue  # Revisions of a project delivery are represented by the same review issue.
        if is_private_channel_draft(task):
            if "issueId" in where:
                continue  # The work is represented exactly once by the linked issue.
            source = dispatch.get("initiator")
            if source is not None and not isinstance(source, dict):
                continue
            initiator = source.get("id") if source else None
            if where.get("actorId") != actor.id or initiator != (actor.id if actor.is_member else None):
                continue
        else:
            if "privateDraft" in where or "actorId" in where or not all(
                isinstance(where.get(key), str) and where[key] for key in ("thread", "message")
            ):
                continue
            source_ids.extend((where.get("thread"), where.get("message")))
        runs.append((task, dispatch, where))

    sources = service.history.work_sources(channel_id, source_ids)
    items = []
    for task, dispatch, where in runs:
        assignee = staff.get(dispatch.get("member"))
        state = _TASK_STATES[task.status]
        if is_private_channel_draft(task):
            receipt = receipts.get(task.id, {})
            if receipt.get("issue_id"):
                continue  # The real issue carries the current review and completion state.
            if receipt.get("status") == "agent_failed" and state != "canceled":
                state = "failed"
            title = _title(receipt.get("title"), "智能体草稿")
            items.append(_item(task.id, title, state, "assignment", task.updated or task.created,
                               assignee=assignee, resultPreview=receipt.get("preview") or None))
        else:
            trigger = sources.get(where.get("message")) or sources.get(where.get("thread"))
            title = _title(trigger["body"] if trigger is not None else "", "频道智能体任务")
            items.append(_item(task.id, title, state, "run", task.updated or task.created, assignee=assignee,
                               **_links(sources, where.get("thread"), where.get("message"))))
    for row in missions:
        state = _MISSION_STATES.get(row["current_status"])
        if state is not None:
            items.append(_item(row["id"], row["title"], state, "mission", row["updated"],
                               assignee=staff.get(row["staff_id"]), **_links(sources, row["thread_id"])))
    reviews = {}
    for issue in issues:
        if issue["status"] in STAGES:
            assignee = issue.get("assignee") or {}
            source = issue["source"]
            job = issue.get("_channel_task")
            run = dispatch_view(board, issue, submission=job, include_result=True) if job else None
            state = run["state"] if run and job["follow_dispatch"] else issue["status"]
            preview = run.get("result", "")[:500] if run else ""
            peer = run.get("peer") if run and job["follow_dispatch"] and state == "in_review" else None
            links = _links(sources, source.get("threadId"), source.get("messageId"))
            if source.get("type") == "message":
                original = sources.get(source.get("messageId"))
                links = {"messageId": original["id"], "threadId": original["thread"]} if original is not None else {}
            report = run and job["follow_dispatch"] and run.get("textDelivery")
            if run and job["follow_dispatch"] and state == "in_review" and (run.get("channelDeliveryId") or report):
                reviews[issue["id"]] = issue, run
            items.append(_item(issue["id"], issue["title"], state, "assignment", issue["updatedAt"],
                               assignee=people.get((assignee.get("type"), assignee.get("id"))),
                               issueId=issue["id"], issueNumber=issue["number"], resultPreview=preview or None,
                               deliveryRevision=(run["revision"] if state == "in_review" and run
                                                 and (run.get("channelDeliveryId") or report) else None),
                               textDelivery=True if report else None,
                               pendingAdditions=True if report and run.get("pendingAdditions") else None,
                               progressRecipientId=(shared_recipient(issue, channel_id) if links.get("messageId")
                                                    and (assignee.get("type"), assignee.get("id")) in people else None),
                               reviewer=peer["handle"] if peer else None, reviewState=peer["state"] if peer else None,
                               **links))

    from src.workflow.members import channel_consensus
    from src.web import app_members
    agreements = channel_consensus.board(service.history, actor, channel_id,
                                         approves=app_members.may_approve(root, actor))
    items.sort(key=lambda item: (item["state"] in _OPEN_STATES, item["updatedAt"], item["id"]), reverse=True)
    for item in items[:limit]:
        if item.get("deliveryRevision") and item["id"] in reviews:
            if hint := _review_hint(board, actor, *reviews[item["id"]]):
                item.update(hint)
    # Access might have changed while reading the independent stores.
    if not service.can_read(actor, channel_id):
        raise Missing("没有这个频道")
    shared = shared_background(root)
    return {"items": items[:limit], "hasMore": len(items) > limit, **agreements,
            **({"context": shared} if shared else {})}
