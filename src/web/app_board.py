"""新版界面的任务看板：谁能看、谁能改，卡片的界面形状，以及「交给 agent」。

- 所有者看、改所有卡片。成员：看可见范围包含自己的（所有人可见、名单里有他、他建的、他负责的）；
  新建和编辑要「编辑资料」（material.edit）；删除只限建卡的人和所有者。
- 交给 agent：经现有的派活入口生成执行任务（所有者走 app_staff.send_task，成员走
  app_members.member_send_task，后者按他的级别收窄并要所有者批准读以外的每一步）。卡片只记一条动态，
  不另起执行器，也不因为卡片在看板上就多给 agent 任何权限。
- 卡片的标题和说明是人写的内容，交给 agent 时照原文附上；agent 的回复照旧进它的私聊和任务台账。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from src.agents.principal import Principal
from src.web import app_views as views
from src.workflow.board.channel_tasks import dispatch_view, message_channel
from src.workflow.board.store import Board, BoardError, NotFound
from src.utils.ids import workspace_owner_id
from src.workflow.members import inbox_events
from src.workflow.members.registry import MemberRegistry
from src.workflow.tasks.tasks import TASK_STATE_LOCK

MAX_HANDOFF = 4000


def _actor_of(who: Principal) -> Dict[str, str]:
    return {"type": "person", "id": who.id}


def _keys(root: str, who: Principal) -> set:
    from src.web.app_members import permission_keys
    return set(permission_keys(root, who))


def can_edit(root: str, who: Principal) -> bool:
    """「编辑资料」（界面键 edit_wiki，内核 material.edit，成员默认有）。"""
    return who.is_owner or "edit_wiki" in _keys(root, who)


def can_see(issue: Dict[str, Any], who: Principal, *, readable_channel: str | None = None) -> bool:
    channel_id = message_channel(issue)
    if channel_id is not None:
        if readable_channel is not None:
            return readable_channel == channel_id
        from src.web import app_channels

        return bool(who.home and app_channels.channels(who.home).can_read(who, channel_id))
    if who.is_owner:
        return True
    audience = issue.get("audience") or {}
    people = [(issue.get("createdBy") or {}).get("id"), (issue.get("assignee") or {}).get("id")]
    return audience.get("mode") == "everyone" or who.id in (audience.get("userIds") or []) or who.id in people


def _known_people(root: str) -> set:
    from src.web.app_members import members
    return {row["userId"] for row in members(root)}


def _known_agents(root: str) -> set:
    return {agent["id"] for agent in views.agents(root)}


def _check_actor(root: str, actor: Any) -> None:
    if not actor:
        return
    if not isinstance(actor, dict) or actor.get("type") not in ("person", "agent"):
        raise BoardError("负责人要写成 {type: person|agent, id}")
    pool = _known_people(root) if actor["type"] == "person" else _known_agents(root)
    if actor.get("id") not in pool:
        raise NotFound("没有这个负责人")


def audience_of(choice: Any, who: Principal, root: str) -> Dict[str, Any]:
    if choice is None:
        return {"mode": "everyone", "userIds": [], "channelId": None}
    if not isinstance(choice, dict) or choice.get("mode") not in ("everyone", "people"):
        raise BoardError("可见范围只能是所有人或指定的人")
    if choice["mode"] == "everyone":
        return {"mode": "everyone", "userIds": [], "channelId": None}
    ids = choice.get("userIds")
    if not isinstance(ids, list) or not ids or any(not isinstance(item, str) for item in ids) or len(ids) > 100:
        raise BoardError("要列出能看到的人")
    unknown = set(ids) - _known_people(root)
    if unknown:
        raise NotFound("名单里有不认识的人")
    return {"mode": "people", "userIds": list(dict.fromkeys(ids + [who.id])), "channelId": None}


def review_options(board: Board, issue, who: Principal, job, dispatch, *, reviewer_only=False):
    """Apply the same review gates to issue details and the reviewer's channel hint."""
    from src.workflow.board.channel_tasks import require_review_basis, review_actor, review_verification_blocker
    from src.workflow.board.store import WorkChanged
    from src.workflow.tasks.tasks import TaskLedger

    if not job["follow_dispatch"] or dispatch["state"] != "in_review":
        return {}
    from src.web import app_members

    owner = who.is_owner
    approves = app_members.may_approve(board.root, who)    # 验收：所有者，或持有「批准」的成员（ADR-039 决定 6）
    reviewer = who.id == review_actor(job)
    if (reviewer_only and not (owner and (reviewer or dispatch.get("textDelivery")))) or not can_edit(board.root, who):
        return {}
    issue_id = issue["id"]
    channel_delivery = bool(dispatch.get("channelDeliveryId"))
    if dispatch.get("pendingAdditions"):
        return {"pendingAdditions": True}
    text_review = dispatch.get("textDelivery") and (owner or (reviewer and who.id == job["actor_id"]))
    if text_review and job["revision"] != dispatch.get("revision"):
        return {}
    if reviewer_only or text_review or (channel_delivery and owner and reviewer):
        from src.workflow.board.channel_tasks import channel_delivery_id, submitted_task

        try:
            task = submitted_task(board.root, issue_id, message_channel(issue), job,
                                  dispatch["taskId"], dispatch["revision"])
        except WorkChanged:
            return {}
        if channel_delivery_id(task) != dispatch.get("channelDeliveryId") or task.collaboration.get("review") != "pending":
            return {}
    else:
        task = TaskLedger(board.root).load(dispatch["taskId"], strict_io=True)
    options = {}
    try:
        basis = require_review_basis(board.root, who, task)
    except WorkChanged:
        if (channel_delivery or dispatch.get("textDelivery")) and board.additions_pending(issue_id):
            options["pendingAdditions"] = True
        else:
            options["basisChanged"] = True
        if dispatch.get("managedCodex"):
            options["canRequestChanges"] = owner and reviewer
    else:
        if basis:
            options["approvedSpec"] = {key: basis[key] for key in ("id", "title", "version", "source") if key in basis}
        # 本机 Codex 的话题交付仍只由原所有者验收
        options["canAccept"] = (owner and reviewer) if channel_delivery else approves
        options["canRequestChanges"] = not channel_delivery and reviewer
        if dispatch.get("textDelivery"):
            from src.workflow.tasks.collaboration import MAX_ROUNDS
            options["canRequestChanges"] = reviewer and dispatch.get("revision", MAX_ROUNDS) < MAX_ROUNDS
        if text_review:
            from src.web import app_channels
            from src.workflow.board.channel_reports import report_review

            review = report_review(board, app_channels.channels(board.root), task)
            if not reviewer_only and (board.read_message_task(issue_id) != job or board.additions_pending(issue_id)):
                return {}
            if review:
                options["reportReview"] = review
        if channel_delivery and options["canAccept"]:
            from src.web import app_channels
            from src.workflow.board.channel_deliveries import can_continue_delivery
            from src.workflow.board.requirement_review import review_items

            channels = app_channels.channels(board.root)
            review = review_items(channels.history, task)
            if review:
                if not reviewer_only and board.read_message_task(issue_id) != job:
                    return {}
                options["requirementReview"] = review
            if not reviewer_only and not basis:
                # Keep the unquoted capability conservative for older clients.
                options["canContinue"] = can_continue_delivery(board.root, who, issue, task, channels)
                message_id = (review or {}).get("deliveryMessageId")
                if message_id and (options["canContinue"] or can_continue_delivery(
                        board.root, who, issue, task, channels, message_id=message_id)):
                    options["continuationMessageId"] = message_id
        if options["canAccept"] and (blocker := review_verification_blocker(board.root, task, basis, issue)):
            options.update(canAccept=False, verificationBlocker=blocker)
        if dispatch.get("managedCodex"):
            options["canPeerReview"] = owner and reviewer
            options["authorAgentId"] = views.member_agent_id(board.root, task.collaboration["dispatch"]["member"])
    return options


