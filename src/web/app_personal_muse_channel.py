"""A narrowly scoped connector for one private channel and its explicit Muse tasks."""

from __future__ import annotations

import json
import re
import secrets
import time
import uuid
from datetime import datetime, timezone
from hashlib import sha256

from src.agents import identity_groups as rules
from src.agents.principal import OWNER, Principal
from src.web import app_channels
from src.workflow.board.store import Board, NotFound, _now
from src.workflow.home_identity import ensure_home_identity
from src.workflow.members import channel_threads
from src.workflow.members.channel_history import AGENT_AUTHOR
from src.workflow.members.registry import Missing, Refused

EXTERNAL_MUSE_ID = "external:personal-muse"
_REPLY_AUTHOR = AGENT_AUTHOR + EXTERNAL_MUSE_ID
MAX_TEXT = 4000
_MAX_TASKS = 20
_TTL_SECONDS = 24 * 60 * 60
_TOKEN = re.compile(r"vmu_[a-zA-Z0-9_-]{43}")
_OPEN_STAGES = {"todo", "in_progress", "in_review"}
_AUTHOR = {"type": "agent", "id": EXTERNAL_MUSE_ID}


class MuseChannelError(ValueError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _digest(text):
    return sha256(text.encode()).hexdigest()


def _home(root):
    return _digest(json.dumps(ensure_home_identity(root), sort_keys=True))


def _expiry(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat().replace("+00:00", "Z")


def _text(value):
    if not isinstance(value, str) or len(value) > MAX_TEXT or "\0" in value or not value.strip():
        raise MuseChannelError(422, "invalid_text", f"请填写 1 到 {MAX_TEXT} 字的纯文字。")
    try:
        value.encode("utf-8")
    except UnicodeError as error:
        raise MuseChannelError(422, "invalid_text", "消息包含无效字符。") from error
    return value.strip()


def _owner(service, actor):
    if not actor.is_owner or actor.id != service.owner_id:
        raise MuseChannelError(403, "owner_required", "只有当前工作区所有者能管理个人 Muse。")


def _room(service, state, actor, channel_id):
    try:
        channel, _ = service._find(state, actor, channel_id, archived=False, joined=True, permission="post")
    except (Missing, Refused) as error:
        raise MuseChannelError(404, "channel_unavailable", "没有可用的私有频道。") from error
    if channel["kind"] != "private":
        raise MuseChannelError(403, "private_channel_required", "个人 Muse 试用仅支持私有频道。")
    return channel


def _active_grant(conn, home, *, channel_id=None, token_hash=None):
    if token_hash is not None:
        row = conn.execute("SELECT * FROM personal_muse_channel_grants WHERE token_hash = ?", (token_hash,)).fetchone()
    else:
        row = conn.execute("SELECT * FROM personal_muse_channel_grants WHERE channel_id = ?", (channel_id,)).fetchone()
    if row is None or row["home_identity"] != home or row["expires_at"] <= time.time():
        return None
    return row


def _external_grant(conn, home, token):
    grant = _active_grant(conn, home, token_hash=_digest(token))
    if grant is None:
        raise MuseChannelError(401, "invalid_connector_token", "Muse 接入凭据无效、过期或已撤销。")
    return grant


def status(root, actor, channel_id):
    service, board = app_channels.channels(root), Board(root)
    _owner(service, actor)
    home = _home(root) if board.path.exists() else None
    with service.registry._locked_state() as state:
        _room(service, state, actor, channel_id)
        if home is None:
            return {"connected": False}
        with board._db() as conn:
            grant = _active_grant(conn, home, channel_id=channel_id)
        if grant is None:
            return {"connected": False}
        return {"connected": True, "grantId": grant["grant_id"], "expiresAt": _expiry(grant["expires_at"])}


def connect(root, actor, channel_id):
    service, board = app_channels.channels(root), Board(root)
    _owner(service, actor)
    home = _home(root)
    token = "vmu_" + secrets.token_urlsafe(32)
    grant_id = uuid.uuid4().hex
    expires_at = int(time.time()) + _TTL_SECONDS
    with service.registry._locked_state() as state:
        _room(service, state, actor, channel_id)
        with board._db(write=True) as conn:
            if _active_grant(conn, home, channel_id=channel_id) is not None:
                raise MuseChannelError(409, "connector_exists", "频道已有有效授权。撤销后可以生成新令牌。")
            conn.execute("INSERT OR REPLACE INTO personal_muse_channel_grants VALUES (?, ?, ?, ?, ?)",
                         (channel_id, grant_id, _digest(token), home, expires_at))
    return {"token": token, "grantId": grant_id, "expiresAt": _expiry(expires_at)}


def revoke(root, actor, channel_id):
    service, board = app_channels.channels(root), Board(root)
    _owner(service, actor)
    # Also revoke credentials after the owner archives or changes the visibility of the channel.
    with service.registry._locked_state():
        if board.path.exists():
            with board._db(write=True) as conn:
                conn.execute("DELETE FROM personal_muse_channel_grants WHERE channel_id = ?", (channel_id,))


def _issue(board, conn, channel_id, issue_id):
    try:
        issue = board._issue(conn, issue_id)
    except NotFound as error:
        raise MuseChannelError(404, "task_not_found", "没有这项频道任务。") from error
    source = issue["source"]
    if (issue["channelId"] != channel_id or issue["audience"].get("channelId") != channel_id
            or source.get("type") != "message" or source.get("channelId") != channel_id
            or not source.get("messageId")):
        raise MuseChannelError(404, "task_not_found", "没有这项频道任务。")
    return issue


def _source(service, state, history, channel, issue, *, task=None, allow_reassignment=False):
    reviewer = issue["assignee"] or {}
    if (issue["status"] not in _OPEN_STAGES or reviewer.get("type") != "person"
            or service._person_key(reviewer["id"]) not in channel["joined"]
            or (task is not None and not allow_reassignment and task["reviewer_id"] != reviewer["id"])):
        raise MuseChannelError(409, "task_not_open", "任务需处于待处理状态，并分给仍在频道里的真人验收。")
    if reviewer["id"] != service.owner_id:
        member = state["members"].get(reviewer["id"])
        # Board editing uses the workspace's material.edit permission (edit_wiki in the UI).
        if member is None or not rules.has("material.edit", member.get("groups") or (), service.registry._posts(state)):
            raise MuseChannelError(409, "reviewer_cannot_edit", "请指定有编辑看板权限的验收人，或恢复当前验收人的权限。")
    source = issue["source"]
    message_id = source["messageId"]
    try:
        message = service.history.find(history, channel["id"], message_id)
        thread_id = message["thread"] or message_id
        if thread_id != (source.get("threadId") or message_id):
            raise Missing("任务来源已移动")
        thread = service.history.find(history, channel["id"], thread_id)
        if thread["thread"] is not None:
            raise Missing("任务话题已移动")
        if channel_threads.read(history, thread_id).state != "open":
            raise Missing("任务话题已关闭或归档")
    except Missing as error:
        raise MuseChannelError(409, "source_unavailable", "原消息或话题已移动、删除、关闭或归档。") from error
    if task is not None and (task["source_message"], task["thread_id"]) != (message_id, thread_id):
        raise MuseChannelError(409, "source_unavailable", "任务的话题来源已变化。")
    return message_id, thread_id, reviewer["id"]


def _view(row, grant=None):
    result = {"taskId": row["id"], "issueId": row["issue_id"]}
    if row["reply_id"]:
        return {**result, "status": "replied", "replyId": row["reply_id"]}
    if grant is None or grant["grant_id"] != row["grant_id"]:
        return {**result, "status": "disconnected", "wasRead": bool(row["read_at"] or row["reply_hash"])}
    return {**result, "status": "read" if row["read_at"] else "pending"}


def _owner_delivery(board, conn, service, state, history, channel, issue, task, grant):
    if not task["reply_id"] and (saved := _saved_reply(history, task)) is not None:
        return _settle_saved_reply(board, conn, service, state, history, channel, issue, task, saved)
    result = _view(task, grant)
    if result["status"] in {"pending", "read"}:
        try:
            _source(service, state, history, channel, issue, task=task)
        except MuseChannelError as error:
            return {**result, "status": "blocked", "reason": error.code}
    return result


def _dispatch_in(conn, service, state, history, channel, issue, grant, prompt, task):
    if grant is None:
        raise MuseChannelError(409, "connector_required", "请先授权该频道的个人 Muse。")
    total = conn.execute("SELECT count(*) FROM personal_muse_channel_tasks WHERE grant_id = ?",
                         (grant["grant_id"],)).fetchone()[0]
    if total >= _MAX_TASKS:
        raise MuseChannelError(409, "task_limit", "这次试用的任务已达上限。")
    message_id, thread_id, reviewer_id = _source(service, state, history, channel, issue, task=task,
                                                  allow_reassignment=True)
    task_id = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO personal_muse_channel_tasks(id, issue_id, channel_id, grant_id, reviewer_id, "
        "issue_updated_at, source_message, thread_id, prompt, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(issue_id) DO UPDATE SET id = excluded.id, grant_id = excluded.grant_id, "
        "reviewer_id = excluded.reviewer_id, issue_updated_at = excluded.issue_updated_at, "
        "prompt = excluded.prompt, created_at = excluded.created_at, "
        "read_at = NULL, reply_hash = NULL, reply_id = NULL",
        (task_id, issue["id"], channel["id"], grant["grant_id"], reviewer_id, issue["updatedAt"],
         message_id, thread_id, prompt, _now()),
    )
    return {"taskId": task_id, "issueId": issue["id"], "status": "pending"}


def dispatch(root, actor, channel_id, issue_id, prompt, retry=False, grant_id=None):
    prompt = _text(prompt)
    service, board = app_channels.channels(root), Board(root)
    _owner(service, actor)
    home = _home(root)
    with service.registry._locked_state() as state:
        channel = _room(service, state, actor, channel_id)
        with board._db(write=True) as conn, service.history.database() as history:
            issue = _issue(board, conn, channel_id, issue_id)
            grant = _active_grant(conn, home, channel_id=channel_id)
            existing = conn.execute("SELECT * FROM personal_muse_channel_tasks WHERE issue_id = ?", (issue_id,)).fetchone()
            if existing is None:
                if retry:
                    raise MuseChannelError(409, "retry_unavailable", "这张任务没有可重发的交接。请刷新任务。")
                return _dispatch_in(conn, service, state, history, channel, issue, grant, prompt, task=None)

            previous = _owner_delivery(board, conn, service, state, history, channel, issue, existing, grant)
            if retry and previous["status"] != "replied":
                if grant is None or grant["grant_id"] != grant_id:
                    raise MuseChannelError(409, "connector_changed", "频道授权已变更。请刷新授权状态，再确认重发。")
                if previous["status"] == "disconnected":
                    return _dispatch_in(conn, service, state, history, channel, issue, grant, prompt, task=existing)

    # Commit a recovered receipt before rejecting a request to replace that delivery.
    if retry and previous["status"] == "replied":
        raise MuseChannelError(409, "already_replied", "Muse 已回复这张任务。请刷新任务并查看原话题。")
    if existing["prompt"] != prompt:
        raise MuseChannelError(409, "already_dispatched", "这张任务已交给 Muse，请核对原始交接。")
    return previous


def delivery(root, actor, channel_id, issue_id):
    service, board = app_channels.channels(root), Board(root)
    _owner(service, actor)
    home = _home(root)
    with service.registry._locked_state() as state:
        channel = _room(service, state, actor, channel_id)
        with board._db(write=True) as conn, service.history.database() as history:
            issue = _issue(board, conn, channel_id, issue_id)
            row = conn.execute("SELECT * FROM personal_muse_channel_tasks WHERE issue_id = ?", (issue_id,)).fetchone()
            if row is None:
                return None
            grant = _active_grant(conn, home, channel_id=channel_id)
            return _owner_delivery(board, conn, service, state, history, channel, issue, row, grant)


def _external_scope(root, token):
    service, board = app_channels.channels(root), Board(root)
    if not isinstance(token, str) or not _TOKEN.fullmatch(token) or not board.path.exists():
        raise MuseChannelError(401, "invalid_connector_token", "Muse 接入凭据无效、过期或已撤销。")
    return service, board, Principal(OWNER, service.owner_id, root), _home(root)


def pending(root, token):
    service, board, owner, home = _external_scope(root, token)
    with service.registry._locked_state() as state:
        with board._db(write=True) as conn, service.history.database() as history:
            grant = _external_grant(conn, home, token)
            channel = _room(service, state, owner, grant["channel_id"])
            rows = conn.execute("SELECT * FROM personal_muse_channel_tasks WHERE grant_id = ? "
                                "AND channel_id = ? AND reply_id IS NULL ORDER BY created_at, id LIMIT ?",
                                (grant["grant_id"], channel["id"], _MAX_TASKS)).fetchall()
            tasks = []
            for row in rows:
                try:
                    issue = _issue(board, conn, channel["id"], row["issue_id"])
                    if (saved := _saved_reply(history, row)) is not None:
                        _settle_saved_reply(board, conn, service, state, history, channel, issue, row, saved)
                        continue
                    _source(service, state, history, channel, issue, task=row)
                except MuseChannelError:
                    continue
                conn.execute("UPDATE personal_muse_channel_tasks SET read_at = coalesce(read_at, ?) WHERE id = ?",
                             (_now(), row["id"]))
                tasks.append({"taskId": row["id"], "title": "VortoOne 频道任务", "prompt": row["prompt"]})
            return tasks


def _target(board, conn, service, state, owner, home, token, task_id):
    grant = _external_grant(conn, home, token)
    channel = _room(service, state, owner, grant["channel_id"])
    row = conn.execute("SELECT * FROM personal_muse_channel_tasks WHERE id = ? AND grant_id = ? AND channel_id = ?",
                       (task_id, grant["grant_id"], channel["id"])).fetchone()
    if row is None:
        raise MuseChannelError(404, "task_not_found", "没有这项频道任务。")
    return grant, channel, row, _issue(board, conn, channel["id"], row["issue_id"])


def _reply_client(task_id):
    return "personal-muse:" + task_id


def _saved_reply(history, task):
    if history is None:
        return None
    return history.execute("SELECT id, body FROM messages WHERE channel = ? AND author = ? AND client = ?",
                           (task["channel_id"], _REPLY_AUTHOR, _reply_client(task["id"]))).fetchone()


def _record_reply(board, conn, issue, task, message, *, reviewable):
    reply_id = message["id"]
    conn.execute("UPDATE personal_muse_channel_tasks SET reply_id = ?, reply_hash = ? WHERE id = ?",
                 (reply_id, _digest(message["body"]), task["id"]))
    if reviewable and issue["updatedAt"] == task["issue_updated_at"] and issue["status"] in {"todo", "in_progress"}:
        column = board._column_for(conn, "in_review")
        conn.execute("UPDATE issues SET status = 'in_review', column_id = ?, updated = ? WHERE id = ?",
                     (column, _now(), issue["id"]))
        board._event(conn, issue["id"], _AUTHOR, "status_changed", "submitted a Muse reply for review",
                     {"from": issue["status"], "to": "in_review"})
    return {"taskId": task["id"], "issueId": task["issue_id"], "status": "replied", "replyId": reply_id}


def _settle_saved_reply(board, conn, service, state, history, channel, issue, task, saved):
    # The channel can commit before the Board transaction. Recover the receipt even when the
    # grant has expired or the reviewer/source is no longer eligible to advance the Board card.
    try:
        _source(service, state, history, channel, issue, task=task)
    except MuseChannelError:
        reviewable = False
    else:
        reviewable = True
    return _record_reply(board, conn, issue, task, saved, reviewable=reviewable)


def reply(root, token, task_id, text):
    service, board, owner, home = _external_scope(root, token)
    text = _text(text)
    fingerprint = _digest(text)
    with service.registry._locked_state() as state:
        # Commit the original post before acknowledging it. A later owner check, inbox read,
        # or retry can identify the committed post by its channel/author/client key.
        with board._db(write=True) as conn:
            grant, channel, row, issue = _target(board, conn, service, state, owner, home, token, task_id)
            if row["reply_id"]:
                if row["reply_hash"] not in {None, fingerprint}:
                    raise MuseChannelError(409, "reply_conflict", "同一任务的回复内容已记录，不能改成另一份回复。")
                return _view(row, grant)
            with service.history.database(write=True) as history:
                if (saved := _saved_reply(history, row)) is not None:
                    if _digest(saved["body"]) != fingerprint:
                        raise MuseChannelError(409, "reply_conflict", "同一任务的回复内容已记录，不能改成另一份回复。")
                    return _settle_saved_reply(board, conn, service, state, history, channel, issue, row, saved)
                message_id, thread_id, _ = _source(service, state, history, channel, issue, task=row)
                message, _ = service.history.append_in(history, channel["id"], _REPLY_AUTHOR, text, _reply_client(task_id),
                                                       thread_id, message_id, False)
                return _record_reply(board, conn, issue, row, message, reviewable=True)
