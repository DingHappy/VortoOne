"""Private, text-only DeepSeek Harness turns through the signed macOS app."""

from __future__ import annotations

import asyncio
import hmac
import os
import secrets
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from src.agents.backends.acp import AcpResult, AcpSession
from src.agents.external_workers import worker_home
from src.agents.team_engines import dsh_patch
from src.sandbox.policy import resolve_sandbox, sandboxed_exec_argv
from src.utils.state_dir import state_dir


_APP = Path("/Applications/DeepSeek Harness.app")
_CLI = Path("Contents/Resources/runtime/cli/bin/dsh")
_REQUIREMENT = (
    'identifier "com.deepseek.dsh" and anchor apple generic '
    'and certificate leaf[subject.OU] = "NAN929V4UM" '
    'and certificate leaf[field.1.2.840.113635.100.6.1.13] exists'
)
_MESSAGES_BASE = "https://api.deepseek.com/anthropic"
_OFFICIAL_ENDPOINTS = frozenset({
    "https://api.deepseek.com", "https://api.deepseek.com/v1", _MESSAGES_BASE, _MESSAGES_BASE + "/v1",
})
_MODEL = "deepseek-flash"
_BINDING_KEY = secrets.token_bytes(32)
_UNCONFIRMED = "没有取得 DeepSeek Harness 回合的完成回执。"
_STATUS_MESSAGE = {
    "unsupported": "请在本机 macOS VortoOne Desktop 使用 DeepSeek Harness。",
    "cli_missing": "请在本机安装官方 DeepSeek Harness Desktop。",
    "cli_untrusted": "本机 DeepSeek Harness 应用未通过签名校验。请重新安装官方版本。",
    "key_missing": "请在模型设置中保存一个 DeepSeek 官方端点及其 API Key。",
    "key_choice_required": "请在「AI 接入」为 DeepSeek Harness 选择一份已保存的官方凭据。",
    "sandbox_unavailable": "本机 OS 沙箱不可用，DeepSeek Harness 未启动。",
}

Status = Literal["ready", "cli_missing", "cli_untrusted", "key_missing", "key_choice_required",
                 "unsupported", "sandbox_unavailable"]


@dataclass(frozen=True)
class _Credential:
    id: str
    label: str
    key: str = field(repr=False)


@dataclass(frozen=True)
class _Preflight:
    status: Status
    cli: Path | None = None
    sandbox_backend: str = ""
    api_key: str = field(default="", repr=False)
    options: tuple[_Credential, ...] = ()
    selected_id: str | None = None


