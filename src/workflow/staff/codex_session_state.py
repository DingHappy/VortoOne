"""Owner-private persistence and validation for managed Codex state."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.workflow.staff.personal_codex_attachments import attachment_ids
from src.workflow.staff.personal_codex_sessions import PersonalCodexSession

_FLAGS = "VORTOONE_CODEX_SESSION_CONTROL"
_STORE = "managed-control.sqlite3"
_INLINE_LIMIT = 20_000
_QUEUE_LIMIT = 32
_CONTROL_ID = re.compile(r"[A-Za-z0-9_.:-]{1,120}")


class ControlError(ValueError):
    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code = code
        self.status = status


def enabled() -> bool:
    return os.environ.get(_FLAGS) == "1"


def is_managed(session: PersonalCodexSession) -> bool:
    return session.managed()


def _process_may_be_alive(pid: object) -> bool:
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@contextmanager
def _database(session: PersonalCodexSession | None, *, location: Path | None = None) -> Iterator[sqlite3.Connection]:
    if location is not None:
        path = location
    elif session is not None:
        path = session.directory / _STORE
    else:
        raise ValueError("Codex database location is required")
    if not path.is_file() or path.is_symlink():
        raise ControlError("legacy_session", "此会话使用原版 Codex", 409)
    database = sqlite3.connect(path, timeout=2)
    database.row_factory = sqlite3.Row
    try:
        with database:
            yield database
    finally:
        database.close()


def initialize(session: PersonalCodexSession, *, controller: str = "agent", allow_agent: bool = True,
               external: bool = False) -> None:
    """Record an explicit opt-in for a new session; never alter an existing native binding."""
    if not enabled():
        raise ControlError("unavailable", "此工作区的 Codex 实时控制未启用", 503)
    if (controller not in {"agent", "human"} or (controller == "agent" and not allow_agent)
            or external and (controller != "human" or allow_agent)):
        raise ControlError("invalid", "会话控制者无效", 422)
    with session.reserve():
        if session.thread_id() or is_managed(session):
            raise ControlError("session_busy", "此会话已有执行记录，无法改用实时模式")
        state: dict[str, Any] = {
            "controller": controller, "hold": "manual" if controller == "human" else None,
            "allowAgent": allow_agent, "controlEpoch": 0, "status": "idle", "turnId": None,
            "instanceId": None, "pid": None, "queueVersion": 0, "queuePaused": False, "queue": [],
            "pendingRelease": None, "reason": None, "lastSyncAt": _stamp(), "lastSeq": 0,
            "activeCommandId": None, "terminalTurnId": None, "lastReconcileAt": 0, "hasStartedTurn": False
        }
        if external:
            state.update(external=True, externalAttached=False, status="offline")
        fd, initial = tempfile.mkstemp(prefix=f".{_STORE}.", dir=session.directory)
        os.close(fd)
        path = Path(initial)
        try:
            with _database(session, location=path) as db:
                db.executescript("""
                    CREATE TABLE runtime (id INTEGER PRIMARY KEY, data TEXT NOT NULL);
                    CREATE TABLE command (
                        id TEXT PRIMARY KEY, signature TEXT NOT NULL, data TEXT NOT NULL
                    );
                    CREATE TABLE event (
                        seq INTEGER PRIMARY KEY, visible_history INTEGER NOT NULL, data TEXT NOT NULL
                    );
                """)
                db.execute("INSERT INTO runtime VALUES (1, ?)", (_encode(state),))
            # An incomplete database must never be visible from managed mode.
            # The shared file lease protects both replacements from executors.
            path.replace(session.directory / _STORE)
            session.fence_legacy_executor()
        finally:
            path.unlink(missing_ok=True)


def _read(db: sqlite3.Connection) -> dict:
    row = db.execute("SELECT data FROM runtime WHERE id = 1").fetchone()
    if row is None:
        raise ControlError("unavailable", "无法读取 Codex 会话控制记录", 503)
    return json.loads(row["data"])


def check_archivable(session: PersonalCodexSession) -> None:
    """Verify managed state under the storage lease immediately before archiving."""
    if not is_managed(session):
        return
    with _database(session) as db:
        state = _read(db)
        if (state["queue"] or state["status"] not in {"idle", "offline"} or _process_may_be_alive(state["pid"])):
            raise ControlError("session_busy", "请先核对此会话的执行和队列")


def _put(db: sqlite3.Connection, state: dict, event: dict | None = None, *, history: bool = False) -> None:
    state["lastSyncAt"] = _stamp()
    state["lastSeq"] += 1
    public = {"seq": state["lastSeq"], "type": "runtime", "at": state["lastSyncAt"]}
    if event:
        public.update(event)
    db.execute("INSERT INTO event VALUES (?, ?, ?)", (state["lastSeq"], int(history), _encode(public)))
    db.execute("UPDATE runtime SET data=? WHERE id=1", (_encode(state),))


def _lookup(db: sqlite3.Connection, command_id: str) -> sqlite3.Row | None:
    return db.execute("SELECT signature, data FROM command WHERE id=?", (command_id,)).fetchone()


def _insert(db: sqlite3.Connection, command: dict, status: str, *, source: str = "human") -> dict:
    receipt = {
        **{key: val for key, val in command.items() if key != "answers"}, "status": status, "source": source,
        "registeredAt": _stamp(),
    }
    db.execute("INSERT INTO command VALUES (?, ?, ?)",
               (command["commandId"], _signature(command), _encode(receipt)))
    return receipt


def _update(db: sqlite3.Connection, command_id: str, **changes: Any) -> dict:
    original = _lookup(db, command_id)
    if original is None:
        raise ControlError("unknown_command", "没有这个 Codex 操作", 404)
    current = json.loads(original["data"])
    current.update(changes)
    db.execute("UPDATE command SET data=? WHERE id=?", (_encode(current), command_id))
    return current


def _receipt(data: dict) -> dict:
    # Command metadata and text stay within the owner-private queue and history.
    allowed = ("commandId", "action", "status", "turnId", "code", "message", "controlEpoch", "taskId", "terminalStatus",
               "state")
    return {key: data[key] for key in allowed if key in data}


def _signature(command: dict) -> str:
    return hashlib.sha256(_encode(command).encode()).hexdigest()


def _check_control_id(value: Any) -> bool:
    return isinstance(value, str) and _CONTROL_ID.fullmatch(value) is not None


def _positive(value: Any) -> bool:
    return type(value) is int and 0 <= value < 1 << 53


_ACTION_FIELDS = {
    "takeover": set(),
    "release": {"continueCommandIds", "expectedQueueVersion"},
    "send": {"input", "attachmentIds", "model", "effort"},
    "enqueue": {"input", "attachmentIds", "model", "effort", "expectedQueueVersion"},
    "steer": {"input", "attachmentIds", "expectedTurnId", "targetCommandId", "expectedQueueVersion"},
    "interrupt": {"expectedTurnId"},
    "pause": {"expectedQueueVersion"},
    "resumeQueue": {"expectedQueueVersion"},
    "edit": {"input", "attachmentIds", "model", "effort", "targetCommandId", "expectedQueueVersion"},
    "move": {"targetCommandId", "position", "expectedQueueVersion"},
    "remove": {"targetCommandId", "expectedQueueVersion"},
    "answer": {"requestId", "answers", "expectedTurnId"},
}


def _command_data(payload: dict) -> dict:
    payload = dict(payload)
    command_id, action, epoch = (payload.get(k) for k in ("commandId", "action", "expectedControlEpoch"))
    if (not _check_control_id(command_id) or not isinstance(action, str) or action not in _ACTION_FIELDS
            or not _positive(epoch) or set(payload) - _ACTION_FIELDS[action] -
            {"commandId", "action", "expectedControlEpoch"}):
        raise ControlError("invalid", "Codex 操作的字段无效", 422)
    if action in {"steer", "interrupt", "answer"} and not _check_control_id(payload.get("expectedTurnId")):
        raise ControlError("invalid", "需要明确指定当前轮次", 422)
    if action in {"pause", "resumeQueue", "edit", "move", "remove"} or \
            "targetCommandId" in payload or "expectedQueueVersion" in payload:
        if not _positive(payload.get("expectedQueueVersion")):
            raise ControlError("invalid", "需要指定队列版本", 422)
    if action in {"edit", "move", "remove"} or "targetCommandId" in payload:
        if not _check_control_id(payload.get("targetCommandId")):
            raise ControlError("invalid", "待修改的队列项无效", 422)
    if action == "steer" and "targetCommandId" in payload and ("input" in payload or "attachmentIds" in payload):
        raise ControlError("invalid", "插话只能使用选中的队列项或新输入", 422)
    if action == "move" and not _positive(payload.get("position")):
        raise ControlError("invalid", "目标队列位置无效", 422)
    if "continueCommandIds" in payload:
        ids = payload["continueCommandIds"]
        if (not isinstance(ids, list) or len(ids) > _QUEUE_LIMIT or not all(_check_control_id(i) for i in ids)
                or len(set(ids)) != len(ids)):
            raise ControlError("invalid", "待继续的操作无效", 422)
    if action == "answer":
        answers = payload.get("answers")
        if isinstance(answers, dict):
            answers = {key: value["answers"] if isinstance(value, dict) and set(value) == {"answers"} else value
                       for key, value in answers.items()}
            payload["answers"] = answers
        if (not _check_control_id(payload.get("requestId")) or not isinstance(answers, dict) or len(answers) > 20
                or any(not _check_control_id(key) or not isinstance(values, list) or len(values) != 1
                       or any(not isinstance(value, str) or not 0 < len(value) <= 2000 for value in values)
                       for key, values in answers.items())):
            raise ControlError("invalid", "Codex 请求的答复无效", 422)
    for field, limit in (("model", 80), ("effort", 12)):
        if field in payload and (not isinstance(payload[field], str) or len(payload[field]) > limit
                                 or (payload[field] and not _CONTROL_ID.fullmatch(payload[field]))):
            raise ControlError("invalid", "Codex 的模型选项无效", 422)
    if "attachmentIds" in payload:
        try:
            attachment_ids(payload["attachmentIds"])
        except ValueError as error:
            raise ControlError("invalid", str(error), 422) from error
    if action in {"send", "enqueue", "edit"} or (action == "steer" and "targetCommandId" not in payload):
        items = payload.get("input", [])
        if (not isinstance(items, list) or len(items) > 8 or
                any(not isinstance(item, dict) or set(item) != {"type", "text"} or item["type"] != "text"
                    or not isinstance(item["text"], str) or not item["text"].strip() for item in items)
                or sum(len(item["text"]) for item in items) > _INLINE_LIMIT
                or not (items or payload.get("attachmentIds"))):
            raise ControlError("invalid", "请输入要发送给 Codex 的文字或添加会话附件", 422)
    return payload
