"""One approved text-only request using the owner's local Pi model."""
from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
import os
import re
import secrets
import signal
import sys
import tempfile
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from src.agents.backends.acp import AcpResult
from src.agents.external_workers import worker_binary, worker_env, worker_home
from src.sandbox.policy import resolve_sandbox, sandboxed_exec_argv

_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:@+ -]{0,159}\Z")
_ENV_REFERENCE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
_REFERENCE_LIMIT = 1024 * 1024
_BINDING_KEY = secrets.token_bytes(32)
_ERROR = "Pi 未交回完整回复，请检查本机 Pi 的模型和登录状态。"
_MESSAGES = {
    "cli_missing": "请先在本机安装 Pi。",
    "pi_config_missing": "请先在 Pi 中选好默认模型并保存登录或 API Key。",
    "pi_config_unsupported": "无法安全复用当前 Pi 配置，请检查模型地址和凭据来源。",
    "unavailable": "当前桌面运行端没有可用的 Pi 沙箱。",
}


@dataclass(frozen=True)
class _Profile:
    binary: str
    provider: str
    model: str
    provider_settings: dict = field(repr=False)
    auth: dict = field(repr=False)
    env: dict[str, str] = field(repr=False)

    def binding(self) -> str:
        payload = [self.binary, self.provider, self.model, self.provider_settings, self.auth, self.env]
        return hmac.digest(_BINDING_KEY, json.dumps(payload, sort_keys=True).encode(), "sha256").hex()


def _read_object(path: Path) -> dict:
    if not path.exists():
        return {}
    if not path.is_file():
        raise ValueError("Pi configuration must be a regular file")
    with path.open("rb") as stream:
        raw = stream.read(_REFERENCE_LIMIT + 1)
    if len(raw) > _REFERENCE_LIMIT:
        raise ValueError("Pi configuration is too large")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Pi configuration must be a JSON object")
    return data


def _validate_connection_values(data):
    if isinstance(data, dict):
        for value in data.values():
            _validate_connection_values(value)
    elif isinstance(data, list):
        for value in data:
            _validate_connection_values(value)
    elif isinstance(data, str) and data.lstrip().startswith("!"):
        raise ValueError("Pi command-backed configuration cannot be imported")


def _validate_endpoint(value: object) -> None:
    if not isinstance(value, str):
        raise ValueError("Missing Pi provider URL")
    parsed = urlsplit(value)
    if (not parsed.hostname or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or any(char.isspace() for char in value)):
        raise ValueError("Invalid Pi provider URL")
    if parsed.scheme == "https":
        return
    local = parsed.hostname == "localhost"
    with suppress(ValueError):
        local = local or ipaddress.ip_address(parsed.hostname).is_loopback
    if parsed.scheme != "http" or not local:
        raise ValueError("Pi provider URL must use HTTPS or loopback HTTP")


def _read_profile() -> tuple[str, _Profile | None]:
    if sys.platform != "darwin" or worker_home() is not None:
        return "unavailable", None
    binary = worker_binary("pi")
    if not binary or not Path(binary).is_absolute() or not Path(binary).is_file() or not os.access(binary, os.X_OK):
        return "cli_missing", None
    source = Path(os.getenv("PI_CODING_AGENT_DIR") or Path.home() / ".pi" / "agent").expanduser()
    if not source.is_absolute():
        return "pi_config_unsupported", None
    try:
        settings = _read_object(source / "settings.json")
        provider = settings.get("defaultProvider")
        model = settings.get("defaultModel")
        if not provider or not model:
            return "pi_config_missing", None
        if not all(isinstance(value, str) and _MODEL_NAME.fullmatch(value) for value in (provider, model)):
            raise ValueError("Invalid Pi model selection")
        providers = _read_object(source / "models.json").get("providers", {})
        config = providers.get(provider, {})
        if not isinstance(config, dict):
            raise ValueError("Invalid Pi provider")
        if config:
            _validate_endpoint(config.get("baseUrl"))
            # Retain only the selected model and its overrides.
            if "models" in config:
                config["models"] = [item for item in config["models"] if item.get("id") == model]
                if not config["models"]:
                    return "pi_config_missing", None
            if "modelOverrides" in config:
                overrides = config["modelOverrides"]
                config["modelOverrides"] = {model: overrides[model]} if model in overrides else {}
            _validate_connection_values(config)
        auth = _read_object(source / "auth.json").get(provider, {})
        if not isinstance(auth, dict) or (auth and auth.get("type") not in ("api_key", "oauth")):
            raise ValueError("Invalid Pi login")
        if auth.get("type") == "api_key":
            key = auth.get("key")
            if not isinstance(key, str) or not key.strip():
                auth = {}
        if auth.get("type") == "oauth":
            expires = auth.get("expires")
            if (not isinstance(expires, (int, float)) or not isinstance(auth.get("access"), str)
                    or not auth["access"] or not expires > (time.time() + 120) * 1000):
                return "pi_config_missing", None
            # A refresh from a temporary profile could rotate the original Pi login's token.
            auth["refresh"] = ""
        _validate_connection_values(auth)
        api_key = config.get("apiKey")
        if not (isinstance(api_key, str) and api_key.strip()) and not auth:
            return "pi_config_missing", None
        references = set(_ENV_REFERENCE.findall(json.dumps([config, auth])))
        inherited = worker_env()
        env = {}
        for braced, plain in references:
            name = braced or plain
            value = inherited.get(name, "")
            if name.startswith("VORTOONE_") or not value or value.lstrip().startswith("!"):
                return "pi_config_missing", None
            env[name] = value
    except (AttributeError, TypeError, OSError, RecursionError, ValueError):
        return "pi_config_unsupported", None
    return "ready", _Profile(binary, provider, model, config, auth, env)