def _blocked(board: Board, issue: dict, job: dict) -> dict | None:
    """A paused receipt can also mean a manual stop. Only project a live, matching blocker."""
    from src.workflow.board.channel_tasks import review_actor, task_origin
    from src.workflow.tasks.tasks import MAX_SCAN_RECORD_BYTES, TaskLedger

    if issue["status"] != "in_progress" or not job["follow_dispatch"] or job["state"] != "paused":
        return None
    task = TaskLedger(board.root).load(job["task_id"], max_bytes=MAX_SCAN_RECORD_BYTES)
    if not task or task.status != "blocked":
        return None
    where = task_origin(task)
    if (where.get("issueId") != issue["id"] or where.get("id") != message_channel(issue)
            or where.get("message") != issue["source"].get("messageId")
            or where.get("actorId") != review_actor(job) or task.collaboration.get("round") != job["revision"]):
        return None
    member = task.collaboration["dispatch"].get("member")
    if (not isinstance(member, str)
            or issue["assignee"] != {"type": "agent", "id": views.member_agent_id(board.root, member)}):
        return None
    # Keep the private question, approval payload and budget details out of the issue.
    quota = task.collaboration.get("quota")
    approval = task.collaboration.get("approval")
    if isinstance(quota, dict) and quota.get("status") == "waiting":
        reason = "paused"
    elif isinstance(approval, dict) and approval.get("status") == "pending":
        reason = "waiting_approval"
    else:
        reason = "waiting_input"
    return {"reason": reason, "since": views._iso(task.updated if isinstance(task.updated, str) else None)}


