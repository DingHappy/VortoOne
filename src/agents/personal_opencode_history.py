"""Read the conversation bound to one VortoOne OpenCode workspace."""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, TypedDict

from src.agents.personal_opencode import is_opencode_session_id, opencode_data_home

_MAX_MESSAGES = 200
_MAX_PARTS = 64
_MAX_TEXT = 65_536
_MAX_TRANSCRIPT = 1_048_576
_ACTIVE_WINDOW_MS = 180_000
_FAILED = "OpenCode 中的这轮回复失败。"
_INTERRUPTED = "OpenCode 中的这轮回复已中断。"
_ATTACHMENT = "此消息包含 OpenCode 附件。"


class _NativeMessageRequired(TypedDict):
    id: str
    role: Literal["user", "assistant"]
    body: str
    createdAt: str


class NativeMessage(_NativeMessageRequired, total=False):
    parentId: str
    status: Literal["done", "running", "failed"]


@dataclass(frozen=True)
class NativeHistory:
    messages: list[NativeMessage]
    running: bool
    updated_at: str
    truncated: bool
    revert_message_id: str | None
    revert_part_id: str | None = None


def _iso_time(milliseconds: int) -> str:
    return datetime.fromtimestamp(milliseconds / 1000, tz=timezone.utc).isoformat(timespec="milliseconds")


_MESSAGES_QUERY = """
    WITH recent AS (
        SELECT id, time_created, time_updated, CASE WHEN json_valid(data) THEN data ELSE '{{}}' END AS info
        FROM message WHERE session_id = ? {cutoff}
        ORDER BY time_created DESC, id DESC LIMIT ?
    )
    SELECT id, time_created, time_updated, json_extract(info, '$.role') AS role,
           json_extract(info, '$.parentID') AS parent_id,
           json_type(info, '$.summary') = 'true' AS summary,
           json_type(info, '$.error') = 'object' AS failed,
           json_type(info, '$.time.completed') IN ('integer', 'real') AS completed,
           json_extract(info, '$.finish') AS finish
    FROM recent ORDER BY time_created DESC, id DESC
"""

_PARTS_QUERY = """
    WITH parts AS (
        SELECT id, CASE WHEN json_valid(data) THEN data ELSE '{{}}' END AS content
        FROM part WHERE message_id = ? AND session_id = ? {cutoff}
    )
    SELECT json_extract(content, '$.type') AS type,
           CASE WHEN json_extract(content, '$.type') = 'text' AND json_type(content, '$.text') = 'text'
                THEN substr(json_extract(content, '$.text'), 1, ?) END AS body
    FROM parts
    WHERE json_extract(content, '$.type') IN ('text', 'file')
      AND coalesce(json_extract(content, '$.synthetic'), 0) = 0
      AND coalesce(json_extract(content, '$.ignored'), 0) = 0
    ORDER BY id LIMIT ?
"""


def _message_body(
    connection: sqlite3.Connection, message_id: str, native_id: str, part_id: str | None,
) -> tuple[str, bool]:
    params = (message_id, native_id) + ((part_id,) if part_id else ())
    sql = _PARTS_QUERY.format(cutoff="AND id < ?" if part_id else "")
    parts = connection.execute(sql, (*params, _MAX_TEXT + 1, _MAX_PARTS + 1))
    chunks: list[str] = []
    attachment = False
    remaining = _MAX_TEXT
    for index, part in enumerate(parts):
        if index == _MAX_PARTS:
            return "\n\n".join(chunks) or (_ATTACHMENT if attachment else ""), True
        if part["type"] == "file":
            attachment = True
        elif isinstance(part["body"], str) and part["body"]:
            text = part["body"]
            remaining -= 2 if chunks else 0
            if len(text) > remaining:
                if remaining > 0:
                    chunks.append(text[:remaining])
                return "\n\n".join(chunks), True
            chunks.append(text)
            remaining -= len(text)
    return "\n\n".join(chunks) or (_ATTACHMENT if attachment else ""), False


