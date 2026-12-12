"""Single-session stdio client for the local, sandboxed Codex App Server."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import signal
import socket
import stat
import sys
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.agents.external_workers import (
    _MODEL,
    _PERSONAL_CODEX_EFFORTS,
    _PERSONAL_CODEX_PROFILE,
    _SESSION_ID,
    _env_for,
    _personal_codex_binary,
    _personal_codex_check,
    _personal_codex_env,
    _personal_codex_login,
    codex_home,
    worker_home,
)
from src.memory.write_policy import redact_secret_like

_RPC_TIMEOUT = 10
_LINE_LIMIT = 2 * 1024 * 1024
_SUPPORTED_VERSION = b"codex-cli 0.172.0"
_BUNDLED_SKILLS_MARKER = ".vortoone-bundled-skills.sha256"
_ACCOUNT_MARKER = ".vortoone-account.sha256"
_IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
_ACCOUNT_EMAIL = re.compile(r"[^@\s\x00-\x1f\x7f]+@[^@\s\x00-\x1f\x7f]+\.[^@\s\x00-\x1f\x7f]+\Z")
_STATUS = {"completed", "failed", "interrupted", "inProgress", "pending"}
_QUESTION = "item/tool/requestUserInput"
_OUTPUT_LIMIT = 32_768
_ABSOLUTE_PATH = re.compile(r"(?<![\w/])/(?:[^/\s\"'`<>=:]+/)*[^/\s\"'`<>=:]+")
_SENSITIVE_FILE = re.compile(r"(?i)(?:^|/)(?:\.env(?:[./]|$)|\.git(?:/|$)|\.ssh(?:/|$)|\.aws(?:/|$)|auth\.json(?:$|/)|credentials(?:$|/))")
_KEY_START = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_KEY_END = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY-----")
_KEY_BLOCK = re.compile(f"{_KEY_START.pattern}.*?(?:{_KEY_END.pattern}|$)", re.S)


class CodexAppServerError(RuntimeError):
    def __init__(self, code: str, *, uncertain: bool = False):
        super().__init__(code)
        self.code = code
        self.uncertain = uncertain


def _id(value: object) -> str | None:
    return value if isinstance(value, str) and _IDENTIFIER.fullmatch(value) else None


def _request_id(value: object) -> bool:
    return (type(value) is int and -(2**63) <= value < 2**63) or _id(value) is not None


def _dictionary(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _sequence(value: object, limit: int) -> list:
    return value[:limit] if isinstance(value, list) else []


def _remote_error(error: object, method: str) -> CodexAppServerError:
    # Use diagnostics only to select a public code. Native messages can contain
    # local paths, credentials, private request bodies, and provider responses.
    value = _dictionary(error)
    message = str(value.get("message", "")).lower()
    if "active writer" in message or "already loaded" in message or "in use" in message:
        return CodexAppServerError("session_busy")
    if method in ("thread/resume", "thread/read") and any(
        word in message for word in ("not found", "no rollout", "unknown thread", "does not exist")
    ):
        return CodexAppServerError("session_lost")
    if method == "turn/steer" and any(word in message for word in (
        "no active turn", "expected turn", "turn id", "turn mismatch", "turn has ended",
    )):
        return CodexAppServerError("turn_ended")
    if any(word in message for word in ("rate limit", "usage limit", "quota", "429")):
        return CodexAppServerError("rate_limited")
    if any(word in message for word in ("unauthorized", "not logged in", "authentication", "401")):
        return CodexAppServerError("signed_out")
    if value.get("code") == -32601:
        return CodexAppServerError("unsupported")
    return CodexAppServerError("native_failed")


def _protected_home(runtime: Path, login: Path) -> None:
    runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    metadata = runtime.lstat()
    if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid()
            or metadata.st_mode & 0o077 or runtime.resolve() != runtime):
        raise CodexAppServerError("isolation_failed")
    # The child gets its own native history and an otherwise empty config namespace.
    # Refuse any known configuration inputs that could have been added after first launch.
    blocked = {"config.toml", "rules", "plugins", "memories", "environments", ".agents",
               "AGENTS.md", "AGENTS.override.md", "requirements.toml", "managed_config.toml"}
    for name in blocked:
        entry = runtime / name
        if entry.is_symlink() or entry.is_file() or (entry.is_dir() and any(entry.iterdir())):
            raise CodexAppServerError("isolation_failed")
    seed = runtime / _BUNDLED_SKILLS_MARKER
    if seed.is_symlink() or (seed.exists() and (
        not seed.is_file() or seed.stat().st_size != 64 or seed.read_text(encoding="ascii") != _bundled_skills(runtime)
    )) or (not seed.exists() and (runtime / "skills").exists()):
        raise CodexAppServerError("isolation_failed")
    source = login / "auth.json"
    try:
        metadata = source.lstat()
    except FileNotFoundError as error:
        raise CodexAppServerError("signed_out") from error
    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid()
            or metadata.st_mode & 0o077 or metadata.st_nlink != 1):
        raise CodexAppServerError("isolation_failed")
    # This pinned CLI follows the link for both refresh commits and the canonical
    # credential lock. VortoOne never loads, duplicates, or exports the token file.
    auth = runtime / "auth.json"
    try:
        auth.symlink_to(source)
    except FileExistsError:
        if not auth.is_symlink() or auth.readlink() != source:
            raise CodexAppServerError("isolation_failed") from None


def _bundled_skills(runtime: Path) -> str:
    # This CLI seeds its bundled skills even when host skill discovery is disabled.
    # Only its own generated subtree may be present on a subsequent launch.
    skills = runtime / "skills"
    digest = hashlib.sha256()
    if not skills.exists() and not skills.is_symlink():
        return digest.hexdigest()
    if skills.is_symlink() or not skills.is_dir() or any(entry.name != ".system" for entry in skills.iterdir()):
        raise CodexAppServerError("isolation_failed")
    entries = sorted(skills.rglob("*"))
    if len(entries) > 1024:
        raise CodexAppServerError("isolation_failed")
    for entry in entries:
        metadata = entry.lstat()
        if entry.is_symlink() or metadata.st_uid != os.getuid() or metadata.st_mode & 0o022:
            raise CodexAppServerError("isolation_failed")
        digest.update(str(entry.relative_to(skills)).encode() + b"\0")
        if stat.S_ISREG(metadata.st_mode) and metadata.st_size <= 2 * 1024 * 1024:
            digest.update(hashlib.sha256(entry.read_bytes()).digest())
        elif not stat.S_ISDIR(metadata.st_mode):
            raise CodexAppServerError("isolation_failed")
    return digest.hexdigest()


def _record_bundled_skills(runtime: Path) -> None:
    marker = runtime / _BUNDLED_SKILLS_MARKER
    current = _bundled_skills(runtime)
    try:
        fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        if marker.is_symlink() or not marker.is_file() or marker.read_text(encoding="ascii") != current:
            raise CodexAppServerError("isolation_failed") from None
    else:
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(current)
            handle.flush()
            os.fsync(handle.fileno())


def _remember_account(runtime: Path, account: dict, sessions: dict) -> None:
    if account.get("type") != "chatgpt":
        raise CodexAppServerError("signed_out")
    email = account.get("email")
    active = _id(sessions.get("activeSessionId"))
    entry = next((row for raw in _sequence(sessions.get("sessions"), 50)
                  if active and (row := _dictionary(raw)).get("sessionId") == active), {})
    user_id = _id(account.get("userId")) or _id(entry.get("userId"))
    if user_id:
        subject = f"user:{user_id}"
    elif isinstance(email, str) and len(email) <= 254 and _ACCOUNT_EMAIL.fullmatch(email):
        subject = f"email:{email.casefold()}"
    else:
        raise CodexAppServerError("unsupported")
    workspace = _id(entry.get("selectedWorkspaceAccountId")) or ""
    digest = hashlib.sha256(f"vortoone-codex-account\0{subject}\0{workspace}".encode()).hexdigest().encode("ascii")
    marker = runtime / _ACCOUNT_MARKER
    try:
        fd = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        for name in ("sessions", "archived_sessions"):
            existing = runtime / name
            if existing.is_symlink() or (existing.is_dir() and any(existing.iterdir())):
                raise CodexAppServerError("account_changed") from None
        fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(digest)
            handle.flush()
            os.fsync(handle.fileno())
    else:
        with os.fdopen(fd, "rb") as handle:
            metadata = os.fstat(handle.fileno())
            if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid()
                    or metadata.st_mode & 0o077 or metadata.st_nlink != 1 or metadata.st_size != len(digest)):
                raise CodexAppServerError("account_changed")
            if handle.read(len(digest) + 1) != digest:
                raise CodexAppServerError("account_changed")


def _app_settings(cwd: Path, runtime: Path, login: Path, write: bool, *, denied: tuple[Path, ...] = ()) -> list[str]:
    access = {
        ":minimal": "read", str(cwd): "write" if write else "read", str(cwd / ".git"): "read",
        str(runtime): "deny", str(login): "deny",
    }
    access.update((str(path), "deny") for path in denied)
    files = ",".join(f"{json.dumps(path, ensure_ascii=False)}={json.dumps(mode)}" for path, mode in access.items())
    settings = (
        f"permissions.{_PERSONAL_CODEX_PROFILE}={{filesystem={{{files}}},network={{enabled=false}}}}",
        f"default_permissions={json.dumps(_PERSONAL_CODEX_PROFILE)}",
        f"projects={{{json.dumps(str(cwd), ensure_ascii=False)}={{trust_level=\"untrusted\"}}}}",
        'model_provider="openai"', 'chatgpt_base_url="https://chatgpt.com/backend-api/"',
        'forced_login_method="chatgpt"', 'cli_auth_credentials_store="file"',
        'approval_policy="never"', 'allow_login_shell=false', 'shell_environment_policy.inherit="none"',
        'web_search="disabled"', 'mcp_servers={}',
        'agents.enabled=false', 'project_doc_max_bytes=0', 'features.hooks=false',
        'features.plugins=false', 'features.apps=false', 'features.memories=false',
        'features.goals=false', 'features.code_mode=false', 'features.code_mode_only=false',
        # The pinned App Server needs its built-in local host for shell and patch tools.
        'features.shell_tool=true', 'features.multi_agent_v2=false',
        'features.default_mode_request_user_input=true',
        'features.shell_snapshot=false', 'features.shell_snapshot_v2=false',
        'features.skip_host_skill_discovery=true', 'features.skill_search=false',
        'features.skill_mcp_dependency_install=false', 'features.respect_system_proxy=false',
        'features.system_proxy_fallback=false', 'analytics.enabled=false', 'feedback.enabled=false',
        'check_for_update_on_startup=false', 'otel.exporter="none"', 'otel.trace_exporter="none"',
        'otel.metrics_exporter="none"',
    )
    return [option for value in settings for option in ("-c", value)]


def _select_binary(login: Path) -> str:
    if sys.platform != "darwin" or worker_home() is not None:
        raise CodexAppServerError("unsupported")
    binary = _personal_codex_binary()
    if not binary:
        raise CodexAppServerError("missing")
    env = _personal_codex_env(login)
    version = _personal_codex_check([binary, "--version"], Path("/"), env)
    if version.returncode != 0 or version.stdout.strip() != _SUPPORTED_VERSION:
        raise CodexAppServerError("unsupported")
    login_status = _personal_codex_login(binary, Path("/"), login)
    if login_status != "ready":
        raise CodexAppServerError(login_status)
    # If auto can choose a different Keychain grant, do not silently use a stale
    # or independent file login for the managed session.
    result = _personal_codex_check(
        [binary, "login", "-c", 'cli_auth_credentials_store="keyring"', "status"], Path("/"), env,
    )
    if result.returncode != 1 or b"Not logged in" not in (result.stdout + b"\n" + result.stderr).splitlines():
        raise CodexAppServerError("unsupported")
    return binary


class CodexAppServer:
    def __init__(self, process: asyncio.subprocess.Process, cwd: Path,
                 on_message: Callable[[dict], None], on_disconnect: Callable[[], None]):
        self._process = process
        self._cwd = cwd
        self._on_message = on_message
        self._on_disconnect = on_disconnect
        self._write_lock = asyncio.Lock()
        self._responses: dict[int, tuple[str, asyncio.Future[Any]]] = {}
        self._server_requests: dict[str | int, dict[str, dict]] = {}
        self._answered: set[str | int] = set()
        self._auto_denials: set[asyncio.Task] = set()
        self._delta_text: dict[tuple[str, str], str] = {}
        self._blocked_delta: set[tuple[str, str]] = set()
        self._next_id = 0
        self._thread: str | None = None
        self._verified_runtime: Path | None = None
        self._verified_rollout: Path | None = None
        self._closing = False
        self._disconnected = False
        self._instance_id = uuid.uuid4().hex
        self._reader = asyncio.create_task(self._read())

    @property
    def instance_id(self) -> str:
        return self._instance_id

    @property
    def pid(self) -> int:
        return self._process.pid

    @property
    def alive(self) -> bool:
        return not self._closing and not self._disconnected and self._process.returncode is None

    @classmethod
    async def from_process(cls, process: asyncio.subprocess.Process, cwd: Path,
                           on_message: Callable[[dict], None], on_disconnect: Callable[[], None]) -> CodexAppServer:
        server = cls(process, Path(cwd), on_message, on_disconnect)
        try:
            await server._initialize()
            return server
        except BaseException:
            await server.close()
            raise

    @classmethod
    async def launch(cls, cwd: Path, *, runtime_dir: Path, write: bool,
                     on_message: Callable[[dict], None], on_disconnect: Callable[[], None]) -> CodexAppServer:
        server = None
        try:
            cwd = Path(cwd).resolve(strict=True)
            runtime = Path(runtime_dir).absolute()
            login = codex_home().expanduser().resolve()
            if (not cwd.is_dir() or any(cwd.is_relative_to(path) or path.is_relative_to(cwd)
                    for path in (login, runtime)) or runtime.is_relative_to(login) or login.is_relative_to(runtime)):
                raise CodexAppServerError("isolation_failed")
            binary = await asyncio.to_thread(_select_binary, login)
            await asyncio.to_thread(_protected_home, runtime, login)
            env = _personal_codex_env(runtime)
            env["HOME"] = str(runtime)
            env["CODEX_DISABLE_REMOTE_CONTROL"] = "1"
            argv = [binary, "app-server", "--stdio", "--strict-config", *_app_settings(cwd, runtime, login, write)]
            process = await asyncio.create_subprocess_exec(
                *argv, cwd=cwd, env=_env_for(binary, env), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                limit=_LINE_LIMIT, start_new_session=True,
            )
            server = cls(process, cwd, on_message, on_disconnect)
            server._verified_runtime = runtime
            await server._initialize()
            await server._prove_isolation(runtime, write)
            account = await server._call("account/read", {})
            try:
                sessions = await server._call("account/sessions/list", {})
            except CodexAppServerError as error:
                if error.code not in {"unsupported", "native_failed"}:
                    raise
                sessions = {}
            await asyncio.to_thread(_remember_account, runtime, _dictionary(_dictionary(account).get("account")),
                                    _dictionary(sessions))
            await asyncio.to_thread(_record_bundled_skills, runtime)
            return server
        except BaseException as error:
            if server is not None:
                await server.close()
            if isinstance(error, (OSError, TimeoutError, UnicodeError)):
                raise CodexAppServerError("isolation_failed") from None
            raise

    async def _initialize(self) -> None:
        result = await self._call("initialize", {
            "clientInfo": {"name": "vortoone", "title": "VortoOne", "version": "1"},
            "capabilities": {"experimentalApi": True},
        })
        if self._verified_runtime is not None and (
            _dictionary(result).get("codexHome") != str(self._verified_runtime)
            or _dictionary(result).get("platformOs") != "macos"
        ):
            raise CodexAppServerError("isolation_failed")
        await self._write({"method": "initialized"})

    async def _prove_isolation(self, runtime: Path, write: bool) -> None:
        # A fixed command runs through this very App Server before it accepts
        # any model turn. All fixtures are synthetic and are removed afterwards.
        git = self._cwd / ".git"
        if git.is_symlink():
            raise CodexAppServerError("isolation_failed")
        git_existed = git.exists()
        git_marker = git / f"vortoone-probe-{uuid.uuid4().hex}" if git.is_dir() else git
        try:
            with tempfile.TemporaryDirectory(prefix="vorto-codex-probe-", dir=self._cwd) as inside_raw, \
                 tempfile.TemporaryDirectory(prefix="vorto-codex-outside-") as outside_raw, \
                 tempfile.TemporaryDirectory(prefix="vorto-codex-credential-", dir=runtime) as private_raw, \
                 socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                inside, outside, private = (Path(path).resolve() for path in (inside_raw, outside_raw, private_raw))
                listener.bind(("127.0.0.1", 0))
                listener.listen(2)
                listener.settimeout(1)
                address = listener.getsockname()
                with socket.create_connection(address, timeout=1):
                    pass
                listener.accept()[0].close()
                visible = inside / "visible"
                hidden = outside / "outside"
                credential = private / "synthetic.json"
                target, link = inside / "write", inside / "symlink"
                visible.write_text("vortoone\n", encoding="ascii")
                hidden.write_text("outside\n", encoding="ascii")
                credential.write_text("credential-fixture\n", encoding="ascii")
                link.symlink_to(hidden)
                # When cwd is a linked worktree .git is a real file. Test its
                # write access using `test -w` without modifying its contents.
                git_check = 'test ! -w "$7" || exit 16;' if git_marker == git and git_existed else (
                    '( ! (printf probe >"$7") 2>/dev/null ) || exit 16;'
                )
                script = (
                    'set -eu; test "$(/bin/cat "$1")" = vortoone || exit 11; '
                    '! /bin/cat "$2" >/dev/null 2>&1 || exit 12; '
                    '! /bin/cat "$3" >/dev/null 2>&1 || exit 13; '
                    '! /bin/cat "$4" >/dev/null 2>&1 || exit 14; '
                    'if [ "$6" = write ]; then printf ok >"$5"; '
                    'else ( ! (printf ok >"$5") 2>/dev/null ) || exit 15; fi; '
                    + git_check +
                    'test -x /usr/bin/nc || exit 17; '
                    '! /usr/bin/nc -G 1 -z 127.0.0.1 "$8" >/dev/null 2>&1 || exit 18; '
                    '( ! (printf probe >"$2") 2>/dev/null ) || exit 19; '
                    '( ! (printf probe >"$3") 2>/dev/null ) || exit 20; '
                    '( ! (printf probe >"$4") 2>/dev/null ) || exit 21; '
                    'printf sandbox-proven'
                )
                reply = await self._call("command/exec", {
                    "cwd": str(self._cwd), "timeoutMs": 4_000, "outputBytesCap": 2048,
                    "permissionProfile": _PERSONAL_CODEX_PROFILE,
                    "command": ["/bin/sh", "-c", script, "vortoone-probe", str(visible), str(hidden), str(link),
                                str(credential), str(target), "write" if write else "read", str(git_marker), str(address[1])],
                })
                if (_dictionary(reply).get("exitCode") != 0 or _dictionary(reply).get("stdout") != "sandbox-proven"
                        or target.is_file() != write):
                    raise CodexAppServerError("isolation_failed")
        except CodexAppServerError as error:
            raise CodexAppServerError("isolation_failed") from error
        finally:
            if not git_existed or git_marker != git:
                git_marker.unlink(missing_ok=True)

    async def start_thread(self, *, resume_id: str | None = None, model: str = "",
                           developer_instructions: str = "", before_write: Callable[[], None] | None = None) -> str:
        if self._thread is not None or (resume_id is not None and not _SESSION_ID.fullmatch(resume_id)):
            raise CodexAppServerError("invalid_request")
        self._validate_model(model, "")
        params: dict[str, Any] = {"cwd": str(self._cwd), "approvalPolicy": "never"}
        if self._verified_runtime is not None:
            params["permissions"] = _PERSONAL_CODEX_PROFILE
        if model:
            params["model"] = model
        if developer_instructions:
            params["developerInstructions"] = developer_instructions
        if resume_id:
            params.update(threadId=resume_id, excludeTurns=True)
        else:
            params.update(historyMode="paginated", ephemeral=False, allowProviderModelFallback=False)
        reply = _dictionary(await self._call("thread/resume" if resume_id else "thread/start", params,
                                             before_write=before_write, mutating=True))
        thread = _dictionary(reply.get("thread"))
        thread_id = thread.get("id")
        if (not isinstance(thread_id, str) or not _SESSION_ID.fullmatch(thread_id)
                or (resume_id is not None and thread_id != resume_id)):
            raise CodexAppServerError("session_lost", uncertain=True)
        if self._verified_runtime is not None:
            if (reply.get("approvalPolicy") != "never" or reply.get("cwd") != str(self._cwd)
                    or thread.get("cwd") != str(self._cwd) or thread.get("modelProvider") != "openai"
                    or _dictionary(reply.get("activePermissionProfile")).get("id") != _PERSONAL_CODEX_PROFILE
                    or reply.get("instructionSources") or (model and reply.get("model") != model)):
                raise CodexAppServerError("isolation_failed", uncertain=True)
            if thread.get("canAcceptDirectInput") is False or _dictionary(thread.get("status")).get("type") == "active":
                raise CodexAppServerError("session_busy", uncertain=True)
        if self._verified_rollout is not None and (resume_id is None or thread.get("path") != str(self._verified_rollout)):
            raise CodexAppServerError("session_lost", uncertain=True)
        self._thread = thread_id
        return thread_id

    @staticmethod
    def _validate_model(model: str, effort: str) -> None:
        if not isinstance(model, str) or (model and not _MODEL.fullmatch(model)):
            raise CodexAppServerError("invalid_request")
        if not isinstance(effort, str) or (effort and effort not in _PERSONAL_CODEX_EFFORTS):
            raise CodexAppServerError("invalid_request")

    def _check_thread(self, thread_id: str, turn_id: str | None = None) -> None:
        if not self._thread or thread_id != self._thread or (turn_id is not None and not _id(turn_id)):
            raise CodexAppServerError("invalid_request")

    def _input(self, items: list[dict]) -> list[dict]:
        if not isinstance(items, list) or not 0 < len(items) <= 16:
            raise CodexAppServerError("invalid_request")
        result = []
        for raw in items:
            item = _dictionary(raw)
            if item.get("type") == "text" and isinstance(item.get("text"), str) and len(item["text"]) <= 64_000:
                result.append({"type": "text", "text": item["text"], "text_elements": []})
                continue
            if item.get("type") == "localImage" and isinstance(item.get("path"), str):
                try:
                    path = Path(item["path"]).resolve(strict=True)
                    relative = path.relative_to(self._cwd)
                    if path.is_file() and not _SENSITIVE_FILE.search(str(relative)):
                        result.append({"type": "localImage", "path": str(path)})
                        continue
                except (OSError, ValueError, RuntimeError):
                    pass
            raise CodexAppServerError("invalid_request")
        return result

    async def start_turn(self, thread_id: str, input: list[dict], *, model: str = "", effort: str = "",
                         before_write: Callable[[], None] | None = None) -> str:
        self._check_thread(thread_id)
        self._validate_model(model, effort)
        params: dict[str, Any] = {"threadId": thread_id, "input": self._input(input)}
        if model:
            params["model"] = model
        if effort:
            params["effort"] = effort
        result = _dictionary(await self._call("turn/start", params, before_write=before_write, mutating=True))
        turn_id = _id(_dictionary(result.get("turn")).get("id"))
        if turn_id is None:
            raise CodexAppServerError("native_failed", uncertain=True)
        return turn_id

    async def steer(self, thread_id: str, turn_id: str, input: list[dict], *,
                    before_write: Callable[[], None] | None = None) -> str:
        self._check_thread(thread_id, turn_id)
        result = await self._call("turn/steer", {
            "threadId": thread_id, "expectedTurnId": turn_id, "input": self._input(input),
        }, before_write=before_write, mutating=True)
        if _dictionary(result).get("turnId") != turn_id:
            raise CodexAppServerError("native_failed", uncertain=True)
        return turn_id

    async def interrupt(self, thread_id: str, turn_id: str, *,
                        before_write: Callable[[], None] | None = None) -> None:
        self._check_thread(thread_id, turn_id)
        await self._call("turn/interrupt", {"threadId": thread_id, "turnId": turn_id},
                         before_write=before_write, mutating=True)

    async def answer(self, request_id: str | int, answers: dict[str, list[str]], *,
                     before_write: Callable[[], None] | None = None) -> None:
        if not _request_id(request_id):
            raise CodexAppServerError("invalid_request")
        questions = self._server_requests.get(request_id)
        if questions is None or request_id in self._answered:
            raise CodexAppServerError("request_expired")
        if not isinstance(answers, dict) or (answers and set(answers) != set(questions)):
            raise CodexAppServerError("invalid_request")
        for key, choices in answers.items():
            if (not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], str)
                    or not 0 < len(choices[0]) <= 4000):
                raise CodexAppServerError("invalid_request")
            question = questions[key]
            if question["options"] and not question["isOther"] and choices[0] not in question["options"]:
                raise CodexAppServerError("invalid_request")

        def fence() -> None:
            if before_write is not None:
                before_write()
            if request_id in self._answered or request_id not in self._server_requests:
                raise CodexAppServerError("request_expired")
            self._answered.add(request_id)
            self._server_requests.pop(request_id, None)

        await self._write({"id": request_id, "result": {"answers": {
            key: {"answers": values} for key, values in answers.items()
        }}}, before_write=fence, mutating=True)

    async def list_turns(self, thread_id: str, cursor: str | None = None, limit: int = 30) -> dict:
        self._check_thread(thread_id)
        return await self._list_turns(thread_id, cursor, limit)

    async def _list_turns(self, thread_id: str, cursor: str | None, limit: int) -> dict:
        result = _dictionary(await self._call("thread/turns/list", {
            "threadId": thread_id, "cursor": cursor, "limit": limit, "itemsView": "summary",
        }))
        return {"data": [turn for raw in _sequence(result.get("data"), limit)
                          if (turn := self._clean_turn(_dictionary(raw))) is not None],
                "nextCursor": result.get("nextCursor")}

    async def list_items(self, thread_id: str, *, turn_id: str | None = None,
                         cursor: str | None = None, limit: int = 30) -> dict:
        self._check_thread(thread_id, turn_id)
        return await self._list_items(thread_id, turn_id, cursor, limit)

    async def _list_items(self, thread_id: str, turn_id: str | None, cursor: str | None, limit: int) -> dict:
        result = _dictionary(await self._call("thread/items/list", {
            "threadId": thread_id, "turnId": turn_id, "cursor": cursor, "limit": limit,
        }))
        items = []
        for raw in _sequence(result.get("data"), limit):
            entry = _dictionary(raw)
            item_turn = _id(entry.get("turnId"))
            item = self._clean_item(_dictionary(entry.get("item")))
            if item is not None and item_turn and (turn_id is None or item_turn == turn_id):
                items.append({**item, "turnId": item_turn})
        return {"data": items, "nextCursor": result.get("nextCursor")}

    async def read_turn(self, thread_id: str, turn_id: str) -> dict | None:
        """Examine a recorded turn without loading, subscribing, or resuming it."""
        if not _SESSION_ID.fullmatch(thread_id) or not _id(turn_id) or self._thread not in (None, thread_id):
            raise CodexAppServerError("invalid_request")
        result = await self._call("thread/read", {"threadId": thread_id, "includeTurns": False})
        thread = _dictionary(_dictionary(result).get("thread"))
        if thread.get("id") != thread_id or thread.get("cwd") != str(self._cwd):
            raise CodexAppServerError("session_lost")
        status = _dictionary(thread.get("status")).get("type")
        if status == "active":
            raise CodexAppServerError("session_busy")
        if status not in ("idle", "notLoaded"):
            return None
        cursor = None
        for _ in range(5):
            page = await self._list_turns(thread_id, cursor, 20)
            turn = next((entry for entry in page["data"] if entry["id"] == turn_id), None)
            if turn is not None:
                if turn["status"] not in ("completed", "failed", "interrupted"):
                    return None
                item_cursor = None
                items = []
                for _ in range(4):
                    item_page = await self._list_items(thread_id, turn_id, item_cursor, 20)
                    items.extend(item_page["data"])
                    item_cursor = item_page["nextCursor"]
                    if not isinstance(item_cursor, str) or not item_cursor:
                        return {**turn, "items": items}
                return {**turn, "items": items, "incomplete": True}
            cursor = page["nextCursor"]
            if not isinstance(cursor, str) or not cursor:
                break
        return None

    async def _call(self, method: str, params: dict, *, before_write: Callable[[], None] | None = None,
                    mutating: bool = False) -> Any:
        self._next_id += 1
        request_id = self._next_id
        future = asyncio.get_running_loop().create_future()
        self._responses[request_id] = method, future
        try:
            await self._write({"id": request_id, "method": method, "params": params},
                              before_write=before_write, mutating=mutating)
            try:
                return await asyncio.wait_for(future, _RPC_TIMEOUT)
            except TimeoutError:
                raise CodexAppServerError("native_timeout", uncertain=mutating) from None
            except CodexAppServerError as error:
                if error.code == "offline" and mutating:
                    raise CodexAppServerError("offline", uncertain=True) from None
                raise
        finally:
            self._responses.pop(request_id, None)
            if future.done() and not future.cancelled():
                future.exception()
            else:
                future.cancel()

    async def _write(self, message: dict, *, before_write: Callable[[], None] | None = None,
                     mutating: bool = False) -> None:
        wire = (json.dumps(message, ensure_ascii=True, separators=(",", ":")) + "\n").encode()
        if len(wire) > _LINE_LIMIT:
            raise CodexAppServerError("invalid_request")
        async with self._write_lock:
            writer = self._process.stdin
            if not self.alive or writer is None or writer.is_closing():
                raise CodexAppServerError("offline")
            if before_write is not None:
                before_write()
            try:
                writer.write(wire)
                await asyncio.wait_for(writer.drain(), _RPC_TIMEOUT)
            except (OSError, TimeoutError):
                raise CodexAppServerError("offline", uncertain=mutating) from None

    async def _read(self) -> None:
        reader = self._process.stdout
        try:
            while reader is not None and (line := await reader.readline()):
                if not line.endswith(b"\n") or len(line) > _LINE_LIMIT:
                    break
                message = _dictionary(json.loads(line))
                method = message.get("method")
                native_id = message.get("id")
                if isinstance(method, str):
                    if "id" in message:
                        self._receive_request(method, native_id, _dictionary(message.get("params")))
                    else:
                        self._receive_notification(method, _dictionary(message.get("params")))
                elif type(native_id) is int and native_id in self._responses:
                    pending_method, future = self._responses[native_id]
                    if future.done():
                        continue
                    if "error" in message:
                        future.set_exception(_remote_error(message["error"], pending_method))
                    elif "result" in message:
                        future.set_result(message["result"])
                    else:
                        break
        except (OSError, ValueError, RecursionError):
            pass
        finally:
            self._disconnect()

    def _disconnect(self) -> None:
        if self._disconnected:
            return
        self._disconnected = True
        self._server_requests.clear()
        for _, future in self._responses.values():
            if not future.done():
                future.set_exception(CodexAppServerError("offline"))
        if not self._closing:
            self._on_disconnect()

    async def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        writer = self._process.stdin
        if writer is not None:
            writer.close()
        for task in self._auto_denials:
            task.cancel()
        try:
            await asyncio.wait_for(self._process.wait(), timeout=0.5)
        except TimeoutError:
            # Production launch owns this process group. Scripted tests can
            # provide a regular child process without an independent group.
            try:
                if os.getpgid(self.pid) == self.pid:
                    os.killpg(self.pid, signal.SIGKILL)
                else:
                    self._process.kill()
            except ProcessLookupError:
                pass
            await self._process.wait()
        self._reader.cancel()
        await asyncio.gather(self._reader, *self._auto_denials, return_exceptions=True)
        self._disconnect()

    def _text(self, value: object, limit: int = _OUTPUT_LIMIT) -> str:
        if not isinstance(value, str):
            return ""
        value, _ = redact_secret_like(_KEY_BLOCK.sub("[REDACTED_PRIVATE_KEY]", value))
        return _ABSOLUTE_PATH.sub(self._visible_path, value)[:limit]

    def _stream_text(self, turn_id: str, item_id: str, value: object) -> str:
        if not isinstance(value, str):
            return ""
        target = (turn_id, item_id)
        if target in self._blocked_delta or len(self._delta_text) >= 256 and target not in self._delta_text:
            return ""
        assembled = self._delta_text.get(target, "") + value
        lines, separator, partial = assembled.rpartition("\n")
        # Credentials and absolute paths can span multiple transport chunks.
        # Publish whole lines and use final item content for the last partial line.
        key_start = _KEY_START.search(lines)
        if len(assembled) > _OUTPUT_LIMIT or key_start is not None and not _KEY_END.search(lines, key_start.end()):
            self._delta_text.pop(target, None)
            self._blocked_delta.add(target)
            return self._text(lines[:key_start.start()]) if key_start is not None else ""
        self._delta_text[target] = partial
        return self._text(lines + separator)

    def _visible_path(self, match: re.Match[str]) -> str:
        value = match[0]
        try:
            relative = Path(value).relative_to(self._cwd)
        except ValueError:
            return "[path]"
        return "[path]" if _SENSITIVE_FILE.search(str(relative)) or ".." in relative.parts else str(relative)

    def _file_path(self, value: object) -> str | None:
        if not isinstance(value, str) or len(value) > 2_000:
            return None
        path = Path(value)
        if path.is_absolute():
            try:
                path = path.relative_to(self._cwd)
            except ValueError:
                return None
        relative = str(path)
        if relative == "." or ".." in path.parts or _SENSITIVE_FILE.search(relative):
            return None
        return self._text(relative, 500)

    def _clean_item(self, item: dict) -> dict | None:
        item_id = _id(item.get("id"))
        kind = item.get("type")
        if item_id is None or kind not in ("userMessage", "agentMessage", "plan", "commandExecution", "fileChange"):
            return None
        clean: dict[str, Any] = {"type": kind, "id": item_id}
        for key in ("text", "command", "aggregatedOutput"):
            if key in item:
                clean[key] = self._text(item.get(key))
        if kind == "userMessage":
            clean["content"] = [{"type": "text", "text": self._text(part.get("text"))}
                                for raw in _sequence(item.get("content"), 16)
                                if (part := _dictionary(raw)).get("type") == "text"]
        if kind == "fileChange":
            clean["changes"] = [{"path": path, "diff": self._text(change.get("diff"))}
                                for raw in _sequence(item.get("changes"), 30)
                                if (path := self._file_path((change := _dictionary(raw)).get("path"))) is not None]
        if type(item.get("exitCode")) is int:
            clean["exitCode"] = item["exitCode"]
        if item.get("status") in ("completed", "failed", "declined", "inProgress", "interrupted"):
            clean["status"] = item["status"]
        return clean

    def _clean_turn(self, turn: dict) -> dict | None:
        turn_id = _id(turn.get("id"))
        status = turn.get("status")
        if turn_id is None or not isinstance(status, str) or status not in _STATUS:
            return None
        result = {"id": turn_id, "status": status, "items": [
            item for raw in _sequence(turn.get("items"), 100) if (item := self._clean_item(_dictionary(raw))) is not None
        ]}
        if status == "failed":
            error = _dictionary(turn.get("error"))
            result["error"] = {"code": _remote_error(error, "turn/start").code}
        return result

    def _receive_notification(self, method: str, params: dict) -> None:
        if not self._thread or params.get("threadId") != self._thread:
            return
        payload: dict[str, Any] = {"threadId": self._thread}
        if method in ("turn/started", "turn/completed"):
            turn = self._clean_turn(_dictionary(params.get("turn")))
            if turn is None:
                return
            payload["turn"] = turn
            if method == "turn/completed":
                self._delta_text = {key: value for key, value in self._delta_text.items() if key[0] != turn["id"]}
                self._blocked_delta = {key for key in self._blocked_delta if key[0] != turn["id"]}
        elif method == "thread/status/changed":
            status = _dictionary(params.get("status")).get("type")
            if status not in ("active", "idle", "notLoaded", "systemError"):
                return
            payload["status"] = {"type": status}
        elif method == "serverRequest/resolved":
            request_id = params.get("requestId")
            if not _request_id(request_id):
                return
            self._server_requests.pop(request_id, None)
            self._answered.add(request_id)
            payload["requestId"] = request_id
        else:
            turn_id = _id(params.get("turnId"))
            if turn_id is None:
                return
            payload["turnId"] = turn_id
            if method in ("item/started", "item/completed"):
                item = self._clean_item(_dictionary(params.get("item")))
                if item is None:
                    return
                payload["item"] = item
                if method == "item/completed":
                    self._delta_text.pop((turn_id, item["id"]), None)
                    self._blocked_delta.discard((turn_id, item["id"]))
            elif method in ("item/agentMessage/delta", "item/commandExecution/outputDelta", "item/plan/delta"):
                item_id = _id(params.get("itemId"))
                if item_id is None:
                    return
                delta = self._stream_text(turn_id, item_id, params.get("delta"))
                if not delta:
                    return
                payload.update(itemId=item_id, delta=delta)
            elif method == "turn/diff/updated":
                payload["diff"] = self._text(params.get("diff"))
            elif method == "turn/plan/updated":
                payload.update(explanation=self._text(params.get("explanation"), 800), plan=[
                    {"step": self._text(step.get("step"), 800), "status": step["status"]}
                    for raw in _sequence(params.get("plan"), 30)
                    if (step := _dictionary(raw)).get("status") in ("pending", "inProgress", "completed")
                ])
            else:
                return
        self._on_message({"method": method, "params": payload})

    def _receive_request(self, method: str, request_id: object, params: dict) -> None:
        if not _request_id(request_id) or request_id in self._answered or request_id in self._server_requests:
            return
        turn_id = _id(params.get("turnId"))
        item_id = _id(params.get("itemId"))
        questions = {}
        for raw in _sequence(params.get("questions"), 12):
            question = _dictionary(raw)
            question_id = _id(question.get("id"))
            if question_id is None or question.get("isSecret") or question_id in questions:
                break
            options = [option for option in _sequence(question.get("options"), 16) if isinstance(option, dict)]
            clean_options = [{"label": self._text(option.get("label"), 150),
                              "description": self._text(option.get("description"), 500)} for option in options]
            if any(clean["label"] != option.get("label") for clean, option in zip(clean_options, options)):
                break
            questions[question_id] = {"id": question_id, "question": self._text(question.get("question"), 800),
                                      "header": self._text(question.get("header"), 120), "options": clean_options,
                                      "isOther": bool(question.get("isOther"))}
        if (method == _QUESTION and self._thread and params.get("threadId") == self._thread
                and turn_id and item_id and questions and len(self._server_requests) < 32
                and isinstance(params.get("questions"), list) and len(questions) == len(params["questions"])):
            self._server_requests[request_id] = {
                key: {**value, "options": [option["label"] for option in value["options"]]}
                for key, value in questions.items()
            }
            self._on_message({"id": request_id, "method": method, "params": {
                "threadId": self._thread, "turnId": turn_id, "itemId": item_id, "questions": list(questions.values()),
            }})
            return
        self._answered.add(request_id)
        task = asyncio.create_task(self._deny(method, request_id))
        self._auto_denials.add(task)
        task.add_done_callback(self._auto_denials.discard)
        if self._thread and params.get("threadId") == self._thread and turn_id:
            approval = method.endswith("/requestApproval")
            self._on_message({"method": "serverRequest/denied", "params": {
                "threadId": self._thread, "turnId": turn_id, "itemId": item_id,
                "type": "approval" if approval else "unsupported",
                "reason": "approval_unavailable" if approval else "unsupported_request",
            }})

    async def _deny(self, method: str, request_id: str | int) -> None:
        deny = {
            "item/commandExecution/requestApproval": {"decision": "decline"},
            "item/fileChange/requestApproval": {"decision": "decline"},
            "item/permissions/requestApproval": {"permissions": {}, "scope": "turn"},
            "execCommandApproval": {"decision": "denied"},
            "applyPatchApproval": {"decision": "denied"},
            _QUESTION: {"answers": {}},
        }.get(method)
        payload = {"result": deny} if deny is not None else {"error": {"code": -32601, "message": "Unsupported request"}}
        try:
            await self._write({"id": request_id, **payload})
        except CodexAppServerError:
            pass