def _may_review(issue, who, assigned_by, approves):
    me = _actor_of(who)
    # An assignee cannot approve work sent by someone else, even with a general approval role.
    if issue["assignee"] == me:
        return assigned_by == me and issue["createdBy"] == me
    return assigned_by == me or approves


def _actions(issue, who, meta, edit, approves):
    if not edit:
        return []
    assigned_by, protected = meta
    actions = ["comment"]
    if protected or (issue["assignee"] or {}).get("type") != "person":
        return actions
    stage = issue["status"]
    if stage in ("todo", "in_progress") and issue["assignee"] == _actor_of(who):
        actions += ["start" if stage == "todo" else "submit", "criterion"]
    if stage == "in_review" and _may_review(issue, who, assigned_by, approves):
        actions += ["accept", "return", "criterion"]
    return actions


def describe_workbench(board, who, rows, *, remote=False):
    from src.web import app_members
    if not rows:
        return
    edit = can_edit(board.root, who)
    approves = not remote and app_members.may_approve(board.root, who)
    meta = board.workbench_meta(rows)
    for row in rows:
        context = meta[row["id"]]
        row["assignedBy"] = context[0]
        row["workbenchActions"] = _actions(row, who, context, edit, approves)


def apply_workbench_action(board, who, issue_id, body, *, remote_scope=None):
    """The caller holds the current membership stable. A remote pairing never confers admin rights."""
    from src.web import app_members
    from src.workflow.board.store import WorkChanged
    from src.workflow.members.registry import Refused

    body = dict(body)
    action = body.get("action")
    base = {"action", "expectedUpdatedAt"}
    if action == "criterion":
        base |= {"text", "criterionId", "done"}
        if (type(body.get("done")) is not bool or not isinstance(body.get("criterionId"), str)
                or not isinstance(body.get("text"), str) or not body["text"]):
            raise BoardError("验收项有误")
    elif action in ("comment", "return") or (action == "submit" and "text" in body):
        base.add("text")
        text = body.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > 2000 or "\0" in text:
            raise BoardError("请填写 1 至 2000 字反馈")
        body["text"] = text.strip()
    elif action not in ("start", "submit", "accept"):
        raise BoardError("不支持的任务操作")
    if set(body) != base or not isinstance(body.get("expectedUpdatedAt"), str) or not body["expectedUpdatedAt"]:
        raise BoardError("请核对任务操作和版本")
    edit = can_edit(board.root, who)
    approves = remote_scope is None and app_members.may_approve(board.root, who)

    def authorize(issue, meta):
        _visible(board.root, who, issue)
        if remote_scope is not None:
            remote_scope(issue, body)
        if issue["updatedAt"] != body["expectedUpdatedAt"]:
            raise WorkChanged("任务已变化，请刷新后再操作")
        if action not in _actions(issue, who, meta, edit, approves):
            raise Refused("你不能对这项任务执行该操作")

    return board.workbench_action(issue_id, _actor_of(who), body, authorize)


