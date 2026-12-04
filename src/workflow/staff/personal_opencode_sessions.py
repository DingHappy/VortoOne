"""Owner-local OpenCode session bindings and their shared conversation history."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from src.agents.personal_opencode import is_opencode_session_id, opencode_data_home, run_personal_opencode
from src.agents.personal_opencode_history import NativeHistory, read_native_history
from src.utils.state_dir import state_dir
from src.workflow.staff.initiators import personal_codex_owner_binding


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _session_id(value: str) -> str:
    if not isinstance(value, str) or len(value) != 36 or str(uuid.UUID(value)) != value:
        raise ValueError("OpenCode 会话标识无效")
    return value


def _title(value: str) -> str:
    title = " ".join(value.split())
    if not 0 < len(title) <= 80 or not title.isprintable():
        raise ValueError("会话名称需要 1～80 个可显示字符")
    return title


def _desktop_has_exact_session(cwd: str, native: str) -> bool:
    """The desktop project link can select the project's last viewed session."""
    try:
        database = opencode_data_home() / "opencode" / "opencode.db"
        if not database.is_file():
            return False
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as connection:
            rows = connection.execute(
                "SELECT id, parent_id, time_archived FROM session WHERE directory = ? LIMIT 2",
                (cwd,),
            ).fetchall()
        return rows == [(native, None, None)]
    except (OSError, RuntimeError, sqlite3.Error, ValueError):
        return False


def _local_turn(turn: sqlite3.Row, running: bool) -> tuple[dict, dict]:
    status, body = turn["status"], turn["reply"]
    if status == "running" and not running:
        status, body = "failed", "上一轮 OpenCode 执行已中断，可以在原会话继续发送消息。"
    return (
        {"id": f"{turn['number']}-user", "role": "user", "body": turn["prompt"],
         "createdAt": turn["created_at"]},
        {"id": f"{turn['number']}-assistant", "role": "assistant", "body": body,
         "createdAt": turn["updated_at"], "status": status},
    )


def _shared_messages(snapshot: NativeHistory, turns: list[sqlite3.Row], running: bool) -> list[dict]:
    # Successful turns already live in OpenCode. Showing local copies as well
    # would duplicate them and resurrect messages reverted in OpenCode.
    messages = list(snapshot.messages)
    users = [message for message in messages if message["role"] == "user"]
    answered = {message.get("parentId") for message in messages if message["role"] == "assistant"}
    matched: set[str] = set()
    newest = messages[-1]["createdAt"] if messages else ""
    for turn in turns:
        if turn["status"] == "done":
            continue
        # Preserve failures submitted after the current undo, while hiding older local history.
        if (
            snapshot.revert_message_id and turn["status"] != "running"
            and (turn["revert_message_id"], turn["revert_part_id"]) != (snapshot.revert_message_id, snapshot.revert_part_id)
        ):
            continue
        user, assistant = _local_turn(turn, running)
        end = _now() if assistant["status"] == "running" else assistant["createdAt"]
        parent = next((message for message in users
                       if message["id"] not in matched
                       and user["createdAt"] <= message["createdAt"] <= end
                       and message["body"] == user["body"]), None)
        if parent is not None:
            matched.add(parent["id"])
            if parent["id"] not in answered and assistant["createdAt"] >= newest:
                messages.append({**assistant, "createdAt": max(parent["createdAt"], assistant["createdAt"])})
        elif assistant["status"] == "running" or assistant["createdAt"] >= newest:
            messages.extend((user, assistant))
    return sorted(messages, key=lambda message: message["createdAt"])


class OpenCodeBusy(ValueError):
    pass


