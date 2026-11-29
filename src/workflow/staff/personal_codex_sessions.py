"""Owner-private conversations and their native Codex thread bindings."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import uuid
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from src.utils.state_dir import state_dir

DEFAULT_CODEX_SESSION = "default"


def codex_session_id(value: object = None) -> str:
    if value is None or value == DEFAULT_CODEX_SESSION:
        return DEFAULT_CODEX_SESSION
    if isinstance(value, str) and len(value) == 36:
        try:
            if str(uuid.UUID(value)) == value:
                return value
        except ValueError:
            pass
    raise ValueError("个人 Codex 会话标识无效")


def task_codex_session(dispatch: dict) -> str:
    value = dispatch.get("codex_session", DEFAULT_CODEX_SESSION)
    if not isinstance(value, str):
        raise ValueError("个人 Codex 任务的会话标识无效")
    return codex_session_id(value)


def _title(value: object) -> str:
    value = " ".join(value.split()) if isinstance(value, str) else ""
    if not 0 < len(value) <= 80 or any(ord(ch) < 32 or 127 <= ord(ch) < 160 for ch in value):
        raise ValueError("会话名称需要 1～80 个可显示字符")
    return value


def _stamp(moment: float | None = None) -> str:
    return (datetime.now(timezone.utc) if moment is None else datetime.fromtimestamp(moment, timezone.utc)).isoformat()


class PersonalCodexSessions:
    def __init__(self, root: str, staff_id: str, owner: dict):
        self.root = root
        self.staff_id = staff_id
        self.owner = owner
        self.default = PersonalCodexSession(root, staff_id, owner)

    def _session(self, sid: str) -> PersonalCodexSession:
        return self.default if sid == DEFAULT_CODEX_SESSION else PersonalCodexSession(
            self.root, self.staff_id, self.owner, sid)

    def session(self, session_id: str | None = DEFAULT_CODEX_SESSION, *, writable: bool = False) -> PersonalCodexSession:
        session = self._session(codex_session_id(session_id))
        if session._metadata()["archived"] and writable:
            raise ValueError("该 Codex 会话已归档，请先取消归档")
        return session

    def list(self) -> list[dict]:
        sessions = [self.default.view()]
        directory = self.default.directory / "sessions"
        if directory.is_dir():
            for entry in directory.iterdir():
                try:
                    sid = codex_session_id(entry.name)
                except ValueError:
                    continue
                if sid != DEFAULT_CODEX_SESSION and (entry / "session.json").is_file():
                    sessions.append(self._session(sid).view())
        return sorted(sessions, key=lambda item: (item["archived"], item["createdAt"] or "", item["id"]))

    def create(self, title: str) -> dict:
        title = _title(title)
        session = self._session(str(uuid.uuid4()))
        self.default.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        session.directory.mkdir(parents=True, mode=0o700)
        now = _stamp()
        session._save_metadata({"title": title, "archived": False, "createdAt": now, "updatedAt": now})
        return session.view()

    def rename(self, session_id: str, title: str) -> dict:
        session = self.session(session_id)
        session._update_metadata(title=_title(title))
        return session.view()

    def archive(self, session_id: str, archived: bool) -> dict:
        from src.workflow.tasks.tasks import TASK_STATE_LOCK, TaskLedger

        session = self.session(session_id)
        if type(archived) is not bool:
            raise ValueError("归档状态无效")
        with TASK_STATE_LOCK:
            if session._metadata()["archived"] != archived:
                if archived:
                    for task in TaskLedger(self.root).scan().tasks:
                        dispatch = (task.collaboration or {}).get("dispatch", {})
                        if (task.status in {"queued", "running", "blocked"} and dispatch.get("member") == self.staff_id
                                and dispatch.get("personal_codex_owner") == self.owner
                                and task_codex_session(dispatch) == session.id):
                            raise ValueError("该 Codex 会话还有任务在执行，请等待任务结束")
                with session._lease():
                    session._update_metadata(archived=archived)
        return session.view()

    @contextmanager
    def reserve_model_update(self) -> Iterator[None]:
        """The agent-level model can change once every session is idle."""
        from src.workflow.tasks.tasks import TASK_STATE_LOCK

        with TASK_STATE_LOCK, ExitStack() as leases:
            for item in self.list():
                leases.enter_context(self._session(item["id"])._lease())
            yield


class PersonalCodexSession:
    def __init__(self, root: str, staff_id: str, owner: dict, session_id: str = DEFAULT_CODEX_SESSION):
        self.id = codex_session_id(session_id)
        identity = json.dumps([str(Path(root).resolve()), staff_id, owner], sort_keys=True)
        original_key = hashlib.sha256(identity.encode()).hexdigest()[:32]
        root_dir = state_dir(root) / "staff" / "personal-codex" / original_key
        self.key = original_key if self.id == DEFAULT_CODEX_SESSION else hashlib.sha256(
            f"{identity}\0{self.id}".encode()).hexdigest()[:32]
        self.directory = root_dir if self.id == DEFAULT_CODEX_SESSION else root_dir / "sessions" / self.id

    def _metadata(self) -> dict:
        try:
            value = json.loads((self.directory / "session.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            if self.id != DEFAULT_CODEX_SESSION:
                raise ValueError("没有这个个人 Codex 会话") from None
            try:
                stat = (self.directory / "thread").stat()
                now = _stamp(getattr(stat, "st_birthtime", stat.st_mtime))
            except FileNotFoundError:
                now = None
            return {"title": "Codex", "archived": False, "createdAt": now, "updatedAt": now}
        except (ValueError, UnicodeError):
            raise ValueError("个人 Codex 会话元数据无效") from None
        if (not isinstance(value, dict) or type(value.get("archived")) is not bool
                or not isinstance(value.get("title"), str)
                or any(key not in value or (value[key] is not None and not isinstance(value[key], str))
                       for key in ("createdAt", "updatedAt"))):
            raise ValueError("个人 Codex 会话元数据无效")
        return value

    def view(self) -> dict:
        meta = self._metadata()
        running = self.running()
        updated = meta["updatedAt"]
        try:
            started = _stamp((self.directory / "lock").stat().st_mtime)
            updated = max(updated or started, started)
        except FileNotFoundError:
            pass
        return {"id": self.id, "title": meta["title"], "archived": meta["archived"], "createdAt": meta["createdAt"],
                "updatedAt": updated, "threadId": self.thread_id(), "running": running}

    def archived(self) -> bool:
        return self._metadata()["archived"]

    def _save_metadata(self, value: dict) -> None:
        self._write("session.json", json.dumps(value, ensure_ascii=False))

    def _update_metadata(self, **fields) -> None:
        import fcntl

        self.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        with (self.directory / "metadata.lock").open("ab") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            value = self._metadata()
            if any(value[key] != v for key, v in fields.items()):
                now = _stamp()
                value.update(fields, createdAt=value["createdAt"] or now, updatedAt=now)
                self._save_metadata(value)

    def thread_id(self) -> str | None:
        try:
            value = (self.directory / "thread").read_text(encoding="ascii").strip()
            if str(uuid.UUID(value)) == value:
                return value
        except FileNotFoundError:
            return None
        except (UnicodeError, ValueError):
            pass
        raise ValueError("个人 Codex 的会话记录无效，未创建替代会话")

    @contextmanager
    def _lease(self) -> Iterator[None]:
        import fcntl

        self.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        with (self.directory / "lock").open("ab") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("Codex 还在处理上一条消息，请等这一轮结束再继续") from None
            yield

    @contextmanager
    def reserve(self) -> Iterator[None]:
        """Hold the conversation while a VortoOne turn is running, including delivery."""
        with self._lease():
            if self._metadata()["archived"]:
                raise ValueError("该 Codex 会话已归档，请先取消归档")
            os.utime(self.directory / "lock", None)
            yield

    def running(self) -> bool:
        import fcntl

        try:
            with (self.directory / "lock").open("rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except FileNotFoundError:
            return False
        except BlockingIOError:
            return True
        return False

    def chat_dir(self) -> Path:
        folder = self.directory / "chat"
        folder.mkdir(mode=0o700, exist_ok=True)
        return folder

    def remember(self, thread_id: str | None) -> None:
        if thread_id is None:
            return
        if str(uuid.UUID(thread_id)) != thread_id:
            raise ValueError("Codex 返回了无效的会话标识")
        previous = self.thread_id()
        if previous == thread_id:
            return
        if previous is not None:
            raise ValueError("Codex 没有接回原会话，未替换现有记录")
        self._write("thread", thread_id)

    def delivery(self) -> dict:
        try:
            record = json.loads((self.directory / "delivered").read_text(encoding="ascii"))
        except FileNotFoundError:
            return {}
        if not isinstance(record, dict):
            raise ValueError("个人 Codex 的交付记录无效")
        return record

    def delivered(self, diff: str) -> bool:
        return self.delivery().get("digest") == hashlib.sha256(diff.encode()).hexdigest()

    def remember_delivery(self, diff: str, delivery: dict) -> None:
        self._write("delivered", json.dumps({"digest": hashlib.sha256(diff.encode()).hexdigest(),
                                            "branch": delivery["branch"], "head": delivery["head"]}))

    def forget_delivery(self) -> None:
        (self.directory / "delivered").unlink(missing_ok=True)

    def _write(self, name: str, value: str) -> None:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.directory, prefix=f".{name}.",
                                         delete=False) as handle:
            temporary = Path(handle.name)
            try:
                handle.write(value + "\n")
                handle.close()
                temporary.replace(self.directory / name)
            finally:
                temporary.unlink(missing_ok=True)