def workbench_action(root, who, issue_id, body):
    board = Board(root)
    with TASK_STATE_LOCK, MemberRegistry(root).while_actor_current(who):
        updated = apply_workbench_action(board, who, issue_id, body)
    if message_channel(updated):
        inbox_events.notify_members(root, (workspace_owner_id(root), updated["createdBy"]["id"]))
    return _view(board, _visible(root, who, updated), who, detail=True)


def _view(board: Board, issue: Dict[str, Any], who: Principal, *, projects: Optional[Dict[str, Any]] = None,
          issues: Optional[Dict[str, Dict[str, Any]]] = None, detail: bool = False) -> Dict[str, Any]:
    projects = projects if projects is not None else {item["id"]: item for item in board.projects()}
    project = projects.get(issue.get("projectId") or "")
    row = {**issue, "project": project, "pullRequests": [], "artifacts": [], "work": None, "blocked": None,
           "backgroundWork": None, "conversation": None}
    row.pop("projectId", None)
    parent_id = row["parentIssueId"]
    if parent_id:
        try:
            parent = board.issue(parent_id) if issues is None else issues.get(parent_id)
        except NotFound:
            parent = None
        if parent is None or not can_see(parent, who):
            row["parentIssueId"] = None
    if detail:
        describe_workbench(board, who, [row])
        row["subIssues"] = [{"id": child["id"], "number": child["number"], "title": child["title"],
                             "status": child["status"], "assignee": child["assignee"]}
                            for child in board.children(issue["id"]) if can_see(child, who)]
        if channel_id := message_channel(issue):
            from src.web import app_channels

            source = issue["source"]
            message_id = source.get("messageId")
            source_message = app_channels.channels(board.root).history.work_sources(channel_id, [message_id]).get(message_id)
            if source_message is not None:
                row["source"] = {**source, "threadId": source_message["thread"]}
            job = board.message_task(issue["id"])
            dispatch = dispatch_view(board, issue, submission=job, include_result=True, include_history=True,
                                     report_details=who.is_owner or bool(job and who.id == job["actor_id"]))
            if dispatch is not None:
                row["blocked"] = _blocked(board, issue, job)
                if (dispatch.get("taskId") or "").startswith("task-channel-") and not dispatch.get("channelDeliveryId"):
                    from src.web.app_channel_tasks import project_progress
                    from src.workflow.tasks.tasks import TaskLedger

                    execution = TaskLedger(board.root).load(dispatch["taskId"], strict_io=True)
                    progress = project_progress(board.root, execution, channel_id)
                    if progress and progress["issueNumber"] == issue["number"]:
                        dispatch["projectWork"] = progress
                if who.is_owner and dispatch.get("channelDeliveryId") and dispatch["state"] == "in_review":
                    # Stale, unavailable or pending review options must also produce an explicit refusal.
                    dispatch["canContinue"] = False
                dispatch.update(review_options(board, issue, who, job, dispatch))
                row["channelDispatch"] = dispatch
    return row


def listing(root: str, who: Principal, *, q: str = "", project_id: str = "") -> List[Dict[str, Any]]:
    board = Board(root)
    projects = {item["id"]: item for item in board.projects()}
    issues = {issue["id"]: issue for issue in board.issues()}
    needle = q.strip().lower()
    rows = []
    for issue in issues.values():
        if not can_see(issue, who):
            continue
        if project_id and issue.get("projectId") != project_id:
            continue
        if needle and needle not in issue["title"].lower() and needle not in issue["description"].lower() \
                and needle != f"#{issue['number']}":
            continue
        rows.append(_view(board, issue, who, projects=projects, issues=issues))
    describe_workbench(board, who, rows)
    candidates = {row["id"]: row for row in rows if row["status"] == "in_progress" and message_channel(row)}
    for issue_id, job in board.paused_message_tasks(list(candidates)).items():
        row = candidates[issue_id]
        row["blocked"] = _blocked(board, row, job)
    return rows


