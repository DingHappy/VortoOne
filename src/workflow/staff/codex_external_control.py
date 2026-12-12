"""Exclusive continuation through the original Codex history and writer namespace."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import stat
import tempfile
import uuid
import weakref
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

from src.agents.codex_app_server import (
    _LINE_LIMIT,
    CodexAppServer,
    _app_settings,
    _select_binary,
)
from src.agents.external_workers import _env_for, _personal_codex_env
from src.utils.state_dir import state_dir
from src.workflow.staff.codex_external_catalog import (
    ExternalCodexCatalog,
    ExternalCodexRecord,
    _source_stamp,
    native_account_scope,
)
from src.workflow.staff.codex_session_control import (
    ControlError,
    SessionControl,
    SessionRunConfig,
    control,
    enabled,
    initialize,
)
from src.workflow.staff.codex_session_state import _database, _process_may_be_alive, _read
from src.workflow.staff.personal_codex_sessions import PersonalCodexSession

_MUTATIONS: weakref.WeakValueDictionary[Path, asyncio.Lock] = weakref.WeakValueDictionary()
_USER_STRINGS = frozenset({"model", "model_reasoning_effort", "model_reasoning_summary", "model_verbosity", "personality"})
_BLOCKED_PROFILE = ("rules", "environments", "requirements.toml", "managed_config.toml", "AGENTS.md",
                    "AGENTS.override.md", ".agents")


def _root_dir(root: str) -> Path:
    return state_dir(root).resolve() / "staff" / "external-codex-control"


def external_mutation(root: str) -> asyncio.Lock:
    path = _root_dir(root)
    lock = _MUTATIONS.get(path)
    if lock is None:
        lock = _MUTATIONS[path] = asyncio.Lock()
    return lock


def _private_directory(path: Path) -> None:
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
            or path.resolve(strict=True) != path):
        raise ControlError("isolation_failed", "无法验证 VortoOne 私人会话目录")


class _ExternalSession(PersonalCodexSession):
    def __init__(self, root: str, source: ExternalCodexRecord):
        if str(uuid.UUID(source.native_id)) != source.native_id:
            raise ControlError("session_lost", "无法核对原始 Codex 线程")
        self.key = hashlib.sha256(json.dumps([source.account_scope, source.native_id]).encode()).hexdigest()
        self.id = f"external-{self.key[:24]}"
        self.directory = _root_dir(root) / self.key
        self._native_id = source.native_id

    def thread_id(self) -> str | None:
        return self._native_id if self.managed() else None

    def archived(self) -> bool:
        return False

    @contextmanager
    def reserve(self) -> Iterator[None]:
        _private_directory(self.directory.parent)
        _private_directory(self.directory)
        with self._lease():
            yield


def _read_only() -> ControlError:
    return ControlError("read_only", "当前原生账号、项目或配置只支持查看历史")


def _owner_path(path: Path, *, directory: bool) -> None:
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022
            or not directory and info.st_nlink != 1):
        raise _read_only()


def _safe_config(home: Path) -> None:
    """Accept only configuration whose runtime-affecting fields we can prove do not escape."""
    for name in _BLOCKED_PROFILE:
        entry = home / name
        if entry.is_symlink() or entry.is_file() or (entry.is_dir() and any(entry.iterdir())):
            raise _read_only()
    skills = home / "skills"
    if skills.is_symlink() or (skills.exists() and (
            not skills.is_dir() or any(item.name != ".system" or item.is_symlink() for item in skills.iterdir()))):
        raise _read_only()
    config_path = home / "config.toml"
    try:
        fd = os.open(config_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022
                or info.st_nlink != 1 or info.st_size > 64 * 1024):
            raise _read_only()
        raw = handle.read(64 * 1024 + 1)
    if len(raw) > 64 * 1024:
        raise _read_only()
    config = tomllib.loads(raw.decode("utf-8"))
    for key, value in config.items():
        if key in _USER_STRINGS and isinstance(value, str):
            continue
        if key == "cli_auth_credentials_store" and value in ("auto", "file"):
            continue
        if key == "model_provider" and value == "openai":
            continue
        if key == "projects" and isinstance(value, dict) and all(
            isinstance(item, dict) and set(item) == {"trust_level"} and item["trust_level"] in ("trusted", "untrusted")
            for item in value.values()
        ):
            continue
        raise _read_only()


def _verify_source(root: str, source: ExternalCodexRecord) -> None:
    cwd, rollout, home = source.cwd, source.rollout_path, source.source_home
    protected = state_dir(root).resolve()
    try:
        if (cwd is None or rollout is None or cwd.resolve(strict=True) != cwd or not cwd.is_dir()
                or cwd.is_relative_to(home) or home.is_relative_to(cwd) or cwd.is_relative_to(protected)
                or not rollout.is_relative_to(home / "sessions") or rollout.resolve(strict=True) != rollout
                or not rollout.name.endswith(f"-{source.native_id}.jsonl") or _source_stamp(home) != source.source_stamp):
            raise _read_only()
        for directory in rollout.parents:
            if directory == home:
                break
            _owner_path(directory, directory=True)
        _owner_path(rollout, directory=False)
        _safe_config(home)
    except (OSError, UnicodeError, ValueError) as error:
        if isinstance(error, ControlError):
            raise
        raise _read_only() from None


async def _launch_original(root: str, source: ExternalCodexRecord, private_home: Path, cwd: Path,
                           on_message: Callable, on_disconnect: Callable) -> CodexAppServer:
    """A separate stdio client on the exact native home, with a read-only tool profile."""
    _verify_source(root, source)
    _private_directory(private_home)
    # Keep synthetic fixtures out of the checkout even if TMPDIR points inside it.
    temp_root = Path(tempfile.gettempdir()).resolve()
    if temp_root.is_relative_to(cwd):
        raise _read_only()
    with tempfile.TemporaryDirectory(prefix="vorto-codex-read-", dir=temp_root) as folder:
        return await _launch_read_only(root, source, private_home, cwd, on_message, on_disconnect, Path(folder))


async def _launch_read_only(root: str, source: ExternalCodexRecord, private_home: Path, cwd: Path,
                            on_message: Callable, on_disconnect: Callable, probe: Path) -> CodexAppServer:
    home = source.source_home
    binary = await asyncio.to_thread(_select_binary, home)
    env = _personal_codex_env(home)
    env.update(HOME=str(private_home), CODEX_DISABLE_REMOTE_CONTROL="1")
    # HOME and the tool permissions are private to VortoOne. CODEX_HOME must
    # remain exactly the original path so Codex itself arbitrates its writer lock.
    argv = [binary, "app-server", "--stdio", "--strict-config",
            *_app_settings(cwd, private_home, home, False, denied=(state_dir(root).resolve(),), read_probe=probe)]
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=cwd, env=_env_for(binary, env), stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        limit=_LINE_LIMIT, start_new_session=True,
    )
    server = CodexAppServer(proc, cwd, on_message, on_disconnect)
    server._verified_runtime = home
    server._verified_rollout = source.rollout_path
    try:
        await server._initialize()
        if await native_account_scope(server._call, home) != source.account_scope:
            raise ControlError("account_changed", "本机 Codex 账号已变化")
        await server._prove_isolation(home, False, read_probe=probe)
        _verify_source(root, source)
        result = await server._call("thread/read", {"threadId": source.native_id, "includeTurns": False})
        item = result.get("thread", {}) if isinstance(result, dict) else {}
        if (not isinstance(item, dict) or item.get("id") != source.native_id or item.get("cwd") != str(cwd)
                or item.get("path") != str(source.rollout_path) or item.get("modelProvider") != "openai"):
            raise ControlError("session_lost", "原生线程或项目已变化")
        return server
    except BaseException:
        await server.close()
        raise


def _config(root: str, source: ExternalCodexRecord, session: _ExternalSession) -> SessionRunConfig:
    async def launch(cwd: Path, on_message: Callable, on_disconnect: Callable) -> CodexAppServer:
        return await _launch_original(root, source, session.directory / "home", cwd, on_message, on_disconnect)

    return SessionRunConfig(cwd=source.cwd, verify=lambda: _verify_source(root, source), open_native=launch,
                            native_namespace=session.key)


def control_mode(root: str, source: ExternalCodexRecord) -> str:
    session = _ExternalSession(root, source)
    if session.managed() and control(session).external_bound():
        return "controlled"
    if enabled():
        try:
            _verify_source(root, source)
        except ControlError:
            pass
        else:
            return "available"
    return "read-only"


def session_control(root: str, source: ExternalCodexRecord) -> tuple[SessionControl, SessionRunConfig]:
    session = _ExternalSession(root, source)
    if not session.managed():
        raise ControlError("external_offline", "此会话还没有 VortoOne 执行记录")
    return control(session), _config(root, source, session)


async def continue_session(root: str, source: ExternalCodexRecord, *, command_id: str,
                           expected_version: str | None = None, authorize: Callable) -> dict:
    authorize()
    session = _ExternalSession(root, source)

    def check_version():
        if (expected_version or source.source_version) != source.source_version:
            raise ControlError("source_changed", "原会话已变化，请刷新后重新确认")

    if not session.managed():
        check_version()
        _verify_source(root, source)
        initialize(session, controller="human", allow_agent=False, external=True)
    return await control(session).external_operation(
        "continue", command_id, source_version=expected_version or source.source_version, before_attach=check_version,
        authorize=authorize, config=_config(root, source, session),
    )


async def return_session(root: str, source: ExternalCodexRecord, *, command_id: str, authorize: Callable) -> dict:
    authorize()
    runtime, config = session_control(root, source)
    return await runtime.external_operation("return-to-codex", command_id, authorize=authorize, config=config)


async def prepare_disconnect(root: str, catalog: ExternalCodexCatalog, authorize: Callable) -> None:
    authorize()
    for path in _root_dir(root).glob("*/managed-control.sqlite3"):
        if path.is_symlink() or path.parent.is_symlink():
            raise ControlError("isolation_failed", "无法核对私人会话记录")
        with _database(None, location=path) as db:
            state = _read(db)
        if (state.get("externalOperation") or state["status"] not in {"idle", "offline"}
                or _process_may_be_alive(state["pid"])):
            raise ControlError("session_busy", "请先在会话中完成或核对归还 Codex")
