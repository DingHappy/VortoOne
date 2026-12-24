"""Text-only work cards for verified guest members. No host identity, dispatch or agent RPC."""
from __future__ import annotations

import re
import unicodedata
from contextlib import nullcontext

from src.workflow.members.registry import Missing, Refused

TASK_OPS = frozenset({"tasks", "task_detail", "task_action"})
_PAGE = 50
_HIDDEN = "[此内容未同步]"


def validate_request(request):
    """The same allowlist applies on the local desktop and again on the receiving host."""
    from src.gateway.relay_channels import _plain

    op = request["op"]
    if op == "tasks":
        if (set(request) - {"op", "scope", "before"} or request.get("scope", "team") not in ("mine", "team")
                or ("before" in request and not re.fullmatch(r"[1-9][0-9]{0,17}", request["before"]))):
            raise ValueError("invalid")
        return
    if not re.fullmatch(r"[a-f0-9]{32}", request.get("taskId", "")):
        raise ValueError("invalid")
    fields = {"op", "taskId"}
    if op == "task_action":
        fields |= {"action", "expectedUpdatedAt"}
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", request.get("expectedUpdatedAt", "")):
            raise ValueError("invalid")
        action = request.get("action")
        text = request.get("text", "")
        if action == "criterion":
            fields |= {"text", "criterionId", "done"}
            if (not re.fullmatch(r"[a-f0-9]{12}", request.get("criterionId", ""))
                    or request.get("done") not in ("0", "1") or not 0 < len(text) <= 500 or not _plain(text)):
                raise ValueError("invalid")
        elif action in ("comment", "return") or (action == "submit" and "text" in request):
            fields.add("text")
            normalized = unicodedata.normalize("NFKC", text.strip())
            if (not normalized or len(text) > 2000 or not _plain(text)
                    or "@" in normalized or normalized.startswith("/")):
                raise ValueError("invalid")
        elif action not in ("start", "accept", "submit"):
            raise ValueError("invalid")
    if set(request) != fields:
        raise ValueError("invalid")


def _safe(text, limit):
    from src.gateway.relay_channels import _plain
    if not isinstance(text, str) or not _plain(text):
        return _HIDDEN
    return text if len(text) <= limit else text[:limit] + "…"


def _actor(author, names):
    if not author:
        return None
    if author.get("type") != "person":
        return {"type": "agent", "id": "", "name": "Agent"}
    key = author.get("id")
    # A work card is not a directory of people outside the device's shared roster.
    return {"type": "person", "id": key if key in names else "", "name": names.get(key, "成员")}


def _task(issue, names, detail, may_post):
    row = {key: issue[key] for key in ("id", "number", "status", "priority", "dueDate", "createdAt", "updatedAt")}
    row["title"] = _safe(issue["title"], 200)
    for key in ("createdBy", "assignedBy", "assignee"):
        row[key] = _actor(issue[key], names)
    row["actions"] = [action for action in issue["workbenchActions"]
                      if may_post or action not in ("comment", "return")]
    if detail:
        row["description"] = _safe(issue["description"], 8000)
        row["criteria"] = []
        for item in issue["criteria"]:
            text = _safe(item["text"], 500)
            row["criteria"].append({"id": item["id"], "text": text, "done": item["done"],
                                    **({"hidden": True} if text != item["text"] else {})})
    return row


def as_member(channels, actor, allowed, request):
    """Check the live device grant, original member and board audience on every read and write."""
    from src.gateway.relay_channels import _display, _peer
    from src.web import app_board
    from src.workflow.board.channel_tasks import message_channel
    from src.workflow.board.store import Board, NotFound
    from src.workflow.members.channels import is_team_channel
    from src.workflow.tasks.tasks import TASK_STATE_LOCK

    if not actor.is_member:
        raise Refused()
    board = Board(channels.registry.root)
    op = request["op"]
    with (TASK_STATE_LOCK if op == "task_action" else nullcontext()), channels.registry.while_actor_current(actor) as state:
        grants, names = {}, {}
        for key in allowed:
            if not is_team_channel(key):
                continue
            try:
                channel, access = channels._find(state, actor, key, archived=False, joined=True)
            except (Missing, Refused):
                continue
            grants[key] = "post" in access.permissions and not channel.get("local_only")
            for person in channels._people(state, channel):
                if channels._access(state, _peer(channels, person["id"]), channel).joined:
                    names[person["id"]] = _display(person["name"])[:64]
        if not grants:
            raise Refused()

        def visible(issue):
            key = message_channel(issue)
            if key:
                return key in grants and app_board.can_see(issue, actor, readable_channel=key)
            return issue["source"].get("type") == "manual" and app_board.can_see(issue, actor)

        def may_post(issue):
            key = message_channel(issue)
            return grants[key] if key else any(grants.values())

        def scope(issue, body):
            if not visible(issue) or ("text" in body and body["action"] != "criterion" and not may_post(issue)):
                raise Refused()

        if op == "tasks":
            before = int(request.get("before", "0"))
            mine = request.get("scope") == "mine"
            rows = [issue for issue in board.issues()
                    if (not before or issue["number"] < before)
                    and (not mine or issue["assignee"] == {"type": "person", "id": actor.id}) and visible(issue)]
            rows.sort(key=lambda issue: issue["number"], reverse=True)
            page = rows[:_PAGE]
            app_board.describe_workbench(board, actor, page, remote=True)
            return {"viewerId": actor.id, "tasks": [_task(row, names, False, may_post(row)) for row in page],
                    **({"before": str(page[-1]["number"])} if len(rows) > _PAGE else {})}

        issue_id = request["taskId"]
        try:
            if op == "task_action":
                body = {k: v for k, v in request.items() if k not in ("op", "taskId")}
                if "done" in body:
                    body["done"] = body["done"] == "1"
                app_board.apply_workbench_action(board, actor, issue_id, body, remote_scope=scope)
            issue = board.issue(issue_id)
            if not visible(issue):
                raise Refused()
            initial = dict(issue)
            comments = board.recent_comments(issue_id)
            app_board.describe_workbench(board, actor, [issue], remote=True)
            if board.issue(issue_id) != initial:
                raise Refused()
        except NotFound:
            raise Refused() from None
        return {"viewerId": actor.id, "task": _task(issue, names, True, may_post(issue)),
                "comments": [{"id": row["id"], "createdAt": row["createdAt"], "author": _actor(row["author"], names),
                              "text": _safe(row["text"], 2000)} for row in comments]}