def _recent_run(row: sqlite3.Row, archived: bool, now_ms: int) -> bool:
    if archived or not 0 <= now_ms - row["time_updated"] < _ACTIVE_WINDOW_MS or row["failed"]:
        return False
    return row["role"] == "user" or (
        row["role"] == "assistant" and (not row["completed"] or row["finish"] == "tool-calls")
    )


def _read_snapshot(connection: sqlite3.Connection, cwd: str, native_id: str) -> NativeHistory | None:
    # Match both halves of the persisted binding before reading any messages.
    session = connection.execute(
        """SELECT time_updated, time_archived,
                  CASE WHEN json_valid(revert) THEN json_extract(revert, '$.messageID') END AS revert_message_id,
                  CASE WHEN json_valid(revert) THEN json_extract(revert, '$.partID') END AS revert_part_id
           FROM session WHERE id = ? AND directory = ? AND parent_id IS NULL""",
        (native_id, cwd),
    ).fetchone()
    if session is None:
        return None
    revert_message = session["revert_message_id"]
    revert_part_value = session["revert_part_id"]
    revert_part = revert_part_value if isinstance(revert_part_value, str) and revert_part_value else None
    boundary = None
    if isinstance(revert_message, str):
        boundary = connection.execute("SELECT time_created FROM message WHERE session_id = ? AND id = ?",
                                      (native_id, revert_message)).fetchone()
    if boundary is None:
        revert_message = revert_part = None
        cutoff, params = "", (native_id,)
    else:
        cutoff = "AND (time_created, id) <= (?, ?)" if revert_part else "AND (time_created, id) < (?, ?)"
        params = (native_id, boundary["time_created"], revert_message)
    visible_part_cutoff = revert_part
    if revert_part is not None and connection.execute(
            "SELECT 1 FROM part WHERE session_id = ? AND message_id = ? AND id = ?",
            (native_id, revert_message, revert_part),
    ).fetchone() is None:
        # A part boundary may outlive its part after an interrupted cleanup.
        visible_part_cutoff = None
    rows = connection.execute(_MESSAGES_QUERY.format(cutoff=cutoff), (*params, _MAX_MESSAGES + 1)).fetchall()
    messages: list[NativeMessage] = []
    now_ms = time.time_ns() // 1_000_000
    running = bool(rows and not revert_message and _recent_run(rows[0], session["time_archived"] is not None, now_ms))
    updated = max(session["time_updated"], rows[0]["time_updated"] if rows else 0)
    remaining = _MAX_TRANSCRIPT
    truncated = len(rows) > _MAX_MESSAGES
    for index, row in enumerate(rows[:_MAX_MESSAGES]):
        if row["role"] not in ("user", "assistant") or row["summary"]:
            continue
        body, body_truncated = _message_body(connection, row["id"], native_id,
                                             visible_part_cutoff if row["id"] == revert_message else None)
        truncated |= body_truncated
        status = None
        if row["role"] == "assistant":
            if row["failed"]:
                status, body = "failed", body or _FAILED
            elif index == 0 and running:
                status = "running"
            elif not row["completed"]:
                status, body = "failed", body or _INTERRUPTED
            else:
                status = "done"
        if not body and status != "running":
            continue
        remaining -= len(body.encode("utf-8"))
        if remaining < 0:
            truncated = True
            break
        message: NativeMessage = {"id": row["id"], "role": row["role"], "body": body,
                                  "createdAt": _iso_time(row["time_created"])}
        if status:
            message["status"] = status
            if isinstance(row["parent_id"], str):
                message["parentId"] = row["parent_id"]
        messages.append(message)
    messages.reverse()
    return NativeHistory(messages, running, _iso_time(updated), truncated, revert_message, revert_part)


def read_native_history(cwd: str | Path, native_id: str) -> NativeHistory | None:
    """Read bounded displayable text from the exact native thread in one snapshot."""
    if not is_opencode_session_id(native_id):
        return None
    try:
        directory = Path(cwd)
        if not directory.is_absolute() or not directory.is_dir() or directory.resolve() != directory:
            return None
        database = opencode_data_home() / "opencode" / "opencode.db"
        if not database.is_file():
            return None
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("BEGIN")
            return _read_snapshot(connection, str(directory), native_id)
    except (OSError, OverflowError, RuntimeError, sqlite3.Error, ValueError):
        return None
