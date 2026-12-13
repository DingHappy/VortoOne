"""Private native history for one channel Work. The caller owns the chain lease."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from itertools import combinations
from pathlib import Path
import re
import stat
import subprocess
import sys

from src.agents import codex_app_server as server, external_workers as workers


def _digest(*fields) -> str:
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def _stamp(path: Path, *, private=False) -> tuple:
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or path.resolve(strict=True) != path
            or (private and (info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode & 0o077))):
        raise ValueError
    return (str(path), info.st_dev, info.st_ino, info.st_uid, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _directory(path: Path, *, private=False) -> None:
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & (0o077 if private else 0o022)
            or path.resolve(strict=True) != path):
        raise ValueError


def prepare_runtime(runtime: Path, cwd: Path) -> str:
    """Check the selected exec binary and login without loading a credential into VortoOne."""
    try:
        if sys.platform != "darwin" or workers.worker_home() is not None:
            raise ValueError
        login = workers.codex_home().expanduser().resolve(strict=True)
        checkout = cwd.resolve(strict=True)
        roots = (runtime, login, checkout)
        if (runtime.resolve() != runtime or not checkout.is_dir() or not login.is_dir()
                or any(a.is_relative_to(b) or b.is_relative_to(a) for a, b in combinations(roots, 2))):
            raise ValueError
        binary = workers._personal_codex_exec_binary()
        if not binary or not Path(binary).is_absolute():
            raise ValueError
        source = login / "auth.json"

        def identity():
            return _stamp(source, private=True), _stamp(Path(binary).resolve(strict=True))

        before = identity()
        for name in ("sessions", "archived_sessions"):
            path = runtime / name
            if path.is_symlink() or path.exists():
                _directory(path)
        status, version = workers._personal_codex_login_info(binary, Path("/"), login)
        if status != "ready" or not version:
            raise ValueError
        # The runtime uses file storage. An independent Keychain grant would make auto ambiguous.
        result = workers._personal_codex_check(
            [binary, "login", "-c", 'cli_auth_credentials_store="keyring"', "status"],
            Path("/"), workers._personal_codex_env(login))
        lines = (result.stdout + b"\n" + result.stderr).splitlines()
        # macOS may have no default keychain for an isolated account home.
        # A locked, inaccessible or ambiguous keychain is not an absent one.
        absent = (b"Error checking login status: failed to load CLI auth from keyring: "
                  b"Platform secure storage failure: A default keychain could not be found.")
        if result.returncode != 1 or not (b"Not logged in" in lines or any(line.startswith(absent) for line in lines)):
            raise ValueError
        file_login = workers._personal_codex_check(
            [binary, "login", "-c", 'cli_auth_credentials_store="file"', "status"],
            Path("/"), workers._personal_codex_env(login))
        if (file_login.returncode or b"Logged in using ChatGPT" not in
                (file_login.stdout + b"\n" + file_login.stderr).splitlines() or before != identity()):
            raise ValueError
        server._protected_home(runtime, login)
        return version + ":" + _digest("work-login-v1", binary, version, before)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        raise ValueError("无法核对频道 Codex 的隔离目录、版本或登录身份") from None


def _rollout(runtime: Path, thread_id: str) -> tuple:
    if not isinstance(thread_id, str) or not workers._SESSION_ID.fullmatch(thread_id):
        raise ValueError
    _directory(runtime, private=True)
    archived = runtime / "archived_sessions"
    if archived.is_symlink() or archived.exists():
        _directory(archived)
        if any(archived.iterdir()):
            raise ValueError
    # Never glob through a symlink or walk an unbounded tree in an unexpected namespace.
    pending = [runtime / "sessions"]
    found = None
    count = 0
    while pending:
        folder = pending.pop()
        _directory(folder)
        for path in folder.iterdir():
            count += 1
            info = path.lstat()
            if (count > 128 or info.st_uid != os.getuid() or info.st_mode & 0o022
                    or path.resolve(strict=True) != path):
                raise ValueError
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
            elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError
            elif path.suffix == ".jsonl":
                if (found or not path.name.startswith("rollout-") or not path.name.endswith(f"-{thread_id}.jsonl")
                        or not info.st_size):
                    raise ValueError
                found = _stamp(path)
    if not found:
        raise ValueError
    return found


def _seal(runtime: Path, thread_id: str, stamp: tuple) -> str:
    return _digest("work-rollout-v1", thread_id, stamp, _stamp(runtime / server._BUNDLED_SKILLS_MARKER, private=True))


def seal_runtime(runtime: Path, thread_id: str) -> str:
    """After CLI exit, attest its generated skills and the sole native rollout, never its text."""
    try:
        stamp = _rollout(runtime, thread_id)
        server._record_bundled_skills(runtime)
        if stamp != _rollout(runtime, thread_id):
            raise ValueError
        return _seal(runtime, thread_id, stamp)
    except (OSError, RuntimeError, ValueError):
        raise ValueError("无法核对频道 Codex 的原生会话记录") from None


def check_runtime(runtime: Path, thread_id: str, seal: str) -> bool:
    """A read-only check can never seed or repair the trusted marker."""
    try:
        return hmac.compare_digest(_seal(runtime, thread_id, _rollout(runtime, thread_id)), seal)
    except (OSError, RuntimeError, TypeError, ValueError):
        return False


def reference_start(runtime, thread_id, seal):
    """A failed optional cursor check must not discard an otherwise valid resume."""
    try:
        stamp = _rollout(runtime, thread_id)
        if hmac.compare_digest(_seal(runtime, thread_id, stamp), seal):
            return stamp
    except (OSError, RuntimeError, TypeError, ValueError):
        pass
    return None


# Only fixed framing fields from this invocation of the isolated Work CLI.
# Unknown formats (including a top-level compacted record) force a full refresh.
_FRAME = re.compile(rb'^\{"timestamp":"[0-9T:.+Z-]{20,35}","ordinal":([0-9]{1,12}),'
                    rb'"type":"([a-z_]+)","payload":\{(?:"type":"([a-z_]+)")?')
_RECORDS = {b"session_meta", b"event_msg", b"turn_context", b"response_item", b"world_state", b"token_usage_record"}
_EVENTS = {b"task_started", b"task_complete", b"item_completed", b"token_count", b"thread_settings_applied"}


def _intact_frames(stream, first, remaining):
    ordinal = None
    milestones = []
    used = False
    while remaining:
        prefix = stream.readline(min(160, remaining))
        header = _FRAME.match(prefix)
        if not header:
            return False
        remaining -= len(prefix)
        end = prefix[-2:]
        while not end.endswith(b"\n"):
            chunk = stream.readline(min(8192, remaining))
            if not chunk:
                return False
            remaining -= len(chunk)
            end = (end + chunk)[-2:]
        if end != b"}\n":
            return False
        number, kind, event = header.groups()
        if ordinal is None and (int(number) == 0) != first:
            return False
        if kind not in _RECORDS or (ordinal is not None and int(number) != ordinal + 1):
            return False
        ordinal = int(number)
        if kind == b"event_msg":
            if event not in _EVENTS:
                return False
            if event == b"token_count" and milestones and milestones[-1] == b"turn_context":
                used = True
            if event in (b"task_started", b"task_complete"):
                milestones.append(event)
        elif kind in (b"session_meta", b"turn_context"):
            milestones.append(kind)
    expected = [b"task_started", b"turn_context", b"task_complete"]
    return used and milestones == ([b"session_meta", *expected] if first else expected)


def uncompacted_turn(runtime, thread_id, seal, start):
    """Verify only new frame headers in a sealed Work. Never deserialize message content."""
    try:
        stamp = _rollout(runtime, thread_id)
        offset = start[4] if start else 0
        if ((start and stamp[:4] != start[:4]) or not 0 < stamp[4] - offset <= 4 * 1024 * 1024
                or not hmac.compare_digest(_seal(runtime, thread_id, stamp), seal)):
            return False
        with os.fdopen(os.open(stamp[0], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (info.st_nlink != 1 or stamp[1:] != (info.st_dev, info.st_ino, info.st_uid, info.st_size,
                                                   info.st_mtime_ns, info.st_ctime_ns)):
                return False
            stream.seek(offset)
            if not _intact_frames(stream, not start, stamp[4] - offset):
                return False
        return check_runtime(runtime, thread_id, seal)
    except (OSError, RuntimeError, TypeError, ValueError):
        return False
