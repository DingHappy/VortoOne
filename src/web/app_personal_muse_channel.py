"""A narrowly scoped connector for one private channel and its explicit Muse tasks."""

from __future__ import annotations

import json
import re
import secrets
import time
import uuid
from datetime import datetime, timezone
from hashlib import sha256

from src.agents.principal import OWNER, Principal
from src.web import app_channels
from src.workflow.board.store import Board, NotFound, _now
from src.workflow.home_identity import ensure_home_identity
from src.workflow.members import channel_threads
from src.workflow.members.channel_history import AGENT_AUTHOR
from src.workflow.members.registry import Missing, Refused

EXTERNAL_MUSE_ID = "external:personal-muse"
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
        return {"connected": True, "expiresAt": _expiry(grant["expires_at"])} if grant else {"connected": False}


def connect(root, actor, channel_id):
    service, board = app_channels.channels(root), Board(root)
    _owner(service, actor)
    home = _home(root)
    token = "vmu_" + secrets.token_urlsafe(32)
    expires_at = int(time.time()) + _TTL_SECONDS
    with service.registry._locked_state() as state:
        _room(service, state, actor, channel_id)
        with board._db(write=True) as conn:
            if _active_grant(conn, home, channel_id=channel_id) is not None:
                raise MuseChannelError(409, "connector_exists", "频道已有有效授权。撤销后可以生成新令牌。")
            conn.execute("INSERT OR REPLACE INTO personal_muse_channel_grants VALUES (?, ?, ?, ?, ?)",
                         (channel_id, uuid.uuid4().hex, _digest(token), home, expires_at))
    return {"token": token, "expiresAt": _expiry(expires_at)}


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


def _source(service, history, channel, issue, *, task=None):
    reviewer = issue["assignee"] or {}
    if (issue["status"] not in _OPEN_STAGES or reviewer.get("type") != "person"
            or service._person_key(reviewer["id"]) not in channel["joined"]
            or (task is not None and task["reviewer_id"] != reviewer["id"])):
        raise MuseChannelError(409, "task_not_open", "任务需处于待处理状态，并分给仍在频道里的真人验收。")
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
    state = ("replied" if row["reply_id"] else "read" if row["read_at"] else "pending")
    if not row["reply_id"] and (grant is None or grant["grant_id"] != row["grant_id"]):
        state = "disconnected"
    return {"taskId": row["id"], "issueId": row["issue_id"], "status": state,
            **({"replyId": row["reply_id"]} if row["reply_id"] else {})}


def dispatch(root, actor, channel_id, issue_id, prompt):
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
            if existing is not None:
                if existing["prompt"] != prompt:
                    raise MuseChannelError(409, "already_dispatched", "这张任务已交给 Muse，请核对原始交接。")
                return _view(existing, grant)
            if grant is None:
                raise MuseChannelError(409, "connector_required", "请先授权该频道的个人 Muse。")
            total = conn.execute("SELECT count(*) FROM personal_muse_channel_tasks WHERE grant_id = ?",
                                 (grant["grant_id"],)).fetchone()[0]
            if total >= _MAX_TASKS:
                raise MuseChannelError(409, "task_limit", "这次试用的任务已达上限。")
            message_id, thread_id, reviewer_id = _source(service, history, channel, issue)
            task_id = uuid.uuid4().hex
            conn.execute("INSERT INTO personal_muse_channel_tasks(id, issue_id, channel_id, grant_id, reviewer_id, "
                         "issue_updated_at, source_message, thread_id, prompt, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (task_id, issue_id, channel_id, grant["grant_id"], reviewer_id, issue["updatedAt"],
                          message_id, thread_id, prompt, _now()))
            return {"taskId": task_id, "issueId": issue_id, "status": "pending"}


def delivery(root, actor, channel_id, issue_id):
    service, board = app_channels.channels(root), Board(root)
    _owner(service, actor)
    home = _home(root)
    with service.registry._locked_state() as state:
        _room(service, state, actor, channel_id)
        with board._db() as conn:
            _issue(board, conn, channel_id, issue_id)
            row = conn.execute("SELECT * FROM personal_muse_channel_tasks WHERE issue_id = ?", (issue_id,)).fetchone()
            return _view(row, _active_grant(conn, home, channel_id=channel_id)) if row else None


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
                    _source(service, history, channel, issue, task=row)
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


def reply(root, token, task_id, text):
    service, board, owner, home = _external_scope(root, token)
    text = _text(text)
    fingerprint = _digest(text)
    actor = AGENT_AUTHOR + EXTERNAL_MUSE_ID
    client_id = "personal-muse:" + task_id
    with service.registry._locked_state() as state:
        with board._db(write=True) as conn:
            grant, channel, row, issue = _target(board, conn, service, state, owner, home, token, task_id)
            if row["reply_hash"] not in {None, fingerprint}:
                raise MuseChannelError(409, "reply_conflict", "同一任务的回复内容已记录，不能改成另一份回复。")
            if row["reply_id"]:
                return _view(row, grant)
            if row["reply_hash"] is None:
                with service.history.database() as history:
                    _source(service, history, channel, issue, task=row)
                conn.execute("UPDATE personal_muse_channel_tasks SET reply_hash = ? WHERE id = ?", (fingerprint, task_id))

        # Reserve the answer durably before writing the channel. If the channel write commits and the board
        # transaction fails, the same request recovers the receipt using the existing channel dedupe key.
        with board._db(write=True) as conn, service.history.database(write=True) as history:
            grant, channel, row, issue = _target(board, conn, service, state, owner, home, token, task_id)
            saved = history.execute("SELECT id FROM messages WHERE channel = ? AND author = ? AND client = ?",
                                    (channel["id"], actor, client_id)).fetchone()
            if saved is None:
                message_id, thread_id, _ = _source(service, history, channel, issue, task=row)
                message, _ = service.history.append_in(history, channel["id"], actor, text, client_id,
                                                       thread_id, message_id, False)
                reply_id = message["id"]
            else:
                reply_id = saved["id"]
            conn.execute("UPDATE personal_muse_channel_tasks SET reply_id = ? WHERE id = ?", (reply_id, task_id))
            if issue["updatedAt"] == row["issue_updated_at"] and issue["status"] in {"todo", "in_progress"}:
                col = board._column_for(conn, "in_review")
                conn.execute("UPDATE issues SET status = 'in_review', column_id = ?, updated = ? WHERE id = ?",
                             (col, _now(), issue["id"]))
                board._event(conn, issue["id"], _AUTHOR, "status_changed", "submitted a Muse reply for review",
                             {"from": issue["status"], "to": "in_review"})
            return {"taskId": task_id, "issueId": row["issue_id"], "status": "replied", "replyId": reply_id}