def _visible(root: str, who: Principal, issue: Dict[str, Any]) -> Dict[str, Any]:
    if not can_see(issue, who):
        raise NotFound("没有这张卡片")
    return issue


def get(root: str, who: Principal, number: int) -> Dict[str, Any]:
    board = Board(root)
    return _view(board, _visible(root, who, board.by_number(number)), who, detail=True)


def create(root: str, who: Principal, body: Dict[str, Any]) -> Dict[str, Any]:
    if set(body) - {"title", "description", "criteria", "assignee", "priority", "dueDate", "labels", "projectId",
                    "githubUrl", "attachmentIds", "audience", "parentIssueId"}:
        raise BoardError("不认识的字段")
    if body.get("attachmentIds"):
        raise BoardError("建卡时附文件这里还不支持")
    _check_actor(root, body.get("assignee"))
    board = Board(root)
    if body.get("parentIssueId"):
        _visible(root, who, board.issue(body["parentIssueId"]))
    issue = board.create(_actor_of(who), body, audience=audience_of(body.get("audience"), who, root))
    return _view(board, issue, who, detail=True)


def update(root: str, who: Principal, issue_id: str, patch: Dict[str, Any]) -> Dict[str, Any]:
    from src.web import app_members
    from src.workflow.members.registry import Refused

    board = Board(root)
    _visible(root, who, board.issue(issue_id))
    if "assignee" in patch:
        _check_actor(root, patch["assignee"])

    def authorize(current, meta, stage, reassigning):
        _visible(root, who, current)
        assigned_by, protected = meta
        if protected or (current["assignee"] or {}).get("type") != "person":
            return  # Existing dispatch and delivery rules still apply.
        if _may_review(current, who, assigned_by, approves):
            return
        if reassigning or "criteria" in patch or "criterionChange" in patch:
            raise Refused("只有下发人或验收人能改派任务或修改验收标准")
        if stage and stage != current["status"]:
            next_stage = {"todo": "in_progress", "in_progress": "in_review"}.get(current["status"])
            if current["assignee"] != _actor_of(who) or stage != next_stage:
                raise Refused("你不能更改这项任务的状态")

    with TASK_STATE_LOCK, MemberRegistry(root).while_actor_current(who):
        if not can_edit(root, who):
            raise Refused("你没有编辑看板的权限")
        approves = app_members.may_approve(root, who)
        updated = board.update(issue_id, _actor_of(who), patch, authorize=authorize)
    if message_channel(updated):
        inbox_events.notify_members(root, (workspace_owner_id(root), updated["createdBy"]["id"]))
    return _view(board, updated, who, detail=True)


def delete(root: str, who: Principal, issue_id: str) -> bool:
    """删卡：建卡的人，或管理频道的人（所有者恒有，ADR-039 第 7 批）。返回删的是不是别人的卡（要记团队审计）。"""
    from src.web import app_members
    from src.workflow.members.registry import Refused
    board = Board(root)
    issue = _visible(root, who, board.issue(issue_id))
    others = (issue.get("createdBy") or {}).get("id") != who.id
    if others and not app_members.may_manage(root, who, "chat.manage_channels"):
        raise Refused("只有建卡的人和管理频道的人能删这张卡")
    board.delete(issue_id)
    if message_channel(issue):
        inbox_events.notify_members(root, (workspace_owner_id(root), issue["createdBy"]["id"]))
    return others


def set_audience(root: str, who: Principal, issue_id: str, choice: Any) -> Dict[str, Any]:
    from src.workflow.members.registry import Refused

    board = Board(root)
    issue = _visible(root, who, board.issue(issue_id))
    if message_channel(issue):
        raise Refused("从频道消息创建的任务始终跟随来源频道的可见范围")
    return _view(board, board.set_audience(issue_id, audience_of(choice, who, root)), who, detail=True)