class OpenCodeSessions:
    def __init__(self, root: str):
        home = personal_codex_owner_binding(root)
        identity = json.dumps([str(Path(root).resolve()), home], sort_keys=True)
        owner = hashlib.sha256(identity.encode()).hexdigest()[:32]
        self.directory = state_dir(root).resolve() / "personal-opencode" / owner

    @contextmanager
    def _db(self):
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.directory.resolve() != self.directory:
            raise ValueError("OpenCode 会话存储路径无效")
        database = self.directory / "sessions.sqlite3"
        if database.is_symlink():
            raise ValueError("OpenCode 会话存储路径无效")
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.row_factory = sqlite3.Row
            connection.execute("""CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, native_id TEXT UNIQUE,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
            connection.execute("""CREATE TABLE IF NOT EXISTS turns (
                number INTEGER PRIMARY KEY, session_id TEXT NOT NULL, client_id TEXT NOT NULL,
                prompt TEXT NOT NULL, status TEXT NOT NULL, reply TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                UNIQUE (session_id, client_id))""")
            connection.execute("""CREATE TABLE IF NOT EXISTS turn_reverts (
                number INTEGER PRIMARY KEY REFERENCES turns (number), message_id TEXT NOT NULL, part_id TEXT)""")
            yield connection

    def _row(self, connection, session_id: str):
        row = connection.execute("SELECT * FROM sessions WHERE id = ?", (_session_id(session_id),)).fetchone()
        if row is None:
            raise ValueError("没有这个 OpenCode 会话")
        return row

    def _chat(self, session_id: str) -> Path:
        path = self.directory / "sessions" / _session_id(session_id) / "chat"
        if path.resolve() != path:
            raise ValueError("OpenCode 会话工作目录无效")
        return path

    @contextmanager
    def _lease(self, session_id: str):
        import fcntl

        folder = self._chat(session_id).parent
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(folder / "lock", os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
        with os.fdopen(fd, "r+b") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise OpenCodeBusy("OpenCode 还在处理这条会话，请等上一轮结束") from None
            yield

    def _running(self, session_id: str) -> bool:
        if not (self._chat(session_id).parent / "lock").exists():
            return False
        try:
            with self._lease(session_id):
                return False
        except OpenCodeBusy:
            return True

    def _view(self, row: sqlite3.Row) -> dict:
        session = row["id"]
        native = row["native_id"]
        cwd = self._chat(session)
        if native is not None and not is_opencode_session_id(native):
            raise ValueError("OpenCode 原生会话标识无效")
        return {"id": session, "title": row["title"], "nativeId": native,
                "createdAt": row["created_at"], "updatedAt": row["updated_at"],
                "running": self._running(session), "cwd": str(cwd) if cwd.is_dir() else None}

    @staticmethod
    def _native_history(view: dict) -> NativeHistory | None:
        if view["nativeId"] and view["cwd"]:
            return read_native_history(view["cwd"], view["nativeId"])
        return None

    @staticmethod
    def _apply_native_state(view: dict, snapshot: NativeHistory | None) -> None:
        if snapshot is not None:
            view["running"] = view["running"] or snapshot.running
            view["updatedAt"] = max(view["updatedAt"], snapshot.updated_at)
        view["desktopReady"] = bool(
            view["nativeId"] and view["cwd"] and not view["running"]
            and _desktop_has_exact_session(view["cwd"], view["nativeId"])
        )

    def list(self) -> list[dict]:
        with self._db() as connection:
            rows = connection.execute("SELECT * FROM sessions ORDER BY updated_at DESC, id").fetchall()
        return [self._view(row) for row in rows]

    def create(self, title: str) -> dict:
        title = _title(title)
        session = str(uuid.uuid4())
        now = _now()
        with self._db() as connection:
            connection.execute("INSERT INTO sessions (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                               (session, title, now, now))
        return self.session(session)

    def rename(self, session_id: str, title: str) -> dict:
        title = _title(title)
        with self._db() as connection:
            self._row(connection, session_id)
            connection.execute("UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?", (title, _now(), session_id))
        return self.session(session_id)

    def session(self, session_id: str, *, desktop_check: bool = False) -> dict:
        with self._db() as connection:
            view = self._view(self._row(connection, session_id))
        if desktop_check:
            self._apply_native_state(view, self._native_history(view))
        return view

    def history(self, session_id: str) -> dict:
        with self._db() as connection:
            session = self._view(self._row(connection, session_id))
            turns = connection.execute("""SELECT turns.*, turn_reverts.message_id AS revert_message_id,
                turn_reverts.part_id AS revert_part_id FROM turns LEFT JOIN turn_reverts USING (number)
                WHERE session_id = ? ORDER BY number DESC LIMIT 100""", (session_id,)).fetchall()
        turns.reverse()
        local_running = session["running"]
        snapshot = self._native_history(session)
        self._apply_native_state(session, snapshot)
        messages = (_shared_messages(snapshot, turns, local_running) if snapshot is not None else
                    [message for turn in turns for message in _local_turn(turn, local_running)])
        result = {"session": session, "messages": messages}
        if session["nativeId"]:
            result["historySynced"] = snapshot is not None
        return result

    def _begin(self, session_id: str, client_id: str, prompt: str) -> tuple[str | None, bool]:
        with self._db() as connection:
            session = self._row(connection, session_id)
            existing = connection.execute("SELECT prompt FROM turns WHERE session_id = ? AND client_id = ?",
                                          (session_id, client_id)).fetchone()
            if existing:
                if existing["prompt"] != prompt:
                    raise ValueError("同一条消息的内容已变化，请重新发送")
                return session["native_id"], False
            native_id = session["native_id"]
            snapshot = read_native_history(self._chat(session_id), native_id) if native_id else None
            if snapshot is not None and snapshot.running:
                raise OpenCodeBusy("OpenCode 正在处理这条会话，请等上一轮结束")
            now = _now()
            connection.execute("""UPDATE turns SET status = 'failed', reply = ?, updated_at = ?
                WHERE session_id = ? AND status = 'running'""",
                ("上一轮 OpenCode 执行已中断。", now, session_id))
            turn = connection.execute("""INSERT INTO turns
                (session_id, client_id, prompt, status, created_at, updated_at) VALUES (?, ?, ?, 'running', ?, ?)""",
                (session_id, client_id, prompt, now, now))
            if snapshot is not None and snapshot.revert_message_id is not None:
                connection.execute("INSERT INTO turn_reverts (number, message_id, part_id) VALUES (?, ?, ?)",
                                   (turn.lastrowid, snapshot.revert_message_id, snapshot.revert_part_id))
            connection.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id))
            return session["native_id"], True

    def _bind(self, session_id: str, native_id: str) -> None:
        if not is_opencode_session_id(native_id):
            raise ValueError("OpenCode 未返回有效的会话标识")
        with self._db() as connection:
            row = self._row(connection, session_id)
            if row["native_id"] not in (None, native_id):
                raise ValueError("OpenCode 未接回原会话")
            connection.execute("UPDATE sessions SET native_id = ? WHERE id = ?", (native_id, session_id))

    def _finish(self, session_id: str, client_id: str, status: str, reply: str) -> None:
        now = _now()
        with self._db() as connection:
            connection.execute("""UPDATE turns SET status = ?, reply = ?, updated_at = ?
                WHERE session_id = ? AND client_id = ? AND status = 'running'""",
                (status, reply, now, session_id, client_id))
            connection.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id))

    async def send(self, session_id: str, client_id: str, prompt: str) -> dict:
        prompt = prompt.strip()
        if not prompt:
            raise ValueError("消息不能为空")
        # Check existence before creating any session files. Only a single caller owns the run.
        self.session(session_id)
        with self._lease(session_id):
            native, began = self._begin(session_id, client_id, prompt)
            if began:
                cwd = self._chat(session_id)
                cwd.mkdir(mode=0o700, exist_ok=True)
                try:
                    run = await run_personal_opencode(prompt, str(cwd), resume_session_id=native,
                                                       on_session=lambda sid: self._bind(session_id, sid))
                    if run.error or not run.final_text or not run.session_id:
                        self._finish(session_id, client_id, "failed", run.error or "OpenCode 未返回答复。")
                    else:
                        self._bind(session_id, run.session_id)
                        self._finish(session_id, client_id, "done", run.final_text)
                except asyncio.CancelledError:
                    self._finish(session_id, client_id, "failed", "这轮 OpenCode 执行已中断。")
                    raise
                except (OSError, ValueError, RuntimeError, sqlite3.Error):
                    self._finish(session_id, client_id, "failed", "OpenCode 未能完成本轮，原会话记录已保留。")
        return self.history(session_id)
