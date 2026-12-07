"""Connect and run a private, text-only Antigravity turn on the local desktop."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import tempfile
from pathlib import Path

from src.agents.backends.acp import AcpError, AcpResult, AcpSession
from src.agents.external_workers import worker_binary, worker_home
from src.sandbox.policy import resolve_sandbox, sandboxed_exec_argv
from src.utils.state_dir import STATE_DIRNAME


_SETTINGS = {
    "agentMode": "plan",
    "toolPermission": "strict",
    "enableTerminalSandbox": True,
    "allowNonWorkspaceAccess": False,
    "useG1Credits": False,
    "permissions": {
        "deny": ["command(*)", "read_file(*)", "write_file(*)", "read_url(*)",
                 "execute_url(*)", "download_url(*)", "mcp(*)"],
    },
}
_UNAVAILABLE = "这个桌面运行端没有可用的 Antigravity CLI 或 OS 沙箱。"
_PROFILE_INVALID = "Antigravity 专用目录或安全设置不可用，请检查本机配置。"
_UNCONFIRMED = "没有取得 Antigravity 回合的完成回执。"
_AUTH_REQUIRED_REPLY = "框架报错：Authentication required"
_AUTH_REQUIRED = "请在本机所有者的主助理私聊点击「连接 Antigravity」，完成 Google 登录后重新发送任务。"
_CONNECT_UNCONFIRMED = "未能确认 Antigravity 账号已连接，请重试。"
_OAUTH_METHOD = "oauth-personal"
# Keep only the last verified connection in this process, never credential data.
_verified_connection: tuple[str, Path] | None = None


def _binary() -> str | None:
    if sys.platform != "darwin" and not sys.platform.startswith("linux"):
        return None
    if worker_home() is not None:
        return None
    binary = worker_binary("agy")
    if binary and os.path.isabs(binary) and os.path.isfile(binary) and os.access(binary, os.X_OK):
        return binary
    return None


def _private_directory(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Antigravity profile requires an owner-private directory")


def _prepare_profile() -> Path:
    profile = Path.home().resolve() / STATE_DIRNAME / "antigravity"
    if profile.resolve() != profile:
        raise ValueError("Antigravity profile cannot use symbolic links")
    config = profile / "antigravity-cli"
    profile.mkdir(mode=0o700, parents=True, exist_ok=True)
    _private_directory(profile)
    config.mkdir(mode=0o700, exist_ok=True)
    _private_directory(config)
    settings = config / "settings.json"
    try:
        fd = os.open(settings, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(_SETTINGS, stream)
    # Check only our policy file. OAuth state stays with the official CLI.
    with os.fdopen(os.open(settings, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Antigravity policy requires an owner-private file")
        if info.st_size > 4096 or json.loads(stream.read(4096)) != _SETTINGS:
            raise ValueError("Antigravity policy configuration changed")
    return profile


def _isolated_launch(
    binary: str, profile: Path, scratch: Path, backend: str, *, write_profile: bool = False,
) -> tuple[list[str], dict[str, str]]:
    home = scratch / "home"
    home.mkdir(mode=0o700)
    env = {
        "HOME": str(home),
        "PATH": os.defpath,
        "TMPDIR": str(scratch),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local/share"),
        "XDG_STATE_HOME": str(home / ".local/state"),
        "XDG_CACHE_HOME": str(home / ".cache"),
    }
    argv = [binary, "acp", "--sandbox", "--disable-telemetry", "--include-default-customizations=false",
            "--gemini-dir", str(profile), "--log-file", str(scratch / "acp.log")]
    # macOS browser authentication alone adds write access to its dedicated
    # profile. Connect scratch runs in the sandbox's existing /tmp allowance.
    return sandboxed_exec_argv(str(profile if write_profile else scratch), argv, backend=backend), env


class _ConnectSession(AcpSession):
    async def check_ready(self) -> bool:
        try:
            await self._start()
            await self._initialize()
            try:
                session = await self._request("session/new", {"cwd": self.cwd, "mcpServers": []})
            except AcpError as error:
                if str(error) == _AUTH_REQUIRED_REPLY:
                    return False
                raise
            session_id = session.get("sessionId") if isinstance(session, dict) else None
            if not isinstance(session_id, str) or not session_id.strip():
                raise AcpError("Missing ACP session ID")
            return True
        finally:
            await self._close()

    async def authenticate_personal(self) -> None:
        try:
            await self._start()
            init = await self._initialize()
            methods = init.get("authMethods")
            if not isinstance(methods, list) or not any(
                isinstance(method, dict) and method.get("id") == _OAUTH_METHOD
                and method.get("type", "agent") == "agent" for method in methods
            ):
                raise AcpError("Antigravity did not advertise personal OAuth")
            # The official CLI owns browser handoff and stores the token. The
            # application neither sends an auth code nor consumes the reply data.
            if not isinstance(await self._request("authenticate", {"methodId": _OAUTH_METHOD}), dict):
                raise AcpError("Missing ACP authentication receipt")
        finally:
            await self._close()


async def _connect(binary: str, profile: Path, backend: str, *, verify_only: bool = False) -> AcpResult:
    with tempfile.TemporaryDirectory(prefix="vortoone-antigravity-connect-", dir="/tmp") as folder:
        scratch = Path(folder).resolve()

        def launch(name: str, *, write_profile: bool = False) -> _ConnectSession:
            directory = scratch / name
            cwd = directory / "workspace"
            directory.mkdir(mode=0o700)
            cwd.mkdir(mode=0o700)
            argv, env = _isolated_launch(binary, profile, directory, backend, write_profile=write_profile)
            return _ConnectSession(argv, cwd=str(cwd), env=env)

        try:
            ready = await launch("check").check_ready()
        except AcpError as error:
            installation_id = profile / "antigravity-cli" / "installation_id"
            if os.path.lexists(installation_id) or not str(error).endswith(f"open {installation_id}: operation not permitted"):
                raise
            if verify_only:
                return AcpResult(stop_reason="login_required")
            # Only the explicit Connect action may initialize the CLI's private state.
            await launch("initialize-profile", write_profile=True).check_ready()
            if await asyncio.to_thread(_prepare_profile) != profile:
                return AcpResult(error=_PROFILE_INVALID)
            ready = await launch("check-initialized").check_ready()
        if ready:
            return AcpResult(stop_reason="authenticated")
        if verify_only:
            return AcpResult(stop_reason="login_required")
        await launch("authorize", write_profile=True).authenticate_personal()
        # Confirm the dedicated profile now works in a new process, with the
        # same read-only profile policy used by real tasks.
        if await asyncio.to_thread(_prepare_profile) != profile:
            return AcpResult(error=_PROFILE_INVALID)
        if await launch("verify").check_ready():
            return AcpResult(stop_reason="authenticated")
        return AcpResult(error=_CONNECT_UNCONFIRMED)


async def _personal_connection(binary: str, *, timeout: float, verify_only: bool) -> AcpResult:
    sandbox = await asyncio.to_thread(resolve_sandbox, require_isolation=True)
    if sandbox is None or not sandbox.isolated or sandbox.backend != "seatbelt":
        return AcpResult(stop_reason="unavailable", error=_UNAVAILABLE)
    import fcntl

    try:
        profile = await asyncio.to_thread(_prepare_profile)
        lock = os.open(profile, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except (ValueError, OSError, RuntimeError):
        return AcpResult(error=_PROFILE_INVALID)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return AcpResult(stop_reason="busy", error="已有一项 Antigravity 连接正在等待完成。")
        return await asyncio.wait_for(_connect(binary, profile, sandbox.backend, verify_only=verify_only), timeout=timeout)
    except asyncio.TimeoutError:
        return AcpResult(error="Antigravity Google 登录等待超时，请重新连接。")
    except Exception:  # noqa: BLE001 - Browser and CLI errors can contain private data.
        return AcpResult(error=_CONNECT_UNCONFIRMED)
    finally:
        os.close(lock)


async def connect_personal_antigravity(*, timeout: float = 120, verify_only: bool = False) -> AcpResult:
    """Authenticate via official ACP, without starting a model turn."""
    global _verified_connection
    binary = _binary()
    if not binary:
        return AcpResult(stop_reason="cli_missing", error=_UNAVAILABLE)
    connection = (binary, Path.home())
    result = await _personal_connection(binary, timeout=timeout, verify_only=verify_only)
    if result.stop_reason == "authenticated":
        _verified_connection = connection
    elif result.stop_reason != "busy" and _verified_connection == connection:
        _verified_connection = None
    return result


async def personal_antigravity_status() -> str:
    # Even an ACP session/new probe can ask the OS to write to the keychain.
    # Opening settings and refreshing status must not start the official CLI.
    binary = _binary()
    if not binary:
        return "cli_missing"
    sandbox = await asyncio.to_thread(resolve_sandbox, require_isolation=True)
    if sandbox is None or not sandbox.isolated or sandbox.backend != "seatbelt":
        return "unavailable"
    return "ready" if _verified_connection == (binary, Path.home()) else "check_required"


async def run_personal_antigravity(prompt: str, *, timeout: float = 120) -> AcpResult:
    """Run one approved text request in an empty workspace and return a bounded receipt."""
    global _verified_connection
    if not isinstance(prompt, str) or not prompt.strip():
        return AcpResult(error="请提供发给 Antigravity 的文字任务。")
    if prompt.lstrip().startswith("/"):
        return AcpResult(error="请用自然语言描述要交给 Antigravity 的任务。")
    binary = _binary()
    sandbox = await asyncio.to_thread(resolve_sandbox, require_isolation=True) if binary else None
    if not binary or sandbox is None or not sandbox.isolated:
        return AcpResult(error=_UNAVAILABLE)
    try:
        profile = await asyncio.to_thread(_prepare_profile)
    except (ValueError, OSError, RuntimeError):
        return AcpResult(error=_PROFILE_INVALID)
    try:
        with tempfile.TemporaryDirectory(prefix="vortoone-antigravity-") as folder:
            scratch = Path(folder).resolve()
            workdir = scratch / "workspace"
            workdir.mkdir(mode=0o700)
            argv, env = _isolated_launch(binary, profile, scratch, sandbox.backend)
            # No client filesystem or terminal, no client MCP, and default deny for ACP permissions.
            result = await AcpSession(argv, cwd=str(workdir), env=env).run(prompt, timeout=timeout)
    except Exception:  # noqa: BLE001 - Subprocess and protocol errors can contain private details.
        return AcpResult(error=_UNCONFIRMED)

    if result.error == _AUTH_REQUIRED_REPLY:
        if _verified_connection == (binary, Path.home()):
            _verified_connection = None
        return AcpResult(error=_AUTH_REQUIRED)
    if not result.error and result.stop_reason == "cancelled":
        return AcpResult(stop_reason="cancelled", error="Antigravity 已取消本次回合。")
    if result.error or result.stop_reason != "end_turn" or not result.text.strip():
        return AcpResult(error=_UNCONFIRMED)
    # Keep model output and the completion receipt. Raw subprocess diagnostics and
    # tool metadata do not leave this adapter.
    _verified_connection = (binary, Path.home())
    return AcpResult(text=result.text, stop_reason="end_turn", networked=True)