def set_criterion(root: str, who: Principal, issue_id: str, criterion_id: str, done: Any, *,
                  expected_text: Any = None) -> Dict[str, Any]:
    from src.web import app_members
    from src.workflow.members.registry import Refused

    board = Board(root)
    _visible(root, who, board.issue(issue_id))

    def authorize(current, meta):
        _visible(root, who, current)
        assigned_by, protected = meta
        if (not protected and (current["assignee"] or {}).get("type") == "person"
                and not _may_review(current, who, assigned_by, approves)
                and "criterion" not in _actions(current, who, meta, True, approves)):
            raise Refused("你不能勾选这项任务的验收标准")

    with TASK_STATE_LOCK, MemberRegistry(root).while_actor_current(who):
        if not can_edit(root, who):
            raise Refused("你没有编辑看板的权限")
        approves = app_members.may_approve(root, who)
        issue = board.set_criterion(issue_id, criterion_id, done, _actor_of(who),
                                    expected_text=expected_text, authorize=authorize)
    if message_channel(issue):
        inbox_events.notify_members(root, (workspace_owner_id(root), issue["createdBy"]["id"]))
    return _view(board, issue, who, detail=True)


def activity(root: str, who: Principal, issue_id: str) -> List[Dict[str, Any]]:
    board = Board(root)
    _visible(root, who, board.issue(issue_id))
    return board.activity(issue_id)


def comment(root: str, who: Principal, issue_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    if set(body) - {"text", "attachmentIds"} or body.get("attachmentIds"):
        raise BoardError("评论里附文件这里还不支持")
    board = Board(root)
    _visible(root, who, board.issue(issue_id))
    return board.comment(issue_id, _actor_of(who), body.get("text"))


def handoff_text(issue: Dict[str, Any]) -> str:
    lines = [f"看板任务 #{issue['number']}：{issue['title']}"]
    if issue["description"]:
        lines += ["", issue["description"]]
    if issue["criteria"]:
        lines += ["", "验收项："] + [f"- {item['text']}" for item in issue["criteria"]]
    if issue["dueDate"]:
        lines += ["", f"截止：{issue['dueDate']}"]
    return "\n".join(lines)[:MAX_HANDOFF]


def ask_agent(root: str, who: Principal, issue_id: str, agent_id: Any, *, owner_proof: bool,
              staff_of) -> Dict[str, Any]:
    """把卡片交给一位专员：经现有派活入口生成一件事；卡片记一条动态、负责人设成那位 agent。"""
    from src.web import app_members, app_staff
    from src.workflow.members.registry import Refused
    board = Board(root)
    issue = _visible(root, who, board.issue(issue_id))
    if message_channel(issue):
        raise Refused("频道消息任务只使用频道内确认的分派入口")
    # The legacy handoff changes the assignee, too. Check before starting any agent.
    if (issue["assignee"] or {}).get("type") == "person":
        assigned_by, protected = board.workbench_meta([issue])[issue_id]
        if protected or not _may_review(issue, who, assigned_by, app_members.may_approve(root, who)):
            raise Refused("只有下发人或验收人能改派任务")
    if not isinstance(agent_id, str):
        raise BoardError("要选一位 agent")
    staff_id = staff_of(root, agent_id)
    if staff_id is None:
        if agent_id == views.main_agent_id(root):
            raise BoardError("看板任务目前交给专员执行；主助理可以在对话里替你派")
        raise NotFound("没有这个 agent")
    text = handoff_text(issue)
    if who.is_owner:
        if not owner_proof:
            raise Refused("交给专员需要已认证的所有者")
        task = app_staff.send_task(root, staff_id, text)
    else:
        if "assign_work" not in _keys(root, who):
            raise Refused("你没有派活的权限")
        task = app_members.member_send_task(root, who, staff_id, text)   # 再按他对这个 agent 的级别收窄
    author = _actor_of(who)
    patch: Dict[str, Any] = {"assignee": {"type": "agent", "id": agent_id}}
    if issue["status"] == "todo":
        patch["status"] = "in_progress"

    def unchanged(current, meta, _stage, _reassigning):
        from src.workflow.board.store import WorkChanged
        if current["assignee"] != issue["assignee"] or meta[1]:
            raise WorkChanged("负责人已变化，请刷新任务")

    board.update(issue_id, author, patch, authorize=unchanged)
    board.record(issue_id, author, "agent_asked", "asked an agent to work on it",
                 {"agentId": agent_id, "taskId": str(task.get("id") or "")})
    return _view(board, board.issue(issue_id), who, detail=True)
