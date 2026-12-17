"""Create member-scoped board tasks from a verified team message."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from hashlib import sha256

from src.web import app_board, app_channels, app_members
from src.workflow.board.channel_tasks import channel_delivery_id, is_managed_delivery, launch_message_task, review_actor
from src.workflow.board.store import Board, MAX_DESCRIPTION
from src.workflow.members.registry import Damaged, Missing, Refused


def _project_phase(task) -> str:
    from src.agents.team_delivery import NO_CHANGES
    from src.workflow.staff.executions import execution_projection

    if task.status == "queued":
        return "queued"
    if task.status == "blocked":
        return "waiting"
    if task.status == "cancelled":
        return "stopped"
    if task.status == "failed" and task.error == NO_CHANGES:
        return "unchanged"
    observation = execution_projection(task)
    snapshot = observation["snapshot"] if observation and not observation["stale"] else {}
    failure = (snapshot.get("error") or {}).get("code")
    if failure == "rate_limited" or (task.status == "failed" and task.collaboration.get("quota")):
        return "quota"
    if task.status in {"failed", "interrupted"} or snapshot.get("state") in {"failed", "cancelled"}:
        return "failed"
    if observation and observation["stale"]:
        return "unknown"
    if task.status == "done" or snapshot.get("state") == "finished":
        return "checking"
    if snapshot.get("state") == "waiting_user":
        return "waiting"
    if snapshot.get("state") != "running":
        return "preparing"
    return "edited" if snapshot.get("native_state") == "file_change" else "working"


def project_progress(root, task, channel_id):
    """Only show an admitted, channel-visible project task. No transcript, path or command crosses this boundary."""
    from src.workflow.board.channel_deliveries import intake_work

    if not task or not task.id.startswith("task-channel-"):
        return None
    dispatch = (task.collaboration or {}).get("dispatch") or {}
    source = dispatch.get("channel") or {}
    if (source.get("id") != channel_id or source.get("privateDraft") or not dispatch.get("channel_mention_by")
            or "channel_mention_agent" in dispatch):
        return None
    try:
        work = intake_work(root, task.id, channel_id)
    except (OSError, sqlite3.Error, ValueError):
        return None
    if not work or work["state"] not in {"in_progress", "failed", "canceled", "paused", "todo"}:
        return None
    phase = "failed" if work["state"] == "failed" and task.status == "done" else _project_phase(task)
    return {"issueNumber": work["issueNumber"], "phase": phase, "title": work["title"]}


def delivery_work(root: str, card_id: str) -> dict | None:
    from src.workflow.board.channel_deliveries import delivery_work as lookup

    return lookup(root, card_id)


def attach_channel_delivery(root: str, task, card_id: str) -> dict | None:
    from src.agents.principal import OWNER, Principal
    from src.web import app_channel_agents, app_views as views
    from src.workflow.board.channel_deliveries import register_delivery

    return register_delivery(root, task, card_id, actor=Principal(OWNER, views.owner_id(root), root),
                             service=app_channels.channels(root), agent_id=views.member_agent_id,
                             mentions=app_channel_agents.mention_handles)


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
        if channel.get("local_only"):
            raise Refused("本机问答消息不能转到工作看板")
        if not app_board.can_edit(root, actor):
            raise Refused("你没有编辑看板的权限")
        with service.history.database() as conn:
            row = service.history.find(conn, channel_id, message_id)
            from src.workflow.members import channel_threads
            channel_threads.read(conn, row["thread"] or row["id"]).allow_reply()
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


def _draft_prompt(issue, source):
    """Use the same uncut input before reservation and again at assignment."""
    from src.workflow.staff.service import ASSIGNMENT_PROMPT_LIMIT

    description = issue["description"].strip()
    source = source.replace("\0", "").strip()
    lines = [f"看板任务：{issue['title'].strip()}"]
    if description:
        lines.extend(("", description))
    if issue.get("criteria"):
        # The API supplies strings. The persisted issue also has ids and review flags.
        lines.extend(("", "验收项："))
        for item in issue["criteria"]:
            text = item if isinstance(item, str) else item["text"]
            lines.append("- " + text.strip())
    if issue.get("dueDate"):
        lines.extend(("", "截止：" + issue["dueDate"]))
    if source and source != description:
        lines.extend(("", "原频道消息：", source))
    prompt = "\n".join(lines)
    if len(prompt) > ASSIGNMENT_PROMPT_LIMIT:
        raise ValueError("任务说明、验收项和原频道消息合计过长，请精简后再派给智能体。")
    # The number is assigned by the board transaction. Never displace a requirement to include it.
    if issue.get("number"):
        label = f" #{issue['number']}"
        if len(prompt) + len(label) <= ASSIGNMENT_PROMPT_LIMIT:
            prompt = prompt.replace("看板任务", "看板任务" + label, 1)
    return prompt


def reserve(root, service, actor, channel_id, message_id, client_id, body, *, text_delivery=False):
    fingerprint = sha256(json.dumps([channel_id, message_id, body], sort_keys=True).encode()).hexdigest()
    board = Board(root)
    target = body["assignee"]
    with _source(root, service, actor, channel_id, message_id) as (source, text, roster, _):
        if (target["type"], target["id"]) not in roster:
            raise Refused("这位负责人不在频道里，或你无法分派给他")
        fields = body if body["description"].strip() else {**body, "description": text.replace("\0", "")[:MAX_DESCRIPTION]}
        if target["type"] == "agent" and not text_delivery:
            _draft_prompt(fields, text)
        return board.create_from_message(app_board._actor_of(actor), fields, source,
                                         client_id=client_id, fingerprint=fingerprint, text_delivery=text_delivery)


def launch(root, service, actor, issue, submission):
    """Runs on the event loop thread to enqueue in the existing staff pool."""
    from src.gateway.audit import append_audit
    from src.scheduling.staff_runner import get_staff_service
    from src.workflow.home_identity import ensure_home_identity

    board = Board(root)
    issue_id, task_id = issue["id"], submission["task_id"]
    source = issue["source"]
    channel_id, message_id = source["channelId"], source["messageId"]

    def start(current):
        with _source(root, service, actor, channel_id, message_id) as (origin, text, _, staff):
            handle = staff.get(current["assignee"]["id"])
            if handle is None:
                raise Refused("你无法分派给这个智能体")
        thread = origin["threadId"] or origin["messageId"]
        where = {"id": channel_id, "actorId": actor.id, "privateDraft": True, "issueId": issue_id,
                 "thread": thread, "message": origin["messageId"]}
        from src.workflow.members.team_context import read_context
        basis = read_context(root, actor, where, full_spec=False)
        spec = basis["facts"].get("approvedHandoff")
        if isinstance(spec, dict):
            where["specId"] = spec["id"]
        if actor.is_owner:
            where["ownerIdentity"] = ensure_home_identity(root)

        def audit():
            return append_audit(root, {"category": "decision", "decision": "allowed",
                "decision_source": "user" if actor.is_owner else "member", "operation_kind": "execute",
                "operation": "从频道消息分派任务", "channel": channel_id, "message": message_id,
                "initiator": actor.id, "task": task_id, "agent": handle}, durable=True)

        if task_id.startswith("task-report-"):
            from src.workflow.board.channel_reports import report_prompt
            prompt = report_prompt(service, actor, origin, text)
            assignment = ("按原请求交付一份可供验收的完整文字稿。标明资料来源和统计口径，只用提供的资料，"
                          "缺资料时列出待补项，不编造事实或数字，不对外发送。修订时保留此前要求并返回完整新版。")
        else:
            prompt = _draft_prompt(current, text)
            assignment = "根据任务说明和验收项完成工作。原频道消息只用于理解任务背景。"
        return get_staff_service(root).assign_channel_draft(
            f"private-channel-draft:{task_id}",
            {"member": handle, "prompt": prompt.replace("\0", "").strip(),
             "acceptance": [assignment], "delivery": "review"},
            task_id=task_id, initiator=actor.id if actor.is_member else None, channel=where, audit=audit,
        )

    launch_message_task(board, issue, task_id, start)


def review(root, actor, issue_id, decision, *, owner_proof):
    """One request against one specific submission. Only the original caller may start another run."""
    from src.gateway.audit import append_audit
    from src.scheduling.staff_runner import get_staff_service
    from src.workflow.board.channel_tasks import message_channel, review_message_task
    from src.workflow.board.store import NotFound

    if actor.is_owner and not owner_proof:
        raise Refused("请使用已验证的所有者身份")
    board = Board(root)
    issue = board.issue(issue_id)
    channel_id = message_channel(issue)
    if not channel_id or not app_board.can_see(issue, actor):
        raise NotFound("没有这张频道任务卡")
    service = app_channels.channels(root)
    with _source(root, service, actor, channel_id, issue["source"]["messageId"]) as (_, _, _, staff):
        handles = dict(staff)

    action, version = decision.action, decision.revision

    def audit(task):
        return append_audit(root, {"category": "decision", "decision": "allowed",
            "decision_source": "user" if actor.is_owner else "member",
            "operation_kind": "write" if action == "accept" or (action == "rework" and is_managed_delivery(task)) else "execute",
            "operation": {"peer": "邀请复核", "accept": "验收频道工作", "rework": "退回修改"}[action],
            "channel": channel_id, "task": task.id, "round": version, "initiator": actor.id,
            "agent": handles.get(decision.agentId) if action == "peer" else task.collaboration["dispatch"]["member"]},
            durable=True)

    review_message_task(board, actor, issue_id, channel_id, handles, decision, get_staff_service(root), audit,
                        approves=app_members.may_approve(root, actor),
                        approver=app_members.approver_label(root, actor))
    return app_board.get(root, actor, issue["number"])


def blocked_work(board, actor, *, issue_id=None):
    """Re-authorize each current channel stop, including a failed revision of a pending delivery."""
    from src.utils.state_dir import state_dir
    from src.web.app_views import member_agent_id
    from src.workflow.board.channel_deliveries import blocked_project
    from src.workflow.home_identity import HomeIdentityError, IDENTITY_DIRECTORY
    from src.workflow.members import channel_threads
    from src.workflow.members.channel_history import AGENT_AUTHOR
    from src.workflow.staff.channel_progress import run_progress
    from src.workflow.tasks.tasks import TaskLedger

    root = board.root
    if actor.is_member or not (state_dir(root) / IDENTITY_DIRECTORY / "identity.json").is_file():
        return
    candidates = board.blocked_intakes(actor.id, issue_id=issue_id)
    if not candidates:
        return
    service, ledger = app_channels.channels(root), TaskLedger(root)
    for candidate in candidates:
        issue, execution, number, thread, project = candidate
        channel = issue["channelId"]
        try:
            task = ledger.load(execution, strict_io=True)
            binding = blocked_project(root, task, actor, number)
            if not binding:
                continue
            where, staff, name = binding
            agent = member_agent_id(root, staff)
            if (name != project or where["id"] != channel or where["thread"] != thread
                    or issue["assignee"] != {"type": "agent", "id": agent}):
                continue
            with service.registry.while_actor_current(actor) as state:
                service.check_task_mention(task, state=state, stopped_issue=issue["id"])
                room, _ = service._find(state, actor, channel, archived=False, joined=True, permission="post")
                if room.get("local_only"):
                    continue
                with service.history.database() as conn:
                    conn.execute("BEGIN")
                    channel_threads.read(conn, thread).allow_reply()
                    original = service.history.find(conn, channel, issue["source"]["messageId"])
                    if (original["thread"] or original["id"]) != thread:
                        continue
                    reply = conn.execute(
                        "SELECT id FROM messages WHERE channel = ? AND author = ? AND client = ? "
                        "AND thread = ? AND reply_to = ?",
                        (channel, AGENT_AUTHOR + agent, f"{execution}:{number}", thread, where["message"])).fetchone()
                    # A stopped worker can be interrupted before posting a reply.
                    anchor = service.history.find(conn, channel, reply["id"] if reply else where["message"])
            if candidate not in board.blocked_intakes(actor.id, issue_id=issue["id"]):
                continue
            source = {"issueId": issue["id"], "issueNumber": issue["number"], "channelId": channel,
                      "threadId": thread, "messageId": anchor["id"]}
            reason = run_progress(task).get("blocker") or "failed"
            if (reply and not where.get("specId") and not where.get("continuationOf")
                    and reason in {"no_changes", "failed", "interrupted", "timeout", "login", "model", "busy", "unavailable"}
                    and not board.additions_pending(issue["id"])):
                source["allowResume"] = True
        except (HomeIdentityError, LookupError, OSError, ValueError, sqlite3.Error):
            continue
        yield issue, task, source, reason


def check_stop(service, task, delivery_id, required):
    """Use the verified card from this exact authorized review. Never forward test output."""
    from src.agents.codex_channel_verify import MISSING_DEPENDENCY
    from src.workflow.board.channel_deliveries import review_card

    card = review_card(service, task, delivery_id)
    if not card:
        return None
    if card["verified"] is False:
        reason = "dependencies" if card["verify_output"] == MISSING_DEPENDENCY else "verification"
    elif required == "not_run" and card["verified"] is None:
        reason = "not_run"
    else:
        return None
    return {"channelId": card["channel"], "threadId": card["thread"], "messageId": card["message"], "blocker": reason}


def waiting_reviews(root, actor, *, issue_id=None):
    """Eligible review actions against the current source and submission revision."""
    from src.scheduling.staff_runner import get_staff_service
    from src.workflow.board.channel_tasks import (message_channel, peer_for, peer_in_progress, require_review_basis,
                                                  review_verification_blocker, submitted_task)
    from src.workflow.board.store import BoardError, WorkChanged
    from src.workflow.members.channel_threads import ThreadArchived
    from src.workflow.tasks.collaboration import MAX_ROUNDS

    service = app_channels.channels(root)
    board = Board(root)
    approves = app_members.may_approve(root, actor)     # 有批准权限的人也看别人发起、等验收的工作（ADR-039 决定 6）
    try:
        candidates = board.waiting_message_tasks(actor_id=actor.id if actor.is_member and not approves else None)
    except (BoardError, sqlite3.Error) as error:
        raise Damaged("频道工作提交记录不可用") from error
    for issue, job in candidates:
        if issue_id is not None and issue["id"] != issue_id:
            continue
        channel = message_channel(issue)
        if not channel:
            continue
        task_id, revision = job["task_id"], job["revision"]
        try:
            task = submitted_task(root, issue["id"], channel, job, task_id, revision)
        except WorkChanged:
            continue
        if task.collaboration["review"] != "pending":
            continue
        channel_delivery = channel_delivery_id(task)
        if channel_delivery and (not actor.is_owner or actor.id != review_actor(job)):
            continue
        try:
            with _source(root, service, actor, channel, issue["source"]["messageId"]) as (source, _, _, staff):
                handles = dict(staff)
        except (Missing, Refused, ThreadArchived):
            continue
        try:
            basis = require_review_basis(root, actor, task)
        except (WorkChanged, Refused):
            if not channel_delivery and is_managed_delivery(task) and actor.is_owner and actor.id == review_actor(job):
                if revision < MAX_ROUNDS and not peer_in_progress(peer_for(root, task, revision)):
                    yield (issue, task, source, ["rework"])
            continue
        agent = task.collaboration["dispatch"]["member"]
        peer = peer_for(root, task, revision)
        actions = []
        required = review_verification_blocker(root, task, basis, issue) if approves else None
        if approves:
            if any(not criterion["done"] for criterion in issue["criteria"]):
                actions.append("check")
            elif not peer_in_progress(peer) and not required:
                actions.append("accept")
        if channel_delivery:
            # Only the inbox projection uses the Board revision. Do not alter the stored task.
            from dataclasses import replace
            if stop := check_stop(service, task, channel_delivery, required):
                from src.workflow.board.channel_deliveries import can_continue_delivery
                from src.workflow.board.channel_tasks import task_origin

                source = stop
                if (not task_origin(task).get("specId") and not peer_in_progress(peer)
                        and can_continue_delivery(root, actor, issue, task, service, message_id=stop["messageId"])):
                    source["allowResume"] = True
                actions = []  # The original delivery still owns all review decisions.
            task = replace(task, collaboration={**task.collaboration, "round": revision})
        elif is_managed_delivery(task):
            if actor.is_owner and actor.id == review_actor(job):
                if peer is None and set(handles.values()) - {agent}:
                    actions.append("peer")
                if revision < MAX_ROUNDS and not peer_in_progress(peer):
                    actions.append("rework")
        elif actor.id == review_actor(job) and handles.get((issue["assignee"] or {}).get("id")) == agent:
            staff_service = get_staff_service(root)
            try:
                member, role = staff_service.execution_identity(task)
                staff_service.check(member, role, task=task)
            except (LookupError, ValueError, Refused):
                pass
            else:
                if peer is None and set(handles.values()) - {agent}:
                    actions.append("peer")
                if revision < MAX_ROUNDS and not peer_in_progress(peer):
                    actions.append("rework")
        if actions or source.get("blocker"):
            yield (issue, task, source, actions)
