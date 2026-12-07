"""Personal OpenCode chat through the local native session store and ACP."""
from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TypeGuard

from src.agents.backends.acp import PROTOCOL_VERSION, AcpError, AcpSession
from src.agents.external_workers import WorkerRun, worker_binary, worker_env, worker_home

_BINARIES = (Path("/opt/homebrew/bin/opencode"), Path("/usr/local/bin/opencode"))
_SESSION_ID = re.compile(r"ses_[A-Za-z0-9]{1,124}\Z")
_PROFILE_KEYS = {"model", "small_model", "provider", "enabled_providers", "disabled_providers"}
# Match strings before comments and trailing commas so provider URLs stay intact.
_JSONC_STRING = r'"(?:[^"\\]|\\.)*"'
_JSONC_COMMENTS = re.compile(_JSONC_STRING + r"|//[^\r\n]*|/\*[\s\S]*?\*/")
_JSONC_TRAILING_COMMAS = re.compile(_JSONC_STRING + r"|,(?=\s*[}\]])")
_FILE_VARIABLE = re.compile(r"\{file:([^{}]+)\}")
_ENV_VARIABLE = re.compile(r"\{env:([A-Za-z_][A-Za-z0-9_]*)\}")
_USER_ENV = ("HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY")
_MODEL_UNAVAILABLE = "OpenCode 当前配置的模型不可用，请先在 OpenCode 中选择可用的模型"
_MIMO_TOKEN_PLAN = "https://token-plan-cn.xiaomimimo.com/v1"
_MIMO_LEGACY = "mimo-v2.5-pro"
_MIMO_CURRENT = "mimo-v2.6-pro"


def _binary() -> Path | None:
    discovered = worker_binary("opencode")
    candidates = (Path(discovered),) if discovered else ()
    return next((path for path in (*candidates, *_BINARIES, Path.home() / ".opencode/bin/opencode")
                 if path.is_absolute() and path.is_file() and os.access(path, os.X_OK)), None)


def personal_opencode_status() -> str:
    if sys.platform != "darwin" or worker_home() is not None:
        return "unsupported"
    binary = _binary()
    if binary is None:
        return "missing"
    try:
        env = _chat_env(None, binary)
        return "ready" if _preferred_models(env) else "unconfigured"
    except (OSError, ValueError):
        return "unconfigured"