async def personal_pi_status() -> dict[str, str]:
    status, profile = await asyncio.to_thread(_read_profile)
    if profile and not (await asyncio.to_thread(resolve_sandbox, require_isolation=True)).isolated:
        return {"status": "unavailable"}
    return {"status": status, **({"model": profile.model} if profile else {})}


async def personal_pi_binding() -> str | None:
    _, profile = await asyncio.to_thread(_read_profile)
    return profile.binding() if profile else None


def _save_profile(scratch: Path, profile: _Profile) -> Path:
    config_home = scratch / "pi"
    config_home.mkdir(mode=0o700)
    configs = {"settings.json": {"enableAnalytics": False, "cacheWarming": "off"}}
    if profile.provider_settings:
        configs["models.json"] = {"providers": {profile.provider: profile.provider_settings}}
    if profile.auth:
        configs["auth.json"] = {profile.provider: profile.auth}
    for name, data in configs.items():
        with os.fdopen(os.open(config_home / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                       "w", encoding="utf-8") as stream:
            json.dump(data, stream)
    return config_home


async def _text_turn(process: asyncio.subprocess.Process, profile: _Profile, prompt: str) -> AcpResult:
    stdin, stdout = process.stdin, process.stdout
    assert stdin is not None and stdout is not None

    async def send(command: str, **params):
        record = json.dumps({"id": command, "type": command, **params}, ensure_ascii=False)
        stdin.write(record.encode() + b"\n")
        await stdin.drain()

    await send("get_state")
    last_message = {}
    accepted = False
    while raw := await stdout.readline():
        event = json.loads(raw)
        event_type = event.get("type")
        if event_type == "response" and event.get("id") == "get_state":
            model = (event.get("data") or {}).get("model") or {}
            if not event.get("success") or (model.get("provider"), model.get("id")) != (profile.provider, profile.model):
                return AcpResult(error="Pi 没有加载选中的模型，请检查模型和登录状态。")
            _validate_endpoint(model.get("baseUrl"))
            await send("prompt", message=prompt)
        elif event_type == "response" and event.get("id") == "prompt":
            accepted = event.get("success") is True and (event.get("data") or {}).get("disposition") == "started"
            if not accepted:
                break
        elif event_type == "message_end" and (event.get("message") or {}).get("role") == "assistant":
            last_message = event["message"]
        elif event_type == "tool_execution_start":
            return AcpResult(error="Pi 的纯文字回合出现了工具请求，已停止。")
        elif event_type == "agent_settled":
            if event.get("aborted"):
                return AcpResult(stop_reason="cancelled")
            if not accepted or last_message.get("stopReason") != "stop":
                break
            text = "".join(item["text"] for item in last_message.get("content", [])
                           if item.get("type") == "text" and isinstance(item.get("text"), str)).strip()
            if text:
                return AcpResult(text=text[:200_000], stop_reason="end_turn", networked=True)
            break
    return AcpResult(error=_ERROR)


async def _run(profile: _Profile, prompt: str, backend: str) -> AcpResult:
    with tempfile.TemporaryDirectory(prefix="vortoone-pi-") as folder:
        scratch = Path(folder).resolve()
        config_home = _save_profile(scratch, profile)
        home = scratch / "home"
        home.mkdir(mode=0o700)
        env = {
            **profile.env, "HOME": str(home), "TMPDIR": str(scratch),
            "PATH": os.pathsep.join((str(Path(profile.binary).parent), os.defpath)),
            "PI_CODING_AGENT_DIR": str(config_home),
        }
        argv = [profile.binary, "--mode", "rpc", "--no-session", "--no-tools", "--no-extensions",
                "--no-mcp", "--no-context-files", "--no-skills", "--no-prompt-templates", "--no-themes",
                "--provider", profile.provider, "--model", profile.model]
        process = await asyncio.create_subprocess_exec(
            *sandboxed_exec_argv(str(scratch), argv, backend=backend),
            cwd=scratch, env=env, start_new_session=True, limit=2 * 1024 * 1024,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            return await _text_turn(process, profile, prompt)
        finally:
            if process.stdin is not None:
                process.stdin.close()
            try:
                await asyncio.wait_for(process.wait(), 2)
            except asyncio.TimeoutError:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                await process.communicate()


async def run_personal_pi(prompt: str, *, credential_binding: str, timeout: float = 120) -> AcpResult:
    if not isinstance(prompt, str) or not prompt.strip() or prompt.lstrip().startswith("/"):
        return AcpResult(error="请用自然语言描述要交给 Pi 的文字任务。")
    status, profile = await asyncio.to_thread(_read_profile)
    if not profile:
        return AcpResult(error=_MESSAGES[status])
    if not hmac.compare_digest(credential_binding, profile.binding()):
        return AcpResult(error="Pi 的模型或凭据已变化，请重新发送并批准任务。")
    sandbox = await asyncio.to_thread(resolve_sandbox, require_isolation=True)
    if not sandbox.isolated:
        return AcpResult(error=_MESSAGES["unavailable"])
    try:
        result = await asyncio.wait_for(_run(profile, prompt, sandbox.backend), timeout=timeout)
    except asyncio.TimeoutError:
        return AcpResult(error="Pi 回复超时，请检查本机模型服务。")
    except (OSError, ValueError, AttributeError, TypeError):
        return AcpResult(error=_ERROR)
    return result