def _check_vendor_signature(app: Path) -> bool:
    try:
        completed = subprocess.run(
            ["/usr/bin/codesign", "--verify", "--deep", "--strict", "-R", "=" + _REQUIREMENT, str(app)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={"PATH": os.defpath, "LC_ALL": "C"}, timeout=12, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0


def _official_endpoint(base: str) -> bool:
    return base.rstrip("/") in _OFFICIAL_ENDPOINTS


def _valid_key(value: str) -> str:
    value = value.strip()
    if value == "not-required" or len(value) > 16384 or not value.isascii() or any(
        not 33 <= ord(character) <= 126 for character in value
    ):
        return ""
    return value


def _deepseek_tui_key() -> str:
    """Reuse DeepSeek-TUI's own official key on bundled Desktop."""
    if os.getenv("VORTOONE_BUNDLED_DESKTOP") != "1":
        return ""
    try:
        try:
            import tomllib
        except ImportError:
            import tomli as tomllib
        path = Path.home() / ".deepseek" / "config.toml"
        if not path.is_file():
            return ""
        with path.open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            return ""
        config = tomllib.loads(raw.decode())
    except (ImportError, OSError, ValueError):
        return ""
    base = config.get("base_url", "")
    key = config.get("api_key", "")
    if (config.get("provider", "deepseek") != "deepseek" or not isinstance(base, str)
            or (base and not _official_endpoint(base)) or not isinstance(key, str)
            or key.strip().startswith(("!", "$"))):
        return ""
    return _valid_key(key)


def _credential_path() -> Path:
    return state_dir(Path.cwd()) / "deepseek-harness-credential"


def _remembered_credential() -> str | None:
    if os.getenv("VORTOONE_BUNDLED_DESKTOP") != "1":
        return None
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(_credential_path(), flags), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return ""
            raw = stream.read(257)
            return raw.decode() if len(raw) <= 256 else ""
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        return ""


def _official_credentials() -> tuple[_Credential | None, tuple[_Credential, ...]]:
    from src.llm import desktop_models
    from src.llm.providers import DEFAULT_PROVIDER, providers

    options: dict[str, _Credential] = {}

    def add(identity: str, label: str, key: str, base: str) -> None:
        if _official_endpoint(base) and (valid := _valid_key(key)):
            options[identity] = _Credential(identity, label, valid)

    native_default, native_models = desktop_models.saved()
    table = providers()
    add("direct", "DEEPSEEK_API_KEY", os.getenv("DEEPSEEK_API_KEY", ""),
        os.getenv("DEEPSEEK_BASE_URL") or _MESSAGES_BASE)
    for model in native_models:
        add(model.choice, model.model, model.api_key, model.base_url)
    for name, endpoint in sorted(table.items()):
        add(f"provider:{name}", name, endpoint.api_key, endpoint.base_url)
    primary = next((options[identity] for identity in (
        "direct", "provider:deepseek", native_default.choice if native_default else "", f"provider:{DEFAULT_PROVIDER}",
    ) if identity in options), None)
    # The legacy default can remain an automatic fallback, but is not a fixed account reference.
    options.pop(f"provider:{DEFAULT_PROVIDER}", None)
    unique: dict[str, _Credential] = {}
    for option in options.values():
        unique.setdefault(option.key, option)
    if primary:
        # Prefer the stable saved model reference over a duplicate default-provider alias.
        primary = unique.get(primary.key, primary)
    elif len(unique) == 1:
        primary = next(iter(unique.values()))

    tui = _deepseek_tui_key()
    if tui:
        add("tui", "DeepSeek TUI", tui, _MESSAGES_BASE)
        unique.setdefault(tui, options["tui"])
        if not primary and len(unique) == 1:
            primary = options["tui"]

    remembered = _remembered_credential()
    if remembered is not None:
        primary = options.get(remembered)
        if primary:
            unique[primary.key] = primary
    return primary, tuple(unique.values())


def _official_key() -> str:
    credential, _ = _official_credentials()
    return credential.key if credential else ""


def _preflight() -> _Preflight:
    if sys.platform != "darwin" or worker_home() is not None:
        return _Preflight("unsupported")
    cli = _APP / _CLI
    if not _APP.is_dir() or not cli.is_file():
        return _Preflight("cli_missing")
    if cli.resolve() != cli or not os.access(cli, os.X_OK) or not _check_vendor_signature(_APP):
        return _Preflight("cli_untrusted")
    sandbox = resolve_sandbox(require_isolation=True)
    if not sandbox.isolated or sandbox.backend != "seatbelt":
        return _Preflight("sandbox_unavailable")
    credential, options = _official_credentials()
    if credential:
        return _Preflight("ready", cli, sandbox.backend, credential.key, options, credential.id)
    return _Preflight("key_choice_required" if options else "key_missing", options=options)


async def personal_deepseek_harness_status() -> Status:
    """Check only local install, isolation, and configuration."""
    return (await asyncio.to_thread(_preflight)).status


async def personal_deepseek_harness_view() -> dict:
    result = await asyncio.to_thread(_preflight)
    status = "unavailable" if result.status in {"unsupported", "sandbox_unavailable"} else result.status
    selected_id = next((option.id for option in result.options if option.id == result.selected_id), None)
    if not result.options or (len(result.options) == 1 and selected_id):
        return {"status": status}
    return {
        "status": status, "credentialId": selected_id,
        "credentials": [{"id": option.id, "label": option.label} for option in result.options],
    }


def select_personal_deepseek_harness_credential(credential_id: str) -> None:
    """Remember a source reference only. Keys remain in their original configuration."""
    if os.getenv("VORTOONE_BUNDLED_DESKTOP") != "1" or sys.platform != "darwin" or worker_home() is not None:
        raise ValueError("请在本机 Desktop 选择 DeepSeek 凭据。")
    _, options = _official_credentials()
    if not any(option.id == credential_id for option in options):
        raise ValueError("这份 DeepSeek 凭据已不可用，请重新检测。")
    path = _credential_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(credential_id)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _binding(key: str) -> str:
    return hmac.digest(_BINDING_KEY, key.encode("ascii"), "sha256").hex()


async def personal_deepseek_harness_key_binding() -> str | None:
    """Capture the configured official credential without exposing the key."""
    key = await asyncio.to_thread(_official_key)
    return _binding(key) if key else None


_TEXT_ONLY_OFF = (
    "tool-agent-team", "tool-todo", "tool-goal", "tool-user-questions", "tool-user-question",
    "tool-ask-user-question", "tool-plan-mode", "tool-exit-plan-mode", "tool-mcp", "mcp-resources",
    "tool-computer-use", "tool-cua", "tool-cua-macos", "tool-macos-cua", "tool-macos-automation",
    "tool-browser", "tool-working-directory", "computer-use", "cua", "cua-macos", "session-title-llm",
)


def _role_patch() -> str:
    additional = "".join(f"- id: {row}\n  disabled: true\n" for row in _TEXT_ONLY_OFF)
    return dsh_patch("reviewer") + additional + (
        # These upstream request contributions are separate from OTel.
        "- id: session-log-deepseek\n  config:\n    enabled: false\n"
        "- id: plugin-package-inventory-deepseek\n  config:\n    enabled: false\n"
        f"- id: agent-default-model\n  config:\n    provider: deepseek-official\n    model: {_MODEL}\n"
        f"- id: acp\n  config:\n    provider: deepseek-official\n    model: {_MODEL}\n"
    )


async def run_personal_deepseek_harness(
    prompt: str, *, credential_binding: str | None = None, timeout: float = 120,
) -> AcpResult:
    """Run one approved request with a fresh Harness home and no host ACP tools."""
    if not isinstance(prompt, str) or not prompt.strip() or prompt.lstrip().startswith("/"):
        return AcpResult(error="请用自然语言描述要交给 DeepSeek Harness 的文字任务。")
    preflight = await asyncio.to_thread(_preflight)
    if preflight.status != "ready" or preflight.cli is None:
        return AcpResult(error=_STATUS_MESSAGE[preflight.status], stop_reason=preflight.status)
    if credential_binding is not None and (
        not isinstance(credential_binding, str) or not credential_binding.isascii()
        or not hmac.compare_digest(credential_binding, _binding(preflight.api_key))
    ):
        return AcpResult(error="DeepSeek 凭据已变化，请重新发送并批准任务。", stop_reason="credential_changed")
    try:
        with tempfile.TemporaryDirectory(prefix="vortoone-personal-dsh-") as directory:
            scratch = Path(directory).resolve()
            home = scratch / "home"
            dsh_home = home / ".dsh"
            workspace = scratch / "workspace"
            dsh_home.mkdir(mode=0o700, parents=True)
            workspace.mkdir(mode=0o700)
            patch = scratch / "text-only.patch.yml"
            patch.write_text(_role_patch(), encoding="utf-8")
            argv = [str(preflight.cli), "--patch", str(patch), "--profile", "acp"]
            env = {
                "HOME": str(home),
                "PATH": os.defpath,
                "TMPDIR": str(scratch),
                "XDG_CONFIG_HOME": str(home / ".config"),
                "XDG_DATA_HOME": str(home / ".local/share"),
                "XDG_STATE_HOME": str(home / ".local/state"),
                "XDG_CACHE_HOME": str(home / ".cache"),
                "DSH_HOME": str(dsh_home),
                "DSH_PERMISSION_MODE": "read-only",
                "DSH_TELEMETRY_DISABLED": "1",
                "DSH_TELEMETRY_MODE": "DISABLED",
                "DEEPSEEK_BASE_URL": _MESSAGES_BASE,
                "DEEPSEEK_API_KEY": preflight.api_key,
            }
            command = sandboxed_exec_argv(str(scratch), argv, backend=preflight.sandbox_backend)
            # AcpSession defaults to no host filesystem or terminal.
            session = AcpSession(command, cwd=str(workspace), env=env, decide=lambda _ask: False)
            result = await session.run(prompt, timeout=timeout)
    except Exception:  # noqa: BLE001 - Native process errors may include secrets and paths.
        return AcpResult(error=_UNCONFIRMED)
    if not result.error and result.stop_reason == "cancelled":
        return AcpResult(stop_reason="cancelled", error="DeepSeek Harness 已取消本次回合。")
    if result.error or result.stop_reason != "end_turn" or not result.text.strip():
        return AcpResult(error=_UNCONFIRMED)
    if result.tool_calls or result.permissions:
        return AcpResult(error="DeepSeek Harness 的纯文字回合出现了工具请求，未交付结果。")
    return AcpResult(text=result.text.replace(preflight.api_key, "[凭据已隐藏]"), stop_reason="end_turn", networked=True)
