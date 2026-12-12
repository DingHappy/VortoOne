"""Read only quota windows through the personal Codex CLI's official App Server."""

from __future__ import annotations

import json
import math
import os
import selectors
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import TypedDict

from src.agents.external_workers import (
    _env_for,
    _kill_group,
    _personal_codex_exec_binary as _personal_codex_binary,
    _personal_codex_env,
    _personal_codex_login,
    codex_home,
    worker_home,
)

_RPC_TIMEOUT = 8.0
_OUTPUT_LIMIT = 256 * 1024
_CHATGPT_BACKEND = "https://chatgpt.com/backend-api/"
_UNAVAILABLE = "暂时无法读取 Codex 用量，请稍后重试"


class PersonalCodexUsageUnavailable(ValueError):
    """A failure message safe to return to the workspace owner."""


class QuotaWindow(TypedDict):
    durationMinutes: int | None
    remainingPercent: int | float
    resetsAt: int | None


class PersonalCodexUsage(TypedDict):
    windows: list[QuotaWindow]


def _windows(result: object) -> list[QuotaWindow]:
    if not isinstance(result, dict):
        raise PersonalCodexUsageUnavailable(_UNAVAILABLE)
    buckets = result.get("rateLimitsByLimitId")
    snapshot = buckets.get("codex") if isinstance(buckets, dict) else None
    if snapshot is None:
        snapshot = result.get("rateLimits")
    if not isinstance(snapshot, dict) or snapshot.get("limitId") not in (None, "codex"):
        raise PersonalCodexUsageUnavailable(_UNAVAILABLE)

    windows: list[QuotaWindow] = []
    for field in ("primary", "secondary"):
        window = snapshot.get(field)
        if not isinstance(window, dict):
            continue
        used = window.get("usedPercent")
        if type(used) not in (float, int) or used < 0 or (isinstance(used, float) and not math.isfinite(used)):
            continue
        duration = window.get("windowDurationMins")
        reset = window.get("resetsAt")
        windows.append({
            "durationMinutes": duration if type(duration) is int and 0 < duration < 2**53 else None,
            "remainingPercent": max(0, 100 - used),
            "resetsAt": reset if type(reset) is int and 0 < reset <= 253402300799 else None,
        })
    return windows


def _read_limits(binary: str, home: Path, scratch: Path) -> object:
    # App Server does not have exec's --ignore-user-config. Use a directory without
    # project configuration, and override user-level routing and startup integrations.
    settings = (
        f"chatgpt_base_url={json.dumps(_CHATGPT_BACKEND)}",
        'model_provider="openai"', 'forced_login_method="chatgpt"', 'cli_auth_credentials_store="auto"',
        'features.hooks=false', 'features.plugins=false', 'features.apps=false', 'features.memories=false',
        'features.respect_system_proxy=false', 'features.system_proxy_fallback=false', 'mcp_servers={}',
        'analytics.enabled=false', 'feedback.enabled=false', 'check_for_update_on_startup=false',
        'otel.exporter="none"', 'otel.trace_exporter="none"', 'otel.metrics_exporter="none"',
        # Keep existing CLI state: a new SQLite home reindexes all saved sessions at startup.
        f"log_dir={json.dumps(str(scratch))}",
    )
    argv = [binary, "app-server", "--stdio", "--strict-config"]
    for setting in settings:
        argv.extend(("-c", setting))

    deadline = time.monotonic() + _RPC_TIMEOUT
    with subprocess.Popen(argv, cwd=scratch, env=_env_for(binary, _personal_codex_env(home)),
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          start_new_session=True) as proc:
        assert proc.stdin is not None and proc.stdout is not None
        buffer = b""
        received = 0

        def send(message: dict) -> None:
            proc.stdin.write(json.dumps(message).encode("utf-8") + b"\n")
            proc.stdin.flush()

        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)

                def response(request_id: int) -> object:
                    nonlocal buffer, received
                    while time.monotonic() < deadline:
                        line, separator, remainder = buffer.partition(b"\n")
                        if separator:
                            buffer = remainder
                            message = json.loads(line)
                            if (isinstance(message, dict) and type(message.get("id")) is int
                                    and message["id"] == request_id and "method" not in message):
                                if "error" in message or "result" not in message:
                                    raise PersonalCodexUsageUnavailable(_UNAVAILABLE)
                                return message["result"]
                            continue
                        if not selector.select(max(0, deadline - time.monotonic())):
                            break
                        chunk = os.read(proc.stdout.fileno(), 16 * 1024)
                        received += len(chunk)
                        if not chunk or received > _OUTPUT_LIMIT:
                            break
                        buffer += chunk
                    raise PersonalCodexUsageUnavailable(_UNAVAILABLE)

                send({"id": 1, "method": "initialize", "params": {
                    "clientInfo": {"name": "vortoone", "version": "1"},
                }})
                response(1)
                send({"method": "initialized"})
                send({"id": 2, "method": "account/rateLimits/read"})
                return response(2)
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                _kill_group(proc)
                proc.wait()


def personal_codex_usage() -> PersonalCodexUsage:
    """Query the local ChatGPT session and return only sanitized general quota windows."""
    if sys.platform != "darwin" or worker_home() is not None:
        raise PersonalCodexUsageUnavailable("请在运行 Codex 的 Mac 上查看用量")
    binary = _personal_codex_binary()
    if binary is None:
        raise PersonalCodexUsageUnavailable("这台 Mac 上还没有安装官方 Codex CLI")
    try:
        home = codex_home().expanduser().resolve()
        status = _personal_codex_login(binary, Path("/"), home)
        if status == "signed_out":
            raise PersonalCodexUsageUnavailable("请先在本机的官方 Codex 中用 ChatGPT 账号登录")
        if status != "ready":
            raise PersonalCodexUsageUnavailable(_UNAVAILABLE)
        with tempfile.TemporaryDirectory(prefix="vortoone-codex-usage-") as folder:
            result = _read_limits(binary, home, Path(folder).resolve())
        return {"windows": _windows(result)}
    except PersonalCodexUsageUnavailable:
        raise
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired):
        raise PersonalCodexUsageUnavailable(_UNAVAILABLE) from None
