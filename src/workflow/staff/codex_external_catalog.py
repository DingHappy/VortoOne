"""Owner-authorized, query-only view of the local Codex App Server history."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import secrets
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.agents.codex_app_server import (
    _LINE_LIMIT,
    _SUPPORTED_VERSION,
    CodexAppServer,
    CodexAppServerError,
    _app_settings,
    _dictionary,
    _id,
)
from src.agents.external_workers import (
    _env_for,
    _personal_codex_binary,
    _personal_codex_check,
    _personal_codex_env,
    worker_home,
)
from src.utils.state_dir import state_dir

_SOURCES = ("cli", "vscode", "appServer")
_LIST_PAGE = 24
_ITEM_PAGE = 16
_LEGACY_SNAPSHOT_LIMIT = 768 * 1024
_CURSOR_LIFETIME = 900
_TOKEN_LIMIT = 4_096
_QUERY = Callable[[str, dict], Awaitable[Any]]


class ExternalCodexError(ValueError):
    def __init__(self, code: str, message: str, *, status: int = 409):
        super().__init__(message)
        self.code, self.status = code, status


def _unavailable() -> ExternalCodexError:
    return ExternalCodexError("session_unavailable", "这个本机 Codex 会话当前不可用", status=404)


def _token_crypto():
    # The core server can run without the optional mobile cryptography dependency.
    try:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESSIV
    except ImportError as error:
        raise ExternalCodexError("unsupported", "当前安装缺少本机历史加密组件") from error
    return AESSIV, InvalidTag


def external_read_enabled() -> bool:
    if os.environ.get("VORTOONE_CODEX_EXTERNAL_READ", "1") != "1":
        return False
    try:
        _token_crypto()
    except ExternalCodexError:
        return False
    return True


def _encode(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()


def _fingerprint(value: Any) -> str:
    return hashlib.sha256(_encode(value)).hexdigest()


def _time(value: Any) -> str | None:
    if type(value) is not int or not 0 < value < 253_402_300_800:
        return None
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def _profile_stat(home: Path) -> os.stat_result:
    info = home.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022
            or not home.is_absolute() or home.resolve(strict=True) != home):
        raise ExternalCodexError("unsafe_source", "无法验证本机 Codex 历史目录")
    return info


def _source_home() -> Path:
    if sys.platform != "darwin" or os.getuid() != os.geteuid() or worker_home() is not None:
        raise ExternalCodexError("unsupported", "此设备无法连接本机 Codex 历史")
    import pwd

    return Path(pwd.getpwuid(os.getuid()).pw_dir).resolve(strict=True) / ".codex"


def _source_stamp(home: Path) -> str:
    info = _profile_stat(home)
    state: list = [os.getuid(), str(home), info.st_dev, info.st_ino]
    # Only stat the credential file so keychain-only profiles and sign-out count
    # as different local epochs. Credentials never enter VortoOne.
    for name in ("auth.json", "config.toml"):
        path = home / name
        try:
            current = path.lstat()
        except FileNotFoundError:
            state.append(None)
            continue
        if (not stat.S_ISREG(current.st_mode) or current.st_uid != os.getuid()
                or current.st_mode & 0o022 or current.st_nlink != 1):
            raise ExternalCodexError("unsafe_source", "无法验证本机 Codex 账号或配置")
        state.append((current.st_dev, current.st_ino, current.st_mtime_ns, current.st_size))
    return _fingerprint(state)


async def native_account_scope(call: _QUERY, home: Path) -> str:
    """Fingerprint the active ChatGPT account and exact native history source."""
    info = _profile_stat(home)
    identity = _dictionary(await call("account/read", {"refreshToken": False}))
    account = _dictionary(identity.get("account"))
    if account.get("type") != "chatgpt":
        raise ExternalCodexError("signed_out", "请先在本机 Codex 登录 ChatGPT")
    try:
        sessions = _dictionary(await call("accountSession/list", {}))
    except CodexAppServerError as error:
        if error.code not in {"unsupported", "native_failed"}:
            raise
        sessions = _dictionary(await call("account/sessions/list", {}))
    active_id = _id(sessions.get("activeSessionId"))
    rows = sessions.get("sessions")
    if not isinstance(rows, list) or len(rows) > 100:
        raise ExternalCodexError("account_unverified", "无法核对当前 Codex 账号范围")
    active: dict = next((row for row in rows if active_id and _dictionary(row).get("sessionId") == active_id), {})
    if active_id and not active:
        raise ExternalCodexError("account_unverified", "无法核对当前 Codex 账号范围")
    user = _id(identity.get("userId"))
    active_user = _id(active.get("userId"))
    workspace = _id(_dictionary(identity.get("workspaceRouting")).get("chatgptAccountId"))
    active_workspace = _id(active.get("selectedWorkspaceAccountId"))
    if ((user and active_user and user != active_user)
            or (workspace and active_workspace and workspace != active_workspace)):
        raise ExternalCodexError("account_unverified", "无法核对当前 Codex 账号范围")
    email = account.get("email")
    subject = user or active_user
    if not subject and isinstance(email, str) and "@" in email and 3 <= len(email) <= 254:
        active_email = active.get("email")
        if isinstance(active_email, str) and active_email.casefold() != email.casefold():
            raise ExternalCodexError("account_unverified", "无法核对当前 Codex 账号范围")
        subject = f"email:{email.casefold()}"
    if not subject:
        raise ExternalCodexError("account_unverified", "无法核对当前 Codex 账号范围")
    return _fingerprint([os.getuid(), str(home), info.st_dev, info.st_ino, subject, workspace or active_workspace])


def _catalog_binary(home: Path) -> str:
    binary = _personal_codex_binary()
    if not binary:
        raise ExternalCodexError("missing", "本机尚未安装支持的 Codex CLI")
    reply = _personal_codex_check([binary, "--version"], Path("/"), _personal_codex_env(home))
    if reply.returncode or reply.stdout.strip() != _SUPPORTED_VERSION:
        raise ExternalCodexError("unsupported", "本机 Codex 版本暂不支持安全分页")
    return binary


@asynccontextmanager
async def _open_query_server(home: Path) -> AsyncIterator[CodexAppServer]:
    """Open the pinned App Server. Only fixed read RPCs are exposed below."""
    binary = await asyncio.to_thread(_catalog_binary, home)
    with tempfile.TemporaryDirectory(prefix="vorto-codex-catalog-") as scratch:
        cwd = Path(scratch).resolve(strict=True)
        env = _personal_codex_env(home)
        env["CODEX_DISABLE_REMOTE_CONTROL"] = "1"
        argv = [binary, "app-server", "--stdio", "--strict-config", *_app_settings(cwd, home, home, False),
                "-c", 'cli_auth_credentials_store="auto"']
        process = await asyncio.create_subprocess_exec(
            *argv, cwd=cwd, env=_env_for(binary, env), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            limit=_LINE_LIMIT, start_new_session=True,
        )
        server = CodexAppServer(process, cwd, lambda _: None, lambda: None)
        server._verified_runtime = home
        try:
            await server._initialize()
            yield server
        finally:
            await server.close()


@dataclass(frozen=True)
class ExternalCodexRecord:
    ref: str
    native_id: str
    source_home: Path
    cwd: Path | None
    rollout_path: Path | None
    source_version: str
    account_scope: str
    source_stamp: str
    title: str
    project_label: str
    updated_at: str | None
    source: str

    def row(self) -> dict:
        return {
            "ref": self.ref, "title": self.title, "projectLabel": self.project_label, "updatedAt": self.updated_at,
            "source": self.source, "sourceVersion": self.source_version, "observedAt": _time(int(time.time())),
            "capabilities": {"history": True, "continue": self.cwd is not None and self.rollout_path is not None},
        }


def _is_personal(row: dict) -> bool:
    return (
        _id(row.get("id")) is not None and row.get("source") in _SOURCES
        and not any(row.get(field) for field in (
            "ephemeral", "archived", "parentThreadId", "attachedToThreadId", "agentRole", "agentNickname",
        ))
    )


def _rollout(home: Path, value: Any) -> Path | None:
    if not isinstance(value, str) or len(value) > 4_096 or "\0" in value:
        return None
    path = Path(value)
    if not path.is_relative_to(home / "sessions") or path.suffix != ".jsonl":
        return None
    try:
        info = path.lstat()
        if (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o022
                and info.st_nlink == 1 and path.resolve(strict=True) == path):
            return path
    except (OSError, RuntimeError):
        pass
    return None


def _project(value: Any) -> Path | None:
    if not isinstance(value, str) or len(value) > 4_096 or "\0" in value or not Path(value).is_absolute():
        return None
    path = Path(value)
    try:
        if path.resolve(strict=True) == path and path.is_dir():
            return path
    except (OSError, RuntimeError):
        pass
    return None


def _project_label(server: CodexAppServer, value: Any) -> str:
    name = Path(value).name if isinstance(value, str) and len(value) <= 4_096 else ""
    return server._text(name, 80).strip() or "未知项目"


def _token(key: bytes, purpose: str, value: Any) -> str:
    AESSIV, _ = _token_crypto()
    sealed = AESSIV(key).encrypt(_encode(value), [purpose.encode()])
    return base64.urlsafe_b64encode(sealed).decode().rstrip("=")


def _open_token(key: bytes, purpose: str, token: str) -> Any:
    AESSIV, InvalidTag = _token_crypto()
    if not token or len(token) > _TOKEN_LIMIT:
        raise _unavailable()
    try:
        sealed = base64.b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)
        # Canonical encoding keeps alternative URLs from acting as separate refs.
        if base64.urlsafe_b64encode(sealed).decode().rstrip("=") != token:
            raise _unavailable()
        return json.loads(AESSIV(key).decrypt(sealed, [purpose.encode()]))
    except (InvalidTag, ValueError, UnicodeError) as error:
        raise _unavailable() from error


def _cursor(key: bytes, purpose: str, value: Any) -> str:
    return _token(key, purpose, [int(time.time()) + _CURSOR_LIFETIME, value])


def _open_cursor(key: bytes, purpose: str, token: str) -> Any:
    expiry, state = _open_token(key, purpose, token)
    if expiry < time.time():
        raise _unavailable()
    return state


def _native_cursor(result: dict) -> str | None:
    value = result.get("nextCursor")
    if value is not None and (not isinstance(value, str) or not 0 < len(value) <= 1_200):
        raise ExternalCodexError("unsupported", "本机 Codex 没有返回可安全使用的分页游标")
    return value


def _history_item(server: CodexAppServer, key: bytes, turn: str, raw: Any) -> dict | None:
    item = _dictionary(raw)
    item_id = _id(item.get("id"))
    kind = item.get("type")
    if not item_id:
        return None
    text: Any
    if kind == "userMessage":
        parts = item.get("content")
        if not isinstance(parts, list):
            return None
        text = "\n".join(part["text"] for part in parts[:32] if isinstance(part, dict)
                         and part.get("type") == "text" and isinstance(part.get("text"), str))
        kind = "user"
    elif kind in ("agentMessage", "plan"):
        text = item.get("text")
        kind = "assistant"
    elif kind == "commandExecution":
        code = item.get("exitCode")
        label = f"命令结果 · 退出码 {code}" if type(code) is int else "命令结果"
        # Keep the result read-only and omit executable command and environment metadata.
        output = item.get("aggregatedOutput")
        text = f"{label}\n{output}" if isinstance(output, str) and output else label
        kind = "command"
    elif kind == "fileChange":
        changes = item.get("changes")
        text = f"文件变更 · {len(changes)} 项" if isinstance(changes, list) else "文件变更"
        kind = "files"
    else:
        return None
    if not isinstance(text, str) or not text.strip():
        return None
    return {"id": _token(key, "history-item", [turn, item_id]), "kind": kind,
            "text": server._text(text, 4_000), "truncated": len(text) > 4_000}


def _rollout_stamp(record: ExternalCodexRecord) -> tuple[int, int, int, int] | None:
    path = _rollout(record.source_home, str(record.rollout_path))
    if path is None:
        return None
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        return None
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size


class ExternalCodexCatalog:
    def __init__(self, root: str, owner_id: str, device_binding: str):
        root_path = Path(root).resolve()
        self._directory = state_dir(root_path) / "staff" / "codex-external" / _fingerprint([
            str(root_path), owner_id, device_binding, os.getuid(),
        ])
        self._grant = self._directory / "grant.json"

    def _check_directory(self) -> None:
        info = self._directory.lstat()
        if (not stat.S_ISDIR(info.st_mode) or self._directory.resolve(strict=True) != self._directory
                or info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise ExternalCodexError("unsafe_source", "本机 Codex 授权状态不可用")

    def _load(self) -> tuple[bytes, str] | None:
        try:
            self._check_directory()
            fd = os.open(self._grant, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
                    or info.st_nlink != 1 or info.st_size > 512):
                raise ExternalCodexError("unsafe_source", "本机 Codex 授权状态不可用")
            value = _dictionary(json.load(handle))
        key, scope = value.get("key"), value.get("scope")
        if not isinstance(key, str) or len(key) != 128 or not isinstance(scope, str) or len(scope) != 64:
            raise ExternalCodexError("unsafe_source", "本机 Codex 授权状态不可用")
        return bytes.fromhex(key), scope

    def _write(self, key: bytes, scope: str) -> None:
        self._directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._check_directory()
        fd, temp = tempfile.mkstemp(prefix="grant-", dir=self._directory)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(_encode({"key": key.hex(), "scope": scope}))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, self._grant)
        finally:
            Path(temp).unlink(missing_ok=True)

    @asynccontextmanager
    async def _query(self) -> AsyncIterator[tuple[CodexAppServer, Path, str]]:
        if not external_read_enabled():
            raise ExternalCodexError("disabled", "本机历史读取已关闭", status=404)
        try:
            home = _source_home()
            stamp = _source_stamp(home)
            async with _open_query_server(home) as server:
                yield server, home, stamp
                if stamp != _source_stamp(home):
                    raise ExternalCodexError("account_unverified", "Codex 账号或配置已变化，请重新核对")
        except FileNotFoundError as error:
            raise ExternalCodexError("missing", "未找到本机 Codex 历史目录") from error
        except CodexAppServerError as error:
            if error.code == "session_lost":
                raise _unavailable() from error
            raise ExternalCodexError(error.code, "本机 Codex 无法提供已授权的历史") from error
        except (OSError, TimeoutError, subprocess.TimeoutExpired) as error:
            raise ExternalCodexError("session_unavailable", "本机 Codex 历史当前不可用") from error

    @asynccontextmanager
    async def _authorized(self) -> AsyncIterator[tuple[CodexAppServer, Path, str, bytes, str]]:
        grant = self._load()
        if grant is None:
            raise _unavailable()
        key, scope = grant
        async with self._query() as (server, home, stamp):
            if await native_account_scope(server._call, home) != scope:
                # A stale in-flight request must never revoke a newer authorization.
                if self._load() == grant:
                    self._grant.unlink(missing_ok=True)
                raise _unavailable()
            yield server, home, stamp, key, scope
            if (self._load() != grant or not external_read_enabled()
                    or await native_account_scope(server._call, home) != scope):
                raise _unavailable()

    async def status(self) -> dict:
        if not external_read_enabled():
            return {"connected": False, "available": False, "reason": "本机历史读取已关闭"}
        if self._load() is None:
            return {"connected": False, "available": True, "reason": None}
        try:
            async with self._authorized():
                pass
        except ExternalCodexError as error:
            return {"connected": False, "available": error.code not in {"disabled", "unsupported"}, "reason": str(error)}
        return {"connected": True, "available": True, "reason": None}

    async def connect(self) -> dict:
        async with self._query() as (server, home, _):
            scope = await native_account_scope(server._call, home)
        current = self._load()
        if current is None or current[1] != scope:
            self._write(secrets.token_bytes(64), scope)
        return {"connected": True, "available": True, "reason": None}

    async def disconnect(self) -> dict:
        if self._load() is not None:
            self._grant.unlink(missing_ok=True)
        return {"connected": False, "available": external_read_enabled(), "reason": None}

    @staticmethod
    def _list_args(**extra: Any) -> dict:
        return {
            "currentAccountOnly": True, "useStateDbOnly": True, "sourceKinds": list(_SOURCES),
            "modelProviders": [], "archived": False, "includeAttachedThreads": False,
            "sortKey": "updated_at", "sortDirection": "desc", "limit": _LIST_PAGE, **extra,
        }

    @staticmethod
    def _record(server: CodexAppServer, home: Path, stamp: str, key: bytes, scope: str,
                row: dict, details: dict | None = None) -> ExternalCodexRecord:
        native_id = row["id"]
        raw = details or row
        return ExternalCodexRecord(
            ref=_token(key, "thread", native_id), native_id=native_id, source_home=home, cwd=_project(raw.get("cwd")),
            rollout_path=_rollout(home, raw.get("path")),
            source_version=_fingerprint([native_id, row.get("updatedAt"), row.get("cwd"), row.get("path"),
                                         row.get("source"), row.get("sessionId")]),
            account_scope=scope, source_stamp=stamp,
            title=server._text(row.get("name"), 120).strip() or "Codex 会话",
            project_label=_project_label(server, row.get("cwd")), updated_at=_time(row.get("updatedAt")),
            source=row["source"],
        )

    async def list_sessions(self, cursor: str | None = None, project: str | None = None) -> dict:
        if project is not None and not 0 < len(project) <= 120:
            raise _unavailable()
        async with self._authorized() as (server, home, stamp, key, scope):
            purpose = f"directory:{project or ''}"
            native = _open_cursor(key, purpose, cursor) if cursor else None
            result = _dictionary(await server._call("thread/list", self._list_args(cursor=native)))
            rows = result.get("data")
            if not isinstance(rows, list) or len(rows) > _LIST_PAGE:
                raise ExternalCodexError("unsupported", "本机 Codex 未返回可安全分页的索引")
            items = {}
            for item in rows:
                row = _dictionary(item)
                if _is_personal(row):
                    record = self._record(server, home, stamp, key, scope, row)
                    if project is None or record.project_label == project:
                        items[record.ref] = record.row()
            next_cursor = _native_cursor(result)
            return {"items": list(items.values()), "nextCursor": (
                _cursor(key, purpose, next_cursor) if next_cursor is not None else None
            )}

    async def _resolve(self, server: CodexAppServer, home: Path, stamp: str, key: bytes, scope: str,
                       ref: str) -> tuple[ExternalCodexRecord, dict]:
        native_id = _id(_open_token(key, "thread", ref))
        if not native_id:
            raise _unavailable()
        result = _dictionary(await server._call("thread/list", self._list_args(includedThreadIds=[native_id], limit=1)))
        rows = result.get("data")
        if not isinstance(rows, list) or len(rows) != 1:
            raise _unavailable()
        row = _dictionary(rows[0])
        if not _is_personal(row) or row["id"] != native_id:
            raise _unavailable()
        # An index entry can outlive its rollout. Never let a retargeted local
        # rollout path turn a history request into an unrelated file read.
        if _rollout(home, row.get("path")) is None:
            return self._record(server, home, stamp, key, scope, row), row
        data = _dictionary(await server._call("thread/read", {"threadId": native_id, "includeTurns": False}))
        details = _dictionary(data.get("thread"))
        if (not _is_personal(details) or details["id"] != native_id
                or any(row.get(field) != details.get(field) for field in ("source", "cwd", "path"))):
            raise _unavailable()
        return self._record(server, home, stamp, key, scope, row, details), details

    async def resolve(self, ref: str) -> ExternalCodexRecord:
        async with self._authorized() as (server, home, stamp, key, scope):
            record, _ = await self._resolve(server, home, stamp, key, scope, ref)
            return record

    def assert_current(self, record: ExternalCodexRecord) -> None:
        grant = self._load()
        if (not external_read_enabled() or not grant or grant[1] != record.account_scope
                or _token(grant[0], "thread", record.native_id) != record.ref):
            raise _unavailable()
        try:
            home = _source_home()
            if home != record.source_home or _source_stamp(home) != record.source_stamp:
                raise _unavailable()
        except OSError as error:
            raise _unavailable() from error

    @staticmethod
    async def _legacy_page(server: CodexAppServer, record: ExternalCodexRecord, key: bytes, purpose: str,
                           cursor: dict) -> tuple[list[dict], str | None, str | None]:
        stamp = _rollout_stamp(record)
        if stamp is None:
            return [], None, "本机历史文件当前不可用"
        if stamp[-1] > _LEGACY_SNAPSHOT_LIMIT:
            return [], None, "此历史格式不支持原生分页，记录过长，请在 Codex 查看全文"
        if cursor and cursor["stamp"] != list(stamp):
            raise ExternalCodexError("history_changed", "本机历史已更新，请刷新后重新翻页")
        result = _dictionary(await server._call("thread/read", {"threadId": record.native_id, "includeTurns": True}))
        if _rollout_stamp(record) != stamp:
            raise ExternalCodexError("history_changed", "本机历史已更新，请刷新后重新翻页")
        thread = _dictionary(result.get("thread"))
        turns = thread.get("turns")
        if (not _is_personal(thread) or thread["id"] != record.native_id
                or _rollout(record.source_home, thread.get("path")) != record.rollout_path or not isinstance(turns, list)):
            raise _unavailable()
        history: list[dict] = []
        for raw_turn in turns:
            row = _dictionary(raw_turn)
            turn_id = _id(row.get("id"))
            rows = row.get("items")
            if turn_id and isinstance(rows, list):
                history.extend(item for raw in rows if (item := _history_item(server, key, turn_id, raw)) is not None)
        end = cursor.get("end", len(history))
        start = max(0, end - _ITEM_PAGE)
        more = _cursor(key, purpose, {"mode": "legacy", "stamp": stamp, "end": start}) if start else None
        return history[start:end], more, None

    @staticmethod
    async def _native_page(server: CodexAppServer, record: ExternalCodexRecord, key: bytes, purpose: str,
                           cursor: dict) -> tuple[list[dict], str | None, str | None]:
        turn, item_cursor, turn_cursor = cursor.get("turn"), cursor.get("item"), cursor.get("older")
        if turn is None:
            turns = _dictionary(await server._call("thread/turns/list", {
                "threadId": record.native_id, "itemsView": "notLoaded", "sortDirection": "desc",
                "cursor": turn_cursor, "limit": 1,
            }))
            data = turns.get("data")
            if not isinstance(data, list) or len(data) > 1:
                raise ExternalCodexError("unsupported", "本机 Codex 未返回可安全分页的轮次")
            turn = _id(_dictionary(data[0]).get("id")) if data else None
            turn_cursor = _native_cursor(turns)
        if turn is None:
            return [], None, None
        result = _dictionary(await server._call("thread/items/list", {
            "threadId": record.native_id, "turnId": turn, "sortDirection": "desc",
            "cursor": item_cursor, "limit": _ITEM_PAGE,
        }))
        data = result.get("data")
        if not isinstance(data, list) or len(data) > _ITEM_PAGE:
            raise ExternalCodexError("unsupported", "本机 Codex 未返回可安全分页的消息")
        rows = [_dictionary(raw) for raw in data]
        if any(row.get("turnId") != turn or not isinstance(row.get("item"), dict) for row in rows):
            raise _unavailable()
        items = [item for row in reversed(rows) if (item := _history_item(server, key, turn, row["item"])) is not None]
        more = _native_cursor(result)
        next_cursor = _cursor(key, purpose, {
            "mode": "native", "turn": turn if more else None, "item": more, "older": turn_cursor,
        }) if more or turn_cursor else None
        return items, next_cursor, None

    async def history(self, ref: str, cursor: str | None = None) -> dict:
        result, _ = await self.history_with_record(ref, cursor)
        return result

    async def history_with_record(self, ref: str, cursor: str | None = None) -> tuple[dict, ExternalCodexRecord]:
        async with self._authorized() as (server, home, stamp, key, scope):
            record, details = await self._resolve(server, home, stamp, key, scope, ref)
            purpose = f"history:{ref}"
            page = _open_cursor(key, purpose, cursor) if cursor else {}
            items: list[dict]
            reason: str | None
            if record.rollout_path is None:
                items, next_cursor, reason = [], None, "本机历史文件当前不可用"
            elif page.get("mode") == "legacy" or not page and details.get("historyMode") != "paginated":
                items, next_cursor, reason = await self._legacy_page(server, record, key, purpose, page)
            else:
                try:
                    items, next_cursor, reason = await self._native_page(server, record, key, purpose, page)
                except CodexAppServerError as error:
                    if error.code not in {"native_failed", "unsupported"}:
                        raise
                    if page:
                        raise ExternalCodexError("history_changed", "本机历史分页已变化，请刷新后重新查看") from error
                    items, next_cursor, reason = await self._legacy_page(server, record, key, purpose, {})
            if not reason and any(item["truncated"] for item in items):
                reason = "部分历史内容过长"
            return {"session": record.row(), "items": items, "nextCursor": next_cursor,
                    "observedAt": _time(int(time.time())), "incomplete": reason is not None, "reason": reason}, record