def is_opencode_session_id(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and _SESSION_ID.fullmatch(value) is not None


def _xdg_home(key: str, fallback: Path) -> Path:
    configured = Path(os.environ.get(key, ""))
    return configured if configured.is_absolute() else fallback


def opencode_data_home() -> Path:
    return _xdg_home("XDG_DATA_HOME", Path.home() / ".local/share")


def _merge_profile(target: dict, source: dict) -> None:
    for key, value in source.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _merge_profile(target[key], value)
        else:
            target[key] = value


def _read_model_profile() -> dict:
    source = _xdg_home("XDG_CONFIG_HOME", Path.home() / ".config") / "opencode"
    profile: dict = {}
    for file in (source / "config.json", source / "opencode.json", source / "opencode.jsonc"):
        if not file.is_file():
            continue
        raw = file.read_text(encoding="utf-8")
        raw = _JSONC_COMMENTS.sub(lambda match: match[0] if match[0].startswith('"') else " ", raw)
        raw = _JSONC_TRAILING_COMMAS.sub(lambda match: match[0] if match[0].startswith('"') else " ", raw)
        contents = json.loads(raw)
        if not isinstance(contents, dict):
            raise ValueError("OpenCode model configuration must be an object")
        _merge_profile(profile, {key: contents[key] for key in _PROFILE_KEYS & contents.keys()})
    return profile


def _legacy_mimo_models(profile: dict) -> dict | None:
    providers = profile.get("provider")
    provider = providers.get("xiaomi") if isinstance(providers, dict) else None
    if not isinstance(provider, dict):
        return None
    options = provider.get("options")
    base = options.get("baseURL") if isinstance(options, dict) else None
    if base not in (_MIMO_TOKEN_PLAN, f"{_MIMO_TOKEN_PLAN}/"):
        return None
    models = provider.get("models")
    return models if isinstance(models, dict) and _MIMO_LEGACY in models else None


def _chat_env(config_home: str | None, binary: Path) -> dict[str, str]:
    # Use the native model settings and login data. Do not load the personal
    # tool, agent, MCP, plugin, or instruction settings into a background chat.
    settings = _read_model_profile()
    legacy_mimo_models = _legacy_mimo_models(settings)
    if legacy_mimo_models is not None:
        # The official Token Plan retired 2.5 Pro. Keep the configured provider
        # and credentials, and only update the model definition for this process.
        legacy_mimo_models.setdefault(_MIMO_CURRENT, {"name": "MiMo-V2.6-Pro"})
    profile = json.dumps(settings, ensure_ascii=False)
    source = _xdg_home("XDG_CONFIG_HOME", Path.home() / ".config") / "opencode"

    def absolute_file_variable(match: re.Match[str]) -> str:
        file = Path(match[1]).expanduser()
        return "{file:" + str(source / file) + "}"

    profile = _FILE_VARIABLE.sub(absolute_file_variable, profile)
    inherited = worker_env()
    allowed = set(_USER_ENV) | set(_ENV_VARIABLE.findall(profile))
    env = {key: inherited[key] for key in allowed if key in inherited and not key.startswith("VORTOONE_")}
    env.update(
        PATH=os.pathsep.join((str(binary.parent), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin")),
        XDG_DATA_HOME=str(opencode_data_home()),
        XDG_STATE_HOME=str(_xdg_home("XDG_STATE_HOME", Path.home() / ".local/state")),
        XDG_CACHE_HOME=str(_xdg_home("XDG_CACHE_HOME", Path.home() / ".cache")),
        OPENCODE_CONFIG_CONTENT=profile,
        OPENCODE_PERMISSION='{"*":"deny"}',
        OPENCODE_DISABLE_PROJECT_CONFIG="1",
        OPENCODE_DISABLE_CLAUDE_CODE="1",
        OPENCODE_DISABLE_EXTERNAL_SKILLS="1",
        OPENCODE_DISABLE_AUTOUPDATE="1",
        OPENCODE_DISABLE_SHARE="1",
        OPENCODE_DISABLE_LSP_DOWNLOAD="1",
    )
    if config_home is not None:
        env["XDG_CONFIG_HOME"] = config_home
    return env


def _preferred_models(env: dict[str, str]) -> list[str]:
    profile = json.loads(env["OPENCODE_CONFIG_CONTENT"])
    configured = profile.get("model")
    preferred = []
    if isinstance(configured, str):
        preferred.append(_ENV_VARIABLE.sub(lambda match: env.get(match[1], ""), configured))
    try:
        state = Path(env["XDG_STATE_HOME"]) / "opencode" / "model.json"
        metadata = json.loads(state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        metadata = None
    recent = metadata.get("recent") if isinstance(metadata, dict) else None
    for entry in recent if isinstance(recent, list) else []:
        if isinstance(entry, dict) and all(isinstance(entry.get(key), str) and entry[key] for key in ("providerID", "modelID")):
            preferred.append(f"{entry['providerID']}/{entry['modelID']}")
    if _legacy_mimo_models(profile) is not None:
        preferred = [f"xiaomi/{_MIMO_CURRENT}" if model == f"xiaomi/{_MIMO_LEGACY}" else model for model in preferred]
    return list(dict.fromkeys(model for model in preferred if re.fullmatch(r"[^/]+/.+", model)))


def _model_config(session: object) -> dict:
    options = session.get("configOptions") if isinstance(session, dict) else None
    return next((item for item in options if isinstance(item, dict) and item.get("id") == "model"), {}) if isinstance(options, list) else {}


class _OpenCodeSession(AcpSession):
    def __init__(
        self,
        argv: list[str],
        *,
        cwd: str,
        env: dict[str, str],
        resume_session_id: str | None,
        on_session: Callable[[str], None] | None,
    ):
        super().__init__(argv, cwd=cwd, env=env)
        self.resume_session_id = resume_session_id
        self.on_session = on_session

    async def _handshake(self) -> None:
        initialized = await self._request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "clientCapabilities": {
                "fs": {"readTextFile": False, "writeTextFile": False},
                "terminal": False,
            },
        })
        if not isinstance(initialized, dict) or initialized.get("protocolVersion") != PROTOCOL_VERSION:
            raise AcpError("OpenCode 的会话协议版本不兼容")
        params: dict = {"cwd": self.cwd, "mcpServers": []}
        session_id: object
        if self.resume_session_id:
            params["sessionId"] = self.resume_session_id
            session = await self._request("session/resume", params)
            if not isinstance(session, dict) or session.get("sessionId", self.resume_session_id) != self.resume_session_id:
                raise AcpError("OpenCode 返回了不同的原生会话")
            session_id = self.resume_session_id
        else:
            session = await self._request("session/new", params)
            session_id = session.get("sessionId") if isinstance(session, dict) else None
        if not is_opencode_session_id(session_id):
            raise AcpError("OpenCode 没有返回有效的会话 ID")
        self._session_id = session_id
        self._ref = replace(self._ref, session_id=session_id)
        if self.on_session is not None:
            self.on_session(session_id)
        await self._select_model(session)

    async def _select_model(self, session: dict) -> None:
        preferred = _preferred_models(self.env)
        config = _model_config(session)
        offered = config.get("options")
        if isinstance(offered, list):
            model_ids = {option.get("value") for option in offered if isinstance(option, dict) and isinstance(option.get("value"), str)}
            preferred = [model_id for model_id in preferred if model_id in model_ids]
        for model_id in preferred:
            if config.get("currentValue") == model_id:
                return
            try:
                selected = await self._request("session/set_config_option", {
                    "sessionId": self._session_id, "configId": "model", "value": model_id,
                })
            except AcpError:
                if isinstance(offered, list):
                    raise
                continue
            if _model_config(selected).get("currentValue") == model_id:
                return
        raise AcpError(_MODEL_UNAVAILABLE)


async def run_personal_opencode(
    prompt: str,
    cwd: str,
    *,
    resume_session_id: str | None = None,
    timeout: float = 180,
    on_session: Callable[[str], None] | None = None,
) -> WorkerRun:
    """Run one text turn in an app-managed directory and pin the native ID before prompting."""
    run = WorkerRun(worker="opencode")
    if resume_session_id is not None and not is_opencode_session_id(resume_session_id):
        return replace(run, error="OpenCode 会话 ID 无效", failure_code="invalid_session")
    status = personal_opencode_status()
    binary = _binary() if status == "ready" else None
    if binary is None:
        error = {
            "missing": "本机 OpenCode 不可用",
            "unconfigured": _MODEL_UNAVAILABLE,
        }.get(status, "当前环境无法使用个人 OpenCode")
        return replace(run, error=error, failure_code=status)
    with TemporaryDirectory(prefix="vortoone-opencode-") as profile_dir:
        try:
            env = _chat_env(profile_dir, binary)
        except (ValueError, OSError):
            return replace(run, error="无法读取本机 OpenCode 的模型配置", failure_code="invalid_config")
        session = _OpenCodeSession(
            [str(binary), "acp", "--pure", "--cwd", cwd],
            cwd=cwd, env=env, resume_session_id=resume_session_id, on_session=on_session,
        )
        result = await session.run(prompt, timeout=timeout)
    run = replace(run, session_id=session._session_id, started=True, used_network=result.networked)
    if result.error:
        if result.error == _MODEL_UNAVAILABLE:
            return replace(run, error=_MODEL_UNAVAILABLE, exit_code=1, failure_code="model_unavailable")
        if result.error in ("框架启动超时", "超过单轮时限"):
            return replace(run, error="OpenCode 响应超时，可以稍后重试", exit_code=1, failure_code="timeout")
        if resume_session_id and not run.session_id:
            return replace(run, error="无法续接这条 OpenCode 原生会话", exit_code=1, failure_code="resume_failed")
        return replace(run, error="OpenCode 执行失败，请检查本机配置或登录状态", exit_code=1, failure_code="backend_error")
    if result.stop_reason != "end_turn" or not result.text.strip():
        return replace(run, error="OpenCode 没有返回完整回复", exit_code=1, failure_code="empty_result")
    return replace(run, final_text=result.text, exit_code=0)
