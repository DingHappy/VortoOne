"""Owner-approved links and scoped summaries for external Codex Work."""
from __future__ import annotations

import json
import os
import sqlite3
import stat
from contextlib import contextmanager
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5

from src.utils.state_dir import state_dir

from .codex_managed import bind_work, project_enabled, role_for, validate_work_source
from .codex_session_state import ControlError, _stamp, initialize


def _scope(root, actor, record):
    return sha256("\0".join((str(state_dir(root)), actor.id, record.account_scope, record.native_id)).encode()).hexdigest()


@contextmanager
def _database(root):
    directory = state_dir(root) / "codex-external-associations"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    path = directory / "links.sqlite3"
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or path.is_symlink()):
        raise ControlError("local_state_unavailable", "无法验证私人关联目录")
    db = sqlite3.connect(path, timeout=2)
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS link (scope TEXT PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS operation (scope TEXT, id TEXT, signature TEXT, result TEXT, "
                       "PRIMARY KEY(scope,id))")
            yield db
    finally:
        db.close()


def read_association(root, actor, record):
    with _database(root) as db:
        row = db.execute("SELECT data FROM link WHERE scope=?", (_scope(root, actor, record),)).fetchone()
    if not row:
        return {"association": None}
    link = json.loads(row[0])
    revision = link.pop("workRevision", None)
    if link.get("work"):
        try:
            current = validate_work_source(root, actor, link["work"])
        except (ValueError, PermissionError):
            return {"association": {"stale": True, "linkedAt": link["linkedAt"]}}
        link["stale"] = current["revision"] != revision
    return {"association": link}


def set_association(root, actor, record, command_id, expected_version, *, agent_id, work, summary, sessions, authorize):
    scope = _scope(root, actor, record)
    summary = (summary or "").strip()
    if not agent_id and not work or agent_id and not summary or summary and not agent_id:
        raise ControlError("invalid", "请选择 Work，或选择 Alex 并确认交接摘要", 422)
    signature = sha256(json.dumps([expected_version, agent_id, work, summary], sort_keys=True).encode()).hexdigest()
    with _database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        authorize()
        row = db.execute("SELECT signature, result FROM operation WHERE scope=? AND id=?", (scope, command_id)).fetchone()
        link_row = db.execute("SELECT data FROM link WHERE scope=?", (scope,)).fetchone()
        if row and row[0] != signature:
            raise ControlError("command_conflict", "交接确认的内容已变化")
        if row and row[1] is not None:
            return read_association(root, actor, record)
        if expected_version != record.source_version:
            raise ControlError("source_changed", "原生会话已变化，请重新查看并确认摘要")
        if link_row:
            raise ControlError("already_linked", "请先解除这条会话的现有关联")
        operation_id = str(uuid5(NAMESPACE_URL, f"vortoone.external:{scope}:{command_id}")) if agent_id else None
        source = validate_work_source(root, actor, work) if work else None
        if agent_id:
            member, owner_sessions = sessions(agent_id)
            if role_for(root, member).get("project_binding") and not project_enabled():
                raise ControlError("project_disabled", "本机尚未启用受管项目副本")
            session = owner_sessions._session(operation_id)
            # A fixed ID makes a retry recover an interrupted local handoff.
            if not session.directory.is_dir():
                owner_sessions.create("Codex 交接", session_id=operation_id)
            elif not session.managed() and not (session.directory / "session.json").is_file():
                session.directory.rmdir()
                owner_sessions.create("Codex 交接", session_id=operation_id)
            if not session.managed():
                initialize(session, controller="human", allow_agent=False)
            if source:
                bind_work(session, source)
        link = {"linkedAt": _stamp()}
        if source:
            where = source["where"]
            link.update(work={"channelId": where["id"], "issueId": where["issueId"],
                              "messageId": where["message"], "threadId": where["thread"]},
                        workRevision=source["revision"])
        if agent_id:
            link.update(agentId=agent_id, sessionId=operation_id, summary=summary)
        authorize()
        db.execute("INSERT INTO link VALUES (?, ?)", (scope, json.dumps(link, ensure_ascii=False)))
        db.execute("INSERT INTO operation VALUES (?, ?, ?, ?)", (scope, command_id, signature, "linked"))
    return read_association(root, actor, record)


def unlink_association(root, actor, record, command_id, *, authorize):
    scope = _scope(root, actor, record)
    with _database(root) as db:
        db.execute("BEGIN IMMEDIATE")
        authorize()
        row = db.execute("SELECT signature, result FROM operation WHERE scope=? AND id=?", (scope, command_id)).fetchone()
        if row and row[0] != "unlink":
            raise ControlError("command_conflict", "交接确认的内容已变化")
        if row is None:
            db.execute("DELETE FROM link WHERE scope=?", (scope,))
            db.execute("INSERT INTO operation VALUES (?, ?, ?, ?)", (scope, command_id, "unlink", "unlinked"))
    return read_association(root, actor, record)
