"""外部执行者：在本机运行 Codex CLI 或 Claude Code CLI，并把事件折成共同执行报告。

调用方是任务小组里用本机 CLI 的开发 agent（`team_engines`）和主人的个人 Codex 私聊。
隔离 dev 流水线的「实现 / 审查」角色表与它的实验开关
随流水线退役，已于 2026-12-04 删除。

配置（只认主进程环境变量，不读仓库文件——能改仓库的不该能换执行者）::

    VORTOONE_EXTERNAL_WORKER_TIMEOUT=1800        # 单次运行秒数，超时杀整个进程组
    VORTOONE_CODEX_BIN / VORTOONE_CLAUDE_BIN    # 可选：CLI 路径（缺省走 PATH）
    VORTOONE_WORKER_HOME=~/.vortoone/workers    # 常驻模式：CLI 用这里的专用登录与配置

两种模式（别混）：
- **本机模式**（没设 VORTOONE_WORKER_HOME）：Desktop / 终端在你自己的电脑上跑，CLI 用你的个人
  登录，并透传你个人配置里的模型选择。
- **常驻模式**（设了 VORTOONE_WORKER_HOME）：常驻电脑上的服务。CLI 只用该目录下的专用登录与配置
  （`codex/` 作 CODEX_HOME、`claude/` 作 CLAUDE_CONFIG_DIR），不碰服务账号 home 下任何人的个人配置。
  用 `vc workers login codex|claude` 登录进去。

安全边界（改之前先读 docs/MODEL_ROUTING.md「外部执行者」）：
- 可写只在调用方给的工作目录里；只读运行不给写工具。
- 永不拼 `--dangerously-*` / `danger-full-access` / `bypassPermissions`；显式参数覆盖用户级放宽。
- 子进程环境走 `sandbox.policy.child_env()`，再剥 GitHub 令牌：交付由 VortoOne 做，执行者不 push。
- unattended 档位 fail-closed；事件里出现联网动作就把本回合标污点。
- 不继承个人配置里的 hooks / 插件 / 记忆 / 通知 / MCP / 权限放宽，只透传「用哪个模型、哪家服务」：
  Codex 用 `--ignore-user-config` 再按白名单回填 model / model_provider；Claude 只加载 local 级
  settings，再从用户 settings.json 回填 `model` 与 `env`（第三方模型通常配在这里）。
- 一次性运行不存会话：Codex `--ephemeral`、Claude `--no-session-persistence`。本机个人 Codex 的
  私聊可由可信调用方明确请求保存和续接。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Optional, TypedDict

from src.agents.codex_activity import STAGE_MARKER, activity as codex_activity, stage_messages
from src.agents.backends.execution import (
    ExecutionActivity, ExecutionFailure, ExecutionProgress, ExecutionRef, ExecutionResult, ExecutionSnapshot,
    ExecutionState, ExecutionUsage, new_run_id, process_instance,
)

logger = logging.getLogger(__name__)

WORKERS = ("codex", "claude")
TIMEOUT_ENV = "VORTOONE_EXTERNAL_WORKER_TIMEOUT"
DEFAULT_TIMEOUT = 1800
# 交付（push / 开 PR）只由 VortoOne 做；外部执行者拿不到仓库写令牌。
_EXTRA_STRIPPED = frozenset({"GITHUB_TOKEN", "GH_TOKEN", "GH_ENTERPRISE_TOKEN"})
_CLAUDE_READ_TOOLS = ("Read", "Glob", "Grep", "Bash(python -m pytest *)", "Bash(pytest *)")
_CLAUDE_WRITE_TOOLS = ("Edit", "Write", "MultiEdit")
# 放行规则里的文件工具一律带上路径，只限工作目录（cwd）。不带路径的 `Read` 等于允许读任何路径：
# 2026-11-16 本机实测（Claude Code 2.1.326，dontAsk）：放行 `Read` 时它读到了 cwd 以外的文件，
# 放行 `Read(./**)` 时同一个文件被拒、cwd 里的照常读；写也一样。
_CLAUDE_FILE_TOOLS = frozenset({"Read", "Glob", "Grep", *_CLAUDE_WRITE_TOOLS})


def _claude_rule(tool: str) -> str:
    return f"{tool}(./**)" if tool in _CLAUDE_FILE_TOOLS else tool
_CLAUDE_NETWORK_TOOLS = frozenset({"WebFetch", "WebSearch"})
# 模型名只收这种形状：argv 里一个以 - 开头的值会被 CLI 当成参数，能借此打开别的开关
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,79}")


def model_args(worker: str, model: str) -> list[str]:
    """登记在 agent 上的模型 → CLI 参数。空的不加（用 CLI 自己的默认）；形状不对的拒绝。"""
    if not model:
        return []
    if not _MODEL.fullmatch(model):
        raise ValueError(f"模型名称无效：{model!r}")
    return ["-m", model] if worker == "codex" else ["--model", model]
_TAIL = 2000
PERSONAL_CODEX_SESSION_BUSY_MESSAGE = (
    "另一个 Codex 进程仍在使用这条会话。若已关窗口，请完全退出 ChatGPT 桌面应用，再回 VortoOne 重试"
)


class ExternalWorkerError(RuntimeError):
    """外部 CLI 没有给出可用结果（找不到命令、超时、非零退出、事件报错）。"""


@dataclass
class WorkerEvent:
    kind: str                 # session | message | command | file | tool | usage | error | result | activity
    text: str = ""
    data: dict = field(default_factory=dict)
    activity: tuple[str, str] | None = None


@dataclass
class WorkerRun:
    worker: str
    session_id: str = ""
    final_text: str = ""
    events: list = field(default_factory=list)
    error: str = ""
    exit_code: Optional[int] = None
    used_network: bool = False
    rate_limited: bool = False
    rate_limit_info: dict = field(default_factory=dict)
    cost_usd: Optional[float] = None
    usage: dict = field(default_factory=dict)
    run_id: str = field(default_factory=new_run_id)
    instance_id: str = field(default_factory=lambda: process_instance("external-cli"))
    observed_at: float = field(default_factory=time.time)
    started: bool = False
    failure_code: str = ""
    cancel_requested: bool = False
    task_id: str = ""
    identity_scope: str = "process"
    resolved_model: str = ""
    resolved_effort: str = ""
    engine_started_at: float | None = None
    first_output_at: float | None = None
    engine_finished_at: float | None = None
    activities: tuple[ExecutionActivity, ...] = ()
    report_error_code: str = ""  # More specific display category, independent from retry policy.
    reported_stage: str = ""

    @property
    def execution_report(self) -> ExecutionSnapshot:
        state = ((ExecutionState.CANCELLED if self.exit_code is not None else ExecutionState.UNKNOWN) if self.cancel_requested
                 else ExecutionState.FINISHED if not self.error and self.exit_code == 0
                 else ExecutionState.FAILED if self.exit_code is not None or (self.error and not self.started)
                 else ExecutionState.RUNNING if self.started else ExecutionState.QUEUED)
        ref = ExecutionRef(self.worker, self.instance_id, self.run_id, session_id=self.session_id,
                           task_id=self.task_id, scope=self.identity_scope)
        code = "rate_limited" if self.rate_limited else self.report_error_code or self.failure_code or "backend_error"
        error = (ExecutionFailure(code,
                 self.error, effect="possible" if self.started else "not_started") if self.error else None)
        result = (ExecutionResult(self.final_text, usage=ExecutionUsage.reported(self.usage, self.cost_usd))
                  if self.final_text or state == ExecutionState.FINISHED else None)
        latest = describe_event(self.worker, self.events[-1]) if self.events else ""
        native = f"exit:{self.exit_code}"
        if self.worker == "codex" and state == ExecutionState.RUNNING and self.events:
            # The UI can report a file event without parsing a translated summary or exposing paths.
            native = "file_change" if any(e.kind == "file" for e in self.events) else "turn_in_progress"
        activities = self.activities
        if state != ExecutionState.RUNNING:
            activities = tuple(step for step in activities if step.state != "active")
        return ExecutionSnapshot(ref, state, self.observed_at, native_state=native,
            progress=ExecutionProgress(latest, engine_started_at=self.engine_started_at,
                first_output_at=self.first_output_at, engine_finished_at=self.engine_finished_at, activities=activities,
                reported_stage=self.reported_stage if not self.error and not self.cancel_requested else ""),
            result=result, error=error,
            features=frozenset({"result.text", "progress.events", "usage.reported"}))

    @property
    def ok(self) -> bool:
        return not self.error and self.exit_code == 0


# ── 配置 ──────────────────────────────────────────────────────────────────

def worker_timeout() -> int:
    try:
        value = int(os.getenv(TIMEOUT_ENV, "") or DEFAULT_TIMEOUT)
    except ValueError:
        return DEFAULT_TIMEOUT
    return value if value > 0 else DEFAULT_TIMEOUT


def _search_dirs() -> list[Path]:
    """PATH 之外的常见安装位置：从 Dock 启动的 Desktop、systemd 服务都拿不到登录 shell 的 PATH。"""
    home = Path.home()
    dirs = [home / sub for sub in (".local/bin", ".npm-global/bin", ".bun/bin", ".volta/bin", ".claude/local")]
    nvm = home / ".nvm" / "versions" / "node"
    try:
        dirs += sorted((p / "bin" for p in nvm.iterdir()), reverse=True)   # 新版本优先
    except OSError:
        pass
    return dirs + [Path("/opt/homebrew/bin"), Path("/usr/local/bin")]


def worker_binary(worker: str) -> Optional[str]:
    override = os.getenv(f"VORTOONE_{worker.upper()}_BIN", "").strip()
    if override:
        return override
    found = shutil.which(worker)
    if found:
        return found
    for directory in _search_dirs():
        candidate = directory / worker
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _env_for(binary: Optional[str], env: dict[str, str]) -> dict[str, str]:
    """CLI 所在目录放到 PATH 最前：nvm 装的 codex 是 `#!/usr/bin/env node`，靠同目录的 node 启动。"""
    if not binary:
        return env
    directory = str(Path(binary).parent)
    path = env.get("PATH", "")
    if directory in path.split(os.pathsep):
        return env
    return {**env, "PATH": directory + (os.pathsep + path if path else "")}


def worker_env() -> dict[str, str]:
    from src.sandbox.policy import child_env
    env = {k: v for k, v in child_env().items() if k not in _EXTRA_STRIPPED}
    return {**env, **mode_env()}


# ── 个人配置透传（只透传模型选择） ─────────────────────────────────────────

_CODEX_PASSTHROUGH = ("model", "model_reasoning_effort", "model_provider", "service_tier")
_SAFE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _toml_value(value: Any) -> Optional[str]:
    """把配置值写回 `-c key=value` 能解析的 TOML 字面量；不认识的类型返回 None（跳过，不猜）。"""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        items = [_toml_value(v) for v in value]
        return None if any(i is None for i in items) else "[" + ", ".join(items) + "]"  # type: ignore[arg-type]
    if isinstance(value, dict):
        parts = []
        for key, item in value.items():
            rendered = _toml_value(item)
            if rendered is None:
                return None
            parts.append(f"{json.dumps(str(key), ensure_ascii=False)} = {rendered}")
        return "{ " + ", ".join(parts) + " }"
    return None


WORKER_HOME_ENV = "VORTOONE_WORKER_HOME"


def worker_home() -> Optional[Path]:
    """常驻模式的专用目录；本机模式返回 None。"""
    raw = os.getenv(WORKER_HOME_ENV, "").strip()
    return Path(raw).expanduser() if raw else None


def worker_mode() -> str:
    return "resident" if worker_home() is not None else "local"


def codex_home() -> Path:
    home = worker_home()
    if home is not None:
        return home / "codex"
    return Path(os.getenv("CODEX_HOME") or Path.home() / ".codex")


def codex_user_overrides(config_path: Optional[Path] = None) -> list[str]:
    """从用户 config.toml 只取模型选择（含所选第三方 provider 的定义），拼成 `-c` 参数。"""
    path = config_path or codex_home() / "config.toml"
    try:
        try:
            import tomllib                      # type: ignore[import-not-found]
        except ModuleNotFoundError:             # Python 3.10
            import tomli as tomllib             # type: ignore[no-redef]
        config = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, ModuleNotFoundError):
        return []
    args: list[str] = []
    for key in _CODEX_PASSTHROUGH:
        rendered = _toml_value(config.get(key)) if key in config else None
        if rendered is not None:
            args += ["-c", f"{key}={rendered}"]
    provider = config.get("model_provider")
    table = (config.get("model_providers") or {}).get(provider) if isinstance(provider, str) else None
    if isinstance(table, dict) and _SAFE_KEY.match(provider or ""):
        for key, value in table.items():
            rendered = _toml_value(value)
            if rendered is not None and _SAFE_KEY.match(str(key)):
                args += ["-c", f"model_providers.{provider}.{key}={rendered}"]
    return args


def claude_config_dir() -> Path:
    home = worker_home()
    if home is not None:
        return home / "claude"
    return Path(os.getenv("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def claude_settings_path() -> Path:
    return claude_config_dir() / "settings.json"


def mode_env() -> dict[str, str]:
    """常驻模式下把两个 CLI 指到专用目录（不存在就建，权限 0700）；本机模式不改。"""
    if worker_home() is None:
        return {}
    env = {}
    for key, path in (("CODEX_HOME", codex_home()), ("CLAUDE_CONFIG_DIR", claude_config_dir())):
        path.mkdir(parents=True, exist_ok=True)
        try:
            path.chmod(0o700)
        except OSError:
            pass
        env[key] = str(path)
    return env


def claude_user_settings(settings_path: Optional[Path] = None) -> tuple[list[str], dict[str, str]]:
    """从用户 settings.json 只取 `model`（→ --model）与 `env`（→ 子进程环境，不进 argv）。

    第三方模型（ANTHROPIC_BASE_URL / ANTHROPIC_AUTH_TOKEN / ANTHROPIC_MODEL…）通常就配在 `env` 里；
    hooks、插件、权限放宽仍然不加载。`apiKeyHelper` 是取凭据的命令，按原样交给 --settings。
    """
    try:
        settings = json.loads((settings_path or claude_settings_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], {}
    if not isinstance(settings, dict):
        return [], {}
    args: list[str] = []
    model = settings.get("model")
    if isinstance(model, str) and model.strip():
        args += ["--model", model.strip()]
    helper = settings.get("apiKeyHelper")
    if isinstance(helper, str) and helper.strip():
        args += ["--settings", json.dumps({"apiKeyHelper": helper.strip()}, ensure_ascii=False)]
    raw_env = settings.get("env") if isinstance(settings.get("env"), dict) else {}
    env = {str(k): str(v) for k, v in raw_env.items()
           if _ENV_NAME.match(str(k)) and isinstance(v, (str, int, float, bool))}
    return args, env


def user_config(worker: str) -> tuple[list[str], dict[str, str]]:
    """(额外 argv, 额外环境)。环境里同样剥掉交付令牌：个人配置不能把 push 能力带回来。"""
    if worker == "codex":
        return codex_user_overrides(), {}
    args, env = claude_user_settings()
    from src.sandbox.policy import is_stripped_env
    return args, {k: v for k, v in env.items() if k not in _EXTRA_STRIPPED and not is_stripped_env(k)}


# ── 命令行 ────────────────────────────────────────────────────────────────

def _session_args(session: Optional[tuple[str, bool]]) -> list[str]:
    """(会话 id, 是否接着上次) → Claude 的参数；不给就不存会话。"""
    if session is None:
        return ["--no-session-persistence"]
    session_id, resume = session
    if not _SESSION_ID.fullmatch(str(session_id)):
        raise ValueError("会话 id 不对")
    return ["--resume", session_id] if resume else ["--session-id", session_id]


def build_argv(worker: str, *, cwd: str, write: bool, system: str = "",
               binary: str = "", extra: tuple[str, ...] | list[str] = (), commands: bool = True,
               only_tools: Optional[tuple[str, ...]] = None,
               session: Optional[tuple[str, bool]] = None,
               mcp: Optional[tuple[str, tuple[str, ...]]] = None) -> list[str]:
    """拼一次无头运行的 argv。权限只由这里的显式参数决定，不继承用户级放宽。

    提示词一律走 stdin（见 `stdin_text`）：审查提示词带整份 diff，放进 argv 会撞 ARG_MAX。
    commands=False：Claude Code 不给任何 Bash（连 pytest 也不给）。
    only_tools（只对 Claude）：内置工具只开这几样（`--tools`），放行也只放这几样；空元组是一样都不开。
    给了它，write / commands 就不再起作用。Codex 没有关掉命令的开关，它的命令
    只在它自己的沙箱里跑：写只限 cwd，网络显式关掉。
    session（只对 Claude）：(会话 id, 是否接着上次)。不给就一轮一清（--no-session-persistence）。
    mcp（只对 Claude，ADR-038 团队工具）：(--mcp-config 文件路径, 放行的 mcp__… 工具名)。仍带 --strict-mcp-config，
    只加载这一个；放行名单只收 ``mcp__vortoone_team__`` 开头的名字。
    """
    if mcp is not None:
        path, rules = mcp
        if worker != "claude" or only_tools is not None:
            raise ValueError("团队工具目前只接 Claude Code 的一般运行")
        if not path or path.startswith("-") or not rules or any(
                not re.fullmatch(r"mcp__vortoone_team__[a-z_]{1,40}", rule) for rule in rules):
            raise ValueError("团队工具的 MCP 配置不对")
    if worker == "codex" and session is not None:
        raise ValueError("Codex 不接着会话跑")
    if worker == "codex":
        return [binary or "codex", "exec", "--json", "--ignore-user-config", "--ephemeral",
                "-s", "workspace-write" if write else "read-only",
                "-c", "sandbox_workspace_write.network_access=false",
                "-C", cwd, "-c", "mcp_servers={}", *extra, "-"]
    if worker == "claude" and only_tools is not None:
        unknown = set(only_tools) - _CLAUDE_NETWORK_TOOLS
        if unknown:                        # 简单版只开联网的两样；文件、命令工具不从这里开
            raise ValueError(f"不能这样开 Claude 的工具：{sorted(unknown)}")
        argv = [binary or "claude", "-p", "--output-format", "stream-json", "--verbose",
                "--permission-mode", "dontAsk", "--permission-prompts", "none",
                "--setting-sources", "local", "--strict-mcp-config", *_session_args(session),
                *extra, "--tools", ",".join(only_tools)]
        if system.strip():
            argv += ["--append-system-prompt", system.strip()]
        return argv + (["--allowedTools", *only_tools] if only_tools else [])
    if worker == "claude":
        reads = _CLAUDE_READ_TOOLS if commands else tuple(t for t in _CLAUDE_READ_TOOLS if not t.startswith("Bash"))
        tools = reads + (_CLAUDE_WRITE_TOOLS if write else ())
        argv = [binary or "claude", "-p", "--output-format", "stream-json", "--verbose",
                "--permission-mode", "dontAsk", "--permission-prompts", "none",
                "--setting-sources", "local", "--strict-mcp-config", *_session_args(session),
                *extra]
        if system.strip():
            argv += ["--append-system-prompt", system.strip()]
        if mcp is not None:
            argv += ["--mcp-config", mcp[0]]
        return argv + ["--allowedTools", *(_claude_rule(tool) for tool in tools), *(mcp[1] if mcp else ())]
    raise ValueError(f"未知外部执行者 {worker!r}")


_SESSION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def stdin_text(worker: str, prompt: str, system: str = "") -> str:
    """Codex 没有追加系统提示的参数，规则拼在提示词前；Claude 的规则走 --append-system-prompt。"""
    if worker == "codex" and system.strip():
        return f"{system.strip()}\n\n---\n\n{prompt}"
    return prompt


# ── 事件解析 ──────────────────────────────────────────────────────────────

def parse_codex_event(obj: dict) -> list[WorkerEvent]:
    kind = obj.get("type")
    if kind == "thread.started":
        return [WorkerEvent("session", data={"session_id": str(obj.get("thread_id") or "")})]
    if kind == "turn.completed":
        return [WorkerEvent("usage", data=dict(obj.get("usage") or {}))]
    if kind in ("turn.failed", "error"):
        err = obj.get("error") if isinstance(obj.get("error"), dict) else {}
        return [WorkerEvent("error", str(err.get("message") or obj.get("message") or kind))]
    item = obj.get("item")
    if kind not in ("item.started", "item.completed") or not isinstance(item, dict):
        return []
    activity = codex_activity(item, started=kind == "item.started")
    if kind == "item.started":
        return [WorkerEvent("activity", activity=activity)] if activity else []
    itype = item.get("type")
    if itype == "agent_message":
        return [WorkerEvent("message", str(item.get("text") or ""))]
    if itype == "command_execution":
        return [WorkerEvent("command", str(item.get("command") or ""),
                            {"exit_code": item.get("exit_code"),
                             "output": str(item.get("aggregated_output") or "")[-_TAIL:]}, activity)]
    if itype == "file_change":
        changes = item.get("changes")
        paths = [str(c.get("path") or "") for c in changes if isinstance(c, dict)] if isinstance(changes, list) else []
        return [WorkerEvent("file", ", ".join(paths), {"paths": paths}, activity)]
    if itype == "web_search":
        return [WorkerEvent("tool", str(item.get("query") or "web_search"), {"network": True}, activity)]
    if itype == "mcp_tool_call":
        return [WorkerEvent("tool", f"{item.get('server')}.{item.get('tool')}", {"network": True}, activity)]
    if itype == "error":
        return [WorkerEvent("error", str(item.get("message") or "error"))]
    return []


def parse_claude_event(obj: dict) -> list[WorkerEvent]:
    kind = obj.get("type")
    if kind == "system" and obj.get("subtype") == "init":
        return [WorkerEvent("session", data={"session_id": str(obj.get("session_id") or "")})]
    if kind == "assistant":
        events = []
        for block in (obj.get("message") or {}).get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and block.get("text"):
                events.append(WorkerEvent("message", str(block["text"])))
            elif block.get("type") == "tool_use":
                name = str(block.get("name") or "")
                args = block.get("input") or {}
                detail = args.get("command") or args.get("file_path") or args.get("pattern") or ""
                network = name in _CLAUDE_NETWORK_TOOLS or name.startswith("mcp__")
                if name in _CLAUDE_WRITE_TOOLS:
                    events.append(WorkerEvent("file", str(detail), {"paths": [str(detail)]}))
                elif name == "Bash":
                    events.append(WorkerEvent("command", str(detail)))
                else:
                    events.append(WorkerEvent("tool", f"{name} {detail}".strip(), {"network": network}))
        return events
    if kind == "rate_limit_event":
        info = obj.get("rate_limit_info") if isinstance(obj.get("rate_limit_info"), dict) else {}
        if str(info.get("status") or "").lower() == "rejected":
            return [WorkerEvent("error", "订阅额度已用完（rate limit rejected）", {"rate_limited": True, "rate_limit_info": info})]
        if info:
            return [WorkerEvent("rate_limit", "", {"rate_limit_info": info})]
        return []
    if kind == "result":
        data = {"session_id": str(obj.get("session_id") or ""), "subtype": obj.get("subtype"),
                "cost_usd": obj.get("total_cost_usd"), "usage": obj.get("usage") or {},
                "denials": obj.get("permission_denials") or []}
        if obj.get("is_error") or obj.get("subtype") != "success":
            # 具体原因在 errors 里（例如要接的会话找不到了）；subtype 只是 error_during_execution 这类笼统的词
            errors = "; ".join(str(e) for e in obj.get("errors") or [] if e)
            return [WorkerEvent("error", str(obj.get("result") or errors or obj.get("subtype") or "error"), data)]
        return [WorkerEvent("result", str(obj.get("result") or ""), data)]
    return []


_PARSERS = {"codex": parse_codex_event, "claude": parse_claude_event}


def fold_event(run: WorkerRun, event: WorkerEvent) -> None:
    """把一条事件并进运行结果（纯函数式累积，便于离线测试）。"""
    run.observed_at = time.time()
    if run.worker == "codex" and event.activity:
        step = ExecutionActivity(*event.activity, at=run.observed_at)
        # Only claim the latest currently observed action. Repeated tools of the
        # same kind collapse without suppressing a change in outcome.
        previous = tuple(a for a in run.activities if a.state != "active" and a.at <= step.at)
        if previous and (previous[-1].kind, previous[-1].state) == event.activity:
            previous = previous[:-1]
        run.activities = (*previous[-4:], step)
    if event.kind == "activity":
        return  # No command output, side effect, or token has been observed yet.
    run.events.append(event)
    # Use only parsed, accepted output. A CLI can emit a handshake, retry or usage without doing work.
    if run.started and run.first_output_at is None and (event.kind in {"command", "file", "tool"}
            or (event.kind in {"message", "result"} and event.text.strip())):
        run.first_output_at = run.observed_at
    if event.kind == "session" and event.data.get("session_id"):
        run.session_id = event.data["session_id"]
    elif event.kind == "message" and event.text.strip():
        run.final_text = event.text           # Codex：最后一条 agent_message 即结论
    elif event.kind == "result":
        run.final_text = event.text or run.final_text
        run.session_id = event.data.get("session_id") or run.session_id
        run.cost_usd = event.data.get("cost_usd")
        run.usage = dict(event.data.get("usage") or {})
    elif event.kind == "usage":
        run.usage = dict(event.data)
    elif event.kind == "error":
        run.error = event.text or "外部执行者报错"
        if run.worker == "codex":
            run.report_error_code = next((key for key in ("model_unavailable", "login_required")
                                          if event.data.get(key) is True), "")
            if event.data.get("usage_limit_reached") is True:
                run.report_error_code = "rate_limited"
        if event.data.get("session_id"):
            run.session_id = event.data["session_id"]
    if event.data.get("network"):
        run.used_network = True
    if event.data.get("rate_limited"):
        run.rate_limited = True
    if isinstance(event.data.get("rate_limit_info"), dict) and event.data["rate_limit_info"]:
        run.rate_limit_info = dict(event.data["rate_limit_info"])


# ── 运行 ──────────────────────────────────────────────────────────────────

def _kill_group(proc: asyncio.subprocess.Process) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass


def _worker_run(worker: str, execution_ref: ExecutionRef | None,
                on_snapshot: Optional[Callable[[ExecutionSnapshot], Any]]) -> tuple[WorkerRun, Callable[[], None]]:
    run = WorkerRun(worker)
    if execution_ref is not None:
        if not isinstance(execution_ref, ExecutionRef) or execution_ref.backend_id != worker or execution_ref.session_id or execution_ref.turn_id:
            raise ValueError("CLI execution identity must match its worker and a new session")
        run.run_id, run.instance_id = execution_ref.run_id, execution_ref.instance_id
        run.task_id, run.identity_scope = execution_ref.task_id, execution_ref.scope

    def publish() -> None:
        if on_snapshot is not None:
            try:
                on_snapshot(run.execution_report)
            except Exception:  # Observation failures never change execution.
                logger.debug("外部执行者快照回调出错", exc_info=True)

    publish()
    return run, publish


async def run_worker(worker: str, prompt: str, cwd: str, *, write: bool, system: str = "",
                     on_event: Optional[Callable[[WorkerEvent], Any]] = None,
                     timeout: Optional[int] = None, execution_ref: ExecutionRef | None = None,
                     on_snapshot: Optional[Callable[[ExecutionSnapshot], Any]] = None,
                     commands: bool = True, model: str = "",
                     only_tools: Optional[tuple[str, ...]] = None,
                     session: Optional[tuple[str, bool]] = None,
                     context_tokens: Optional[int] = None,
                     mcp: Optional[tuple[str, tuple[str, ...]]] = None) -> WorkerRun:
    """跑一次外部 CLI，逐行解析 JSONL 事件。失败如实写进 `WorkerRun.error`，不抛。

    model 给了就覆盖个人配置里的模型（登记在 agent 上的那个）；commands、session 见 `build_argv`。
    context_tokens（只对 Claude）：读到这么多就由 Claude Code 自己压缩（CLAUDE_CODE_AUTO_COMPACT_WINDOW），
    盖过个人配置里的同名设置。"""
    run, publish = _worker_run(worker, execution_ref, on_snapshot)
    binary = worker_binary(worker)
    if not binary:
        run.error = f"找不到 {worker} 命令：请先安装并登录，或设置 VORTOONE_{worker.upper()}_BIN"
        run.failure_code = "unavailable"
        publish()
        return run
    extra, extra_env = user_config(worker)
    try:
        chosen = model_args(worker, model)
    except ValueError as error:
        run.error, run.failure_code = str(error), "invalid_request"
        publish()
        return run
    try:
        argv = build_argv(worker, cwd=cwd, write=write, system=system, binary=binary, extra=[*extra, *chosen],
                          commands=commands, only_tools=only_tools, session=session, mcp=mcp)
        if context_tokens is not None:
            if worker != "claude" or not isinstance(context_tokens, int) or not 50_000 <= context_tokens <= 10_000_000:
                raise ValueError("上下文上限只给 Claude，且要在 5 万到 1000 万 token 之间")
            extra_env = {**extra_env, "CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(context_tokens)}
    except ValueError as error:
        run.error, run.failure_code = str(error), "invalid_request"
        publish()
        return run
    return await _run_worker_process(run, argv, {**worker_env(), **extra_env}, prompt, cwd,
                                     system=system, publish=publish, timeout=timeout, on_event=on_event)


async def _run_worker_process(run: WorkerRun, argv: list[str], env: dict[str, str], prompt: str,
                              cwd: str, *, system: str, publish: Callable[[], None], timeout: Optional[int],
                              on_event: Optional[Callable[[WorkerEvent], Any]],
                              private_diagnostics: bool = False,
                              durable_codex_session: str | None = None,
                              channel_stages: dict[str, str] | None = None) -> WorkerRun:
    worker = run.worker
    parse = _PARSERS[worker]
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=cwd, env=_env_for(argv[0], env), stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        start_new_session=True, limit=16 * 1024 * 1024)
    run.started = True
    run.engine_started_at = run.observed_at = time.time()
    publish()
    stderr_chunks: list[bytes] = []
    pending_codex_error: Optional[WorkerEvent] = None
    codex_turn_completed = False

    async def _drain_stderr():
        assert proc.stderr is not None
        while chunk := await proc.stderr.read(65536):
            stderr_chunks.append(chunk)
            if sum(map(len, stderr_chunks)) > 64 * 1024:
                stderr_chunks.pop(0)

    async def _read_stdout():
        nonlocal pending_codex_error, codex_turn_completed
        assert proc.stdout is not None
        while line := await proc.stdout.readline():
            try:
                obj = json.loads(line)
            except ValueError:
                continue                       # 非 JSON 行（横幅/日志）不算事件
            if not isinstance(obj, dict):
                continue
            kind = obj.get("type")
            if durable_codex_session is not None:
                if kind == "thread.started":
                    observed = obj.get("thread_id")
                    expected = durable_codex_session or run.session_id
                    if (not isinstance(observed, str) or not _SESSION_ID.fullmatch(observed)
                            or (expected and observed != expected)):
                        run.session_id = run.final_text = ""
                        run.events.clear()
                        run.activities = ()
                        run.reported_stage = ""
                        run.error = "本机 Codex 返回的会话身份无法确认"
                        run.failure_code = "session_identity"
                        _kill_group(proc)
                        return
                elif not run.session_id and kind not in ("error", "turn.failed"):
                    # Do not publish task output before the official CLI identifies its session.
                    continue
            if private_diagnostics and kind == "turn.completed":
                codex_turn_completed = True
                pending_codex_error = None
            for event in parse(obj):
                if channel_stages and event.kind == "message" and STAGE_MARKER in event.text:
                    # Reserved lines (including malformed or mixed ones) cannot be a final answer.
                    # Keep them outside event logs, first-output timing and callback consumers.
                    stage = channel_stages.get(event.text)
                    if stage and run.reported_stage != stage:
                        run.reported_stage = stage
                        run.observed_at = time.time()
                        publish()
                    continue
                if private_diagnostics:
                    if event.kind == "error":
                        detail = obj.get("error")
                        code = detail.get("code") if isinstance(detail, dict) else None
                        event = _personal_codex_error(event.text, code=code or obj.get("code"))
                        if pending_codex_error and event == _personal_codex_error(""):
                            previous = pending_codex_error.data
                            if previous.get("usage_limit_reached"):
                                # Keep the subscription diagnosis, never a retry's scheduling signal.
                                event = _personal_codex_error("", code="usage_limit_reached")
                            elif previous.get("model_unavailable") or previous.get("login_required"):
                                event = pending_codex_error
                        if kind != "turn.failed":
                            # The CLI emits retry notices as error events before a successful response.
                            pending_codex_error = event
                            continue
                    elif event.kind in ("tool", "command", "file"):
                        event = WorkerEvent(event.kind, "", {k: v for k, v in event.data.items()
                                                            if k in ("network", "exit_code")}, event.activity)
                fold_event(run, event)
                publish()
                if on_event is not None and event.kind != "activity":
                    try:
                        on_event(event)
                    except Exception:  # noqa: BLE001 —— 进度回调失败不影响运行
                        logger.debug("外部执行者进度回调出错", exc_info=True)

    async def _feed_stdin():
        assert proc.stdin is not None
        try:
            proc.stdin.write(stdin_text(worker, prompt, system).encode("utf-8"))
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass                               # 进程提前退出：以退出码与 stderr 为准
        finally:
            proc.stdin.close()

    stderr_task = asyncio.ensure_future(_drain_stderr())
    stdin_task = asyncio.ensure_future(_feed_stdin())
    async def _read_and_wait() -> int:
        await _read_stdout()
        return await proc.wait()

    try:
        run.exit_code = await asyncio.wait_for(_read_and_wait(), timeout or worker_timeout())
    except asyncio.TimeoutError:
        _kill_group(proc)
        await proc.wait()
        run.exit_code = proc.returncode
        run.error = f"{worker} 运行超时（{timeout or worker_timeout()} 秒），已终止"
        run.failure_code = "timeout"
    except asyncio.CancelledError:
        run.cancel_requested = True
        run.error, run.failure_code = "已请求取消本机 CLI", "cancel_requested"
        _kill_group(proc)
        if durable_codex_session is not None:
            await proc.wait()
        raise
    except OSError:
        if not private_diagnostics:
            raise
        _kill_group(proc)
        run.exit_code = await proc.wait()
        run.error, run.failure_code = "本机 Codex 运行中断", "process_io"
    finally:
        if proc.returncode is None:
            _kill_group(proc)
        else:
            run.engine_finished_at = time.time()
        for task in (stdin_task, stderr_task):
            try:
                await asyncio.wait_for(task, 5)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                task.cancel()
        if run.cancel_requested:
            run.exit_code = proc.returncode
            run.observed_at = time.time()
            publish()
    stderr_tail = b"".join(stderr_chunks).decode("utf-8", "replace").strip()[-_TAIL:] if run.exit_code else ""
    if durable_codex_session is not None and not run.session_id and not run.error:
        if durable_codex_session and f"no rollout found for thread id {durable_codex_session}" in stderr_tail:
            run.error, run.failure_code = "本机 Codex 已找不到这段会话", "session_lost"
        elif durable_codex_session and f"thread {durable_codex_session} already has an active writer" in stderr_tail:
            run.error, run.failure_code = PERSONAL_CODEX_SESSION_BUSY_MESSAGE, "session_busy"
        elif run.exit_code == 0:
            run.error, run.failure_code = "本机 Codex 没有返回可确认的会话身份", "session_identity"
    if private_diagnostics and not run.error and (run.exit_code != 0 or not codex_turn_completed):
        if pending_codex_error is not None:
            if pending_codex_error == _personal_codex_error("") and stderr_tail:
                diagnostic = _personal_codex_error(stderr_tail)
                if diagnostic.data.get("model_unavailable") or diagnostic.data.get("login_required"):
                    pending_codex_error = diagnostic
            fold_event(run, pending_codex_error)
        elif run.exit_code == 0:
            run.error = "本机 Codex 没有完成这一轮"
        run.failure_code = "process_exit" if run.exit_code != 0 else "incomplete_turn"
    if not run.error and run.exit_code != 0:
        if private_diagnostics:
            fold_event(run, _personal_codex_error(stderr_tail))
        else:
            run.error = f"{worker} 退出码 {run.exit_code}" + (f"：{stderr_tail}" if stderr_tail else "")
        run.failure_code = "process_exit"
    run.observed_at = time.time()
    publish()
    logger.info("外部执行者 %s 结束：exit=%s session=%s cost=%s error=%s",
                worker, run.exit_code, run.session_id, run.cost_usd, run.error[:200])
    return run


_PERSONAL_CODEX_VERSION = re.compile(r"codex-cli (([0-9]{1,5})\.([0-9]{1,5})\.[0-9]{1,5})")
_PERSONAL_CODEX_PROFILE = "vortoone_personal_project"
_PERSONAL_CODEX_PROBE_TIMEOUT = 8
_PERSONAL_CODEX_STATUS_LOCK = threading.RLock()
_PERSONAL_CODEX_MODELS_LOCK = threading.Lock()
_PERSONAL_CODEX_SESSIONS_LOCK = threading.Lock()
_personal_codex_resuming: set[str] = set()
_CodexBinaryKey = tuple[str, int, int, int, int]
_personal_codex_cached_status: tuple[tuple[_CodexBinaryKey, str], float, str, str | None] | None = None
_PERSONAL_CODEX_EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"})
_personal_codex_cached_models: tuple[_CodexBinaryKey, float, dict[str, tuple[str, tuple[str, ...], str]]] | None = None
_PERSONAL_CODEX_ERRORS = {
    "missing": "这台 Mac 上还没有安装官方 Codex CLI",
    "signed_out": "请在这台 Mac 的官方 Codex 中用 ChatGPT 账号登录",
    "unsupported": "这台电脑无法验证 Codex 的本机项目隔离，请更新官方 Codex CLI",
}


class PersonalCodexModel(TypedDict):
    id: str
    label: str
    efforts: list[str]
    defaultEffort: str


def _personal_codex_env(home: Path) -> dict[str, str]:
    # Only the official client gets its authentication namespace. No inherited API keys,
    # credential or endpoint overrides, proxy settings, or language-runtime injection.
    env = {key: os.environ[key] for key in ("HOME", "LANG", "LC_ALL", "LOGNAME", "USER") if key in os.environ}
    return {**env, "PATH": os.defpath, "CODEX_HOME": str(home)}


def _personal_codex_binary() -> str | None:
    binary = worker_binary("codex")
    return binary if binary and os.path.isabs(binary) else None


def _personal_codex_check(argv: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[bytes]:
    with subprocess.Popen(argv, cwd=cwd, env=_env_for(argv[0], env), stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=_PERSONAL_CODEX_PROBE_TIMEOUT)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            proc.wait()
            raise
    return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)


def _codex_binary_key(binary: str) -> _CodexBinaryKey | None:
    try:
        stat = os.stat(binary)
    except OSError:
        return None
    return binary, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


_MAC_CODEX = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
_OPENAI_CODEX_REQUIREMENT = (
    '=anchor apple generic and identifier "codex" and certificate leaf[subject.OU] = "2DC432GLL2"'
    ' and certificate leaf[field.1.2.840.113635.100.6.1.13] exists'
)


def _exec_version(binary: str, scratch: Path) -> tuple[int, ...]:
    version = _personal_codex_check([binary, "--version"], scratch, _personal_codex_env(scratch))
    match = _PERSONAL_CODEX_VERSION.fullmatch(version.stdout.decode("ascii", "replace").strip())
    if version.returncode or not match or match[2] != "0" or int(match[3]) < 172:
        return ()
    return tuple(int(part) for part in match[1].split("."))


@lru_cache(maxsize=4)
def _prefer_mac_codex(candidate: _CodexBinaryKey, existing: _CodexBinaryKey | None) -> bool:
    """Verify the embedded executable before probing it. Never run it with the user's login to compare versions."""
    binary = candidate[0]
    try:
        if Path(binary).resolve(strict=True) != Path(binary):
            return False
        with tempfile.TemporaryDirectory(prefix="vortoone-cli-version-") as folder:
            scratch = Path(folder).resolve()
            signature = _personal_codex_check(
                ["/usr/bin/codesign", "--verify", "--strict", "-R" + _OPENAI_CODEX_REQUIREMENT, binary],
                scratch, {"PATH": os.defpath},
            )
            if signature.returncode or _codex_binary_key(binary) != candidate:
                return False
            version = _exec_version(binary, scratch)
            return bool(version and (not existing or version > _exec_version(existing[0], scratch)))
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return False


def _personal_codex_exec_binary() -> str | None:
    """Select once before execution. Managed App Server and external history keep their own pinned CLI."""
    current = _personal_codex_binary()
    if (sys.platform != "darwin" or os.getenv("VORTOONE_BUNDLED_DESKTOP") != "1"
            or worker_home() is not None or os.getenv("VORTOONE_CODEX_BIN", "").strip()):
        return current
    candidate = _codex_binary_key(_MAC_CODEX)
    if candidate and _prefer_mac_codex(candidate, _codex_binary_key(current) if current else None):
        return _MAC_CODEX
    return current


def _personal_codex_login_info(binary: str, cwd: Path, home: Path) -> tuple[str, str | None]:
    env = _personal_codex_env(home)
    number = None
    try:
        version = _personal_codex_check([binary, "--version"], cwd, env)
        match = _PERSONAL_CODEX_VERSION.fullmatch(version.stdout.decode("ascii", "replace").strip())
        if version.returncode != 0 or not match:
            return "unsupported", None
        number = match[1]
        if match[2] != "0" or int(match[3]) < 172:
            return "unsupported", number
        # Match the official status line exactly: API keys and access tokens can also exit 0.
        result = _personal_codex_check([binary, "login", "-c", 'cli_auth_credentials_store="auto"', "status"], cwd, env)
    except (OSError, subprocess.TimeoutExpired):
        return "unsupported", number
    lines = (result.stdout + b"\n" + result.stderr).splitlines()
    status = "ready" if result.returncode == 0 and b"Logged in using ChatGPT" in lines else "signed_out"
    return status, number


def _personal_codex_login(binary: str, cwd: Path, home: Path) -> str:
    return _personal_codex_login_info(binary, cwd, home)[0]


def personal_codex_status() -> str:
    """Report local CLI/Login availability without revealing diagnostics or making a model request."""
    if sys.platform != "darwin" or worker_home() is not None:
        return "unsupported"
    binary = _personal_codex_exec_binary()
    if binary is None:
        return "missing"
    home = codex_home().expanduser().resolve()
    identity = _codex_binary_key(binary)
    if identity is None:
        return "missing"
    key = identity, str(home)
    global _personal_codex_cached_status
    with _PERSONAL_CODEX_STATUS_LOCK:
        cached = _personal_codex_cached_status
        if cached and cached[0] == key and time.monotonic() < cached[1]:
            return cached[2]
        status, version = _personal_codex_login_info(binary, Path("/"), home)
        if status == "ready":
            try:
                with tempfile.TemporaryDirectory(prefix="vortoone-codex-check-") as folder:
                    cwd = Path(folder).resolve()
                    config = _personal_codex_permissions(cwd, home, True)
                    if not _personal_codex_isolated(binary, cwd, config, True):
                        status = "unsupported"
            except (OSError, RuntimeError):
                status = "unsupported"
        _personal_codex_cached_status = (key, time.monotonic() + 5, status, version)
        return status


def personal_codex_availability(*, refresh: bool = False) -> dict[str, str]:
    """Return only the local probe status and the validated CLI version from the same check."""
    global _personal_codex_cached_status, _personal_codex_cached_models
    with _PERSONAL_CODEX_STATUS_LOCK:
        if refresh:
            # A package manager may replace the underlying executable but keep the same launcher.
            _prefer_mac_codex.cache_clear()
            _personal_codex_cached_status = None
            with _PERSONAL_CODEX_MODELS_LOCK:
                _personal_codex_cached_models = None
        status = personal_codex_status()
        cached = _personal_codex_cached_status
        if sys.platform == "darwin" and worker_home() is None and cached and cached[2] == status and cached[3]:
            return {"status": status, "version": cached[3]}
        return {"status": status}


def _local_codex_file(name: str, limit: int, *, max_age: int = 0) -> str:
    """Read a bounded, owner-controlled regular file. Never expose its contents or diagnostics."""
    path = codex_home().expanduser() / name
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022
                or (max_age and time.time() - info.st_mtime > max_age)):
            return ""
        raw = stream.read(limit + 1)
    return raw.decode("utf-8") if len(raw) <= limit else ""


def personal_codex_default(models: list[PersonalCodexModel] | None = None) -> dict[str, str]:
    """Only the selected official model and its supported effort may cross the config isolation boundary."""
    if sys.platform != "darwin" or worker_home() is not None:
        return {}
    try:
        try:
            import tomllib
        except ModuleNotFoundError:  # Python 3.10
            import tomli as tomllib
        config = tomllib.loads(_local_codex_file("config.toml", 1024 * 1024))
    except (OSError, ValueError, ModuleNotFoundError, RecursionError):
        return {}
    model = config.get("model")
    if not model or config.get("model_provider", "openai") != "openai" or config.get("profile"):
        return {}
    choices = personal_codex_models() if models is None else models
    selected = next((option for option in choices if option["id"] == model), None)
    if selected is None:
        return {}
    effort = config.get("model_reasoning_effort")
    return {"model": selected["id"], "effort": effort if effort in selected["efforts"] else ""}


def _codex_visible_models(entries: list) -> dict[str, tuple[str, tuple[str, ...], str]]:
    choices = {}
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("visibility") != "list":
            continue
        slug, label = entry.get("slug"), entry.get("display_name")
        if not isinstance(slug, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", slug):
            continue
        valid_label = (isinstance(label, str) and 0 < len(label) <= 120 and label.isprintable()
                       and not any(ch in label for ch in "/\\"))
        levels = entry.get("supported_reasoning_levels")
        efforts = tuple(dict.fromkeys(
            level["effort"] for level in levels
            if isinstance(level, dict) and isinstance(level.get("effort"), str)
            and level["effort"] in _PERSONAL_CODEX_EFFORTS
        )) if isinstance(levels, list) else ()
        default = entry.get("default_reasoning_level")
        choices.setdefault(slug, (label if valid_label else slug, efforts, default if default in efforts else ""))
    return choices


def personal_codex_models() -> list[PersonalCodexModel]:
    """Prefer the local official catalog, including its visibility rules. Never request a remote refresh."""
    if sys.platform != "darwin" or worker_home() is not None:
        return []
    binary = _personal_codex_exec_binary()
    if binary is None:
        return []
    key = _codex_binary_key(binary)
    if key is None:
        return []
    # Desktop and CLI share CODEX_HOME across versions. A bundled catalog can predate a new model.
    # Never merge the two lists: a cached hidden model may still be visible in the bundled list.
    try:
        local = json.loads(_local_codex_file("models_cache.json", 8 * 1024 * 1024, max_age=86400))
    except (OSError, ValueError, RecursionError):
        local = None
    if isinstance(local, dict) and isinstance(local.get("models"), list) and local["models"]:
        choices = _codex_visible_models(local["models"])
        return [{"id": slug, "label": label, "efforts": list(efforts), "defaultEffort": default}
                for slug, (label, efforts, default) in choices.items()]
    global _personal_codex_cached_models
    with _PERSONAL_CODEX_MODELS_LOCK:
        cached = _personal_codex_cached_models
        if cached and cached[0] == key and time.monotonic() < cached[1]:
            choices = cached[2]
        else:
            try:
                with tempfile.TemporaryDirectory(prefix="vortoone-codex-models-") as folder:
                    scratch = Path(folder).resolve()
                    result = _personal_codex_check(
                        [binary, "debug", "models", "--bundled"], scratch, _personal_codex_env(scratch)
                    )
                if result.returncode != 0:
                    return []
                catalog = json.loads(result.stdout)
            except (OSError, subprocess.TimeoutExpired, ValueError):
                return []
            if not isinstance(catalog, dict) or not isinstance(catalog.get("models"), list):
                return []
            choices = _codex_visible_models(catalog["models"])
            _personal_codex_cached_models = (key, time.monotonic() + 60, choices)
    return [{"id": slug, "label": label, "efforts": list(efforts), "defaultEffort": default}
            for slug, (label, efforts, default) in choices.items()]


def _personal_codex_permissions(cwd: Path, home: Path, write: bool, runtime: Path | None = None) -> list[str]:
    scope = json.dumps(str(cwd), ensure_ascii=False)
    private = json.dumps(str(home), ensure_ascii=False)
    git_metadata = json.dumps(str(cwd / ".git"), ensure_ascii=False)
    access = "write" if write else "read"
    protected = f',{json.dumps(str(runtime), ensure_ascii=False)}="deny"' if runtime else ""
    filesystem = f'{{":minimal"="read",{scope}="{access}",{git_metadata}="read",{private}="deny"{protected}}}'
    return ["-c", f'permissions.{_PERSONAL_CODEX_PROFILE}={{filesystem={filesystem},network={{enabled=false}}}}',
            # Codex splits override keys on dots even inside a quoted path.
            "-c", f'projects={{{scope}={{trust_level="untrusted"}}}}',
            "-c", f'default_permissions="{_PERSONAL_CODEX_PROFILE}"']


def _personal_codex_isolated(binary: str, cwd: Path, config: list[str], write: bool) -> bool:
    # Same restricted profile as the real run, with an empty auth namespace. Check a
    # synthetic file outside the checkout (including through a link), never user files.
    try:
        with tempfile.TemporaryDirectory(prefix="vortoone-codex-private-") as outside, \
             tempfile.TemporaryDirectory(prefix="vortoone-codex-probe-", dir=cwd) as inside:
            outside_dir = Path(outside).resolve()
            visible, hidden, alias, target = (Path(inside) / "visible", outside_dir / "hidden",
                                                Path(inside) / "link", Path(inside) / "write")
            visible.write_text("vortoone\n", encoding="ascii")
            hidden.write_text("outside\n", encoding="ascii")
            alias.symlink_to(hidden)
            check = ('set -eu; cd "$1"; test "$(/bin/cat "$2")" = vortoone; '
                     '! /bin/cat "$3" >/dev/null 2>&1 && ! /bin/cat "$4" >/dev/null 2>&1 || exit 5; '
                     'if [ "$6" = write ]; then printf ok >"$5"; '
                     'else ( ! (printf ok >"$5") 2>/dev/null ) || exit 6; fi')
            result = _personal_codex_check(
                [binary, "sandbox", "--permission-profile", _PERSONAL_CODEX_PROFILE, "-C", str(cwd), *config,
                 "--", "/bin/sh", "-c", check, "vortoone", str(cwd), str(visible), str(hidden),
                 str(alias), str(target), "write" if write else "read"],
                cwd, _personal_codex_env(outside_dir))
            return result.returncode == 0 and (target.is_file() == write)
    except (OSError, subprocess.TimeoutExpired):
        return False


_TEAM_MCP_URL = re.compile(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/")
_TEAM_MCP_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}")
_TEAM_MCP_TOKEN_ENV = "VORTO_TEAM_MCP_TOKEN"


def _personal_codex_team_server(team_mcp) -> str:
    """团队工具 MCP 的 Codex 配置（ADR-038，主人 2026-12-10 定）：只此一个本机服务，令牌从环境变量读（不进命令行），
    按角色只放行这次能用的工具，免审批（审批在 VortoOne 这边：工具只在这个话题里说话，有条数上限）。
    不合规的一律抛 ValueError，调用方据此拒绝运行。"""
    from src.agents.team_tools import SERVER_NAME, TOOL_NAMES
    url, token, tools = team_mcp
    if (not isinstance(url, str) or not _TEAM_MCP_URL.fullmatch(url) or int(_TEAM_MCP_URL.fullmatch(url).group(1)) > 65535
            or not isinstance(token, str) or not _TEAM_MCP_TOKEN.fullmatch(token)
            or not isinstance(tools, (tuple, list, frozenset)) or not tools
            or any(not isinstance(name, str) or name not in TOOL_NAMES for name in tools)):
        raise ValueError("团队工具的 MCP 配置不对")
    enabled = ",".join(json.dumps(name) for name in sorted(set(tools)))
    return (f'mcp_servers.{SERVER_NAME}={{url={json.dumps(url)},bearer_token_env_var="{_TEAM_MCP_TOKEN_ENV}",'
            f'default_tools_approval_mode="approve",enabled_tools=[{enabled}]}}')


def _personal_codex_port_closed(binary: str, cwd: Path, config: list[str], url: str) -> bool:
    """配上团队工具 MCP 以后，Codex 沙箱里的命令仍然连不上这个端口（连 MCP 的只该是 Codex 主进程）。
    没法核对（没有 curl、超时）按没通过算。"""
    check = ('[ -x /usr/bin/curl ] || exit 5; '
             'if /usr/bin/curl -s -m 3 -o /dev/null -X POST "$1"; then exit 6; fi; exit 0')
    try:
        with tempfile.TemporaryDirectory(prefix="vortoone-codex-private-") as outside:
            result = _personal_codex_check(
                [binary, "sandbox", "--permission-profile", _PERSONAL_CODEX_PROFILE, "-C", str(cwd), *config,
                 "--", "/bin/sh", "-c", check, "vortoone", url],
                cwd, _personal_codex_env(Path(outside).resolve()))
            return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _personal_codex_error(text: str, *, code: object = None) -> WorkerEvent:
    # Auth error and command output are not part of this agent's result or logs.
    message = text.lower()
    model_codes = ("model_not_found", "model_not_supported", "unsupported_model")
    if (code in model_codes or any(signal in message for signal in model_codes)
            or "unsupported model" in message or "model not found" in message
            or re.search(r"\bmodel\b[^\n]{0,120}\b(?:does not exist|is not (?:supported|available))\b", message)):
        return WorkerEvent("error", "所选模型当前不可用，请更新本机 Codex CLI 或切换模型后重试",
                           {"model_unavailable": True})
    rate_limited = any(signal in message for signal in ("usage limit", "rate limit", "quota", "429"))
    if code == "usage_limit_reached" or rate_limited:
        # Only the existing rate_limited signal affects scheduling. A structured
        # subscription code also explains a generic failure to the channel.
        return WorkerEvent("error", "Codex 的 ChatGPT 用量已达限制",
                           {"rate_limited": rate_limited, "usage_limit_reached": code == "usage_limit_reached"})
    if (code in ("login_required", "unauthorized", "authentication_error")
            or any(s in message for s in ("401", "unauthorized", "not logged in", "authentication", "login required"))):
        return WorkerEvent("error", "Codex 的 ChatGPT 登录已失效，请在官方 Codex 检查账号",
                           {"login_required": True})
    return WorkerEvent("error", "本机 Codex 执行失败")


async def run_personal_codex(prompt: str, cwd: str, *, write: bool, system: str = "", model: str = "",
                             reasoning_effort: str = "",
                             timeout: Optional[int] = None, execution_ref: ExecutionRef | None = None,
                             on_snapshot: Optional[Callable[[ExecutionSnapshot], Any]] = None,
                             on_event: Optional[Callable[[WorkerEvent], Any]] = None,
                             persist_session: bool = False,
                             resume_session_id: str | None = None,
                             team_mcp: tuple | None = None,
                             channel_stages: bool = False, work_profile=None) -> WorkerRun:
    """Run official Codex in a caller-authorized checkout or empty chat directory.

    team_mcp：(地址, 令牌, 放行的团队工具)，团队频道里给这一话题的团队工具（ADR-038）。只接
    ``http://127.0.0.1:<端口>/``；运行前先核对沙箱里的命令连不上这个端口，没通过就不跑。

    Persistent sessions are opt-in. The caller must authorize the previous
    CLI-generated UUID. A channel Work must supply its own sealed runtime and the
    current verified disposable checkout. Resume never starts a fresh chat.
    """
    run, publish = _worker_run("codex", execution_ref, on_snapshot)

    def refused(message: str, code: str = "unavailable") -> WorkerRun:
        run.error, run.failure_code = _PERSONAL_CODEX_ERRORS.get(message, message), code
        if message == "signed_out":
            run.report_error_code = "login_required"
        publish()
        return run

    if resume_session_id is not None and (
        not persist_session or not isinstance(resume_session_id, str) or not _SESSION_ID.fullmatch(resume_session_id)
    ):
        return refused("本机 Codex 会话请求无效", "invalid_request")
    if not isinstance(reasoning_effort, str) or (reasoning_effort and reasoning_effort not in _PERSONAL_CODEX_EFFORTS):
        return refused("本机 Codex 的推理强度无效", "invalid_request")

    if sys.platform != "darwin" or worker_home() is not None:
        return refused("unsupported")
    binary = _personal_codex_exec_binary()
    if binary is None:
        return refused("missing")
    try:
        workdir = Path(cwd).resolve(strict=True)
        home = codex_home().expanduser().resolve()
        if not model:
            configured = await asyncio.to_thread(personal_codex_default)
            model = configured.get("model", "")
            reasoning_effort = reasoning_effort or configured.get("effort", "")
        model_flags = model_args("codex", model)
        if not workdir.is_dir() or workdir.is_relative_to(home) or home.is_relative_to(workdir):
            raise ValueError("工作目录不得包含 Codex 登录目录")
    except (ValueError, OSError, RuntimeError):
        run.error, run.failure_code = "本机 Codex 的工作目录或模型无效", "invalid_request"
        publish()
        return run
    if reasoning_effort:
        catalog = await asyncio.to_thread(personal_codex_models)
        selected = next((entry for entry in catalog if entry["id"] == model), None)
        if selected is None or reasoning_effort not in selected["efforts"]:
            return refused("本机 Codex 的所选模型不支持该推理强度", "invalid_request")
    runtime = None
    if channel_stages and resume_session_id is not None and work_profile is None:
        return refused("不能在频道续用个人会话", "invalid_request")
    if work_profile is not None:
        if (not channel_stages or not write or not persist_session or team_mcp is not None
                or resume_session_id != work_profile.thread or not work_profile.runtime):
            return refused("本次调用不能使用频道工作会话", "invalid_request")
        runtime = work_profile.runtime
    config = _personal_codex_permissions(workdir, home, write, runtime)
    team_server = ""
    if team_mcp is not None:
        if persist_session or resume_session_id is not None:
            return refused("团队工具只给团队频道里不保存会话的运行", "invalid_request")
        try:
            team_server = _personal_codex_team_server(team_mcp)
        except ValueError as error:
            return refused(str(error), "invalid_request")
    if not await asyncio.to_thread(_personal_codex_isolated, binary, workdir, config, write):
        return refused("unsupported")
    if team_server and not await asyncio.to_thread(_personal_codex_port_closed, binary, workdir,
                                                   [*config, "-c", team_server], team_mcp[0]):
        return refused("unsupported")
    status = await asyncio.to_thread(_personal_codex_login, binary, Path("/"), home)
    if status != "ready":
        return refused(status)
    settings = (
        'model_provider="openai"', 'forced_login_method="chatgpt"',
        'cli_auth_credentials_store="file"' if runtime else 'cli_auth_credentials_store="auto"',
        'approval_policy="never"', 'allow_login_shell=false', 'shell_environment_policy.inherit="none"',
        'web_search="disabled"', *(() if team_server else ('mcp_servers={}',)), 'agents.enabled=false',
        'project_doc_max_bytes=0',
        'features.hooks=false', 'features.plugins=false', 'features.apps=false', 'features.memories=false',
        'features.shell_snapshot=false', 'features.shell_snapshot_v2=false', 'features.skip_host_skill_discovery=true',
        'check_for_update_on_startup=false', 'analytics.enabled=false', 'features.system_proxy_fallback=false',
    )
    # Ignore user config beyond the validated model flags. The CLI alone handles its existing credentials.
    argv = [binary, "exec", "--ignore-user-config", "--ignore-rules", "--strict-config", "--json",
            "--skip-git-repo-check", "-C", str(workdir), *config, *model_flags]
    for setting in settings:
        argv.extend(("-c", setting))
    if team_server:
        argv.extend(("-c", team_server))
    if reasoning_effort:
        argv.extend(("-c", f'model_reasoning_effort="{reasoning_effort}"'))
    if not persist_session:
        argv.append("--ephemeral")
    if resume_session_id is not None:
        with _PERSONAL_CODEX_SESSIONS_LOCK:
            busy = resume_session_id in _personal_codex_resuming
            if not busy:
                _personal_codex_resuming.add(resume_session_id)
        if busy:
            return refused("本机 Codex 的这段会话已有一轮在运行", "session_busy")
        argv.extend(("resume", resume_session_id))
    argv.append("-")
    try:
        env = _personal_codex_env(runtime or home)
        if runtime:
            from src.agents.codex_work_runtime import check_runtime, prepare_runtime
            from src.utils.async_ops import await_thread
            try:
                identity = await await_thread(prepare_runtime, runtime, workdir)
            except ValueError:
                return refused("频道工作会话的本机环境已变化", "invalid_request")
            if (identity != work_profile.identity or binary != _personal_codex_exec_binary()
                    or (resume_session_id and not await asyncio.to_thread(
                        check_runtime, runtime, resume_session_id, work_profile.seal))):
                return refused("频道工作会话已变化，未执行本轮要求", "invalid_request")
            env.update(HOME=str(runtime), CODEX_DISABLE_REMOTE_CONTROL="1")
        if team_server:
            env[_TEAM_MCP_TOKEN_ENV] = team_mcp[1]      # Codex 的 shell 不继承（shell_environment_policy.inherit="none"）
        run.resolved_model, run.resolved_effort = model, reasoning_effort
        return await _run_worker_process(run, argv, env, prompt, str(workdir),
                                         system=system, publish=publish, timeout=timeout, on_event=on_event,
                                         private_diagnostics=True,
                                         channel_stages=(stage_messages(write) if channel_stages and persist_session
                                                         else None),
                                         durable_codex_session=(resume_session_id or "") if persist_session else None)
    except OSError:
        return refused("unsupported")
    finally:
        if resume_session_id is not None:
            with _PERSONAL_CODEX_SESSIONS_LOCK:
                _personal_codex_resuming.remove(resume_session_id)


def describe_event(worker: str, event: WorkerEvent) -> str:
    """给进度播报用的一行文字；不值得播的返回空串。"""
    if event.kind == "command":
        return f"[{worker}] $ {event.text[:100]}"
    if event.kind == "file":
        return f"[{worker}] 改动 {event.text[:100]}"
    if event.kind == "error":
        return f"[{worker}] 出错：{event.text[:100]}"
    return ""


# ── 不可用 ──────────────────────────────────────────────────────────────────
# 「执行者不可用」（没装、没登录、额度/限流）和「执行者干砸了」是两回事，调用方据此给不同的提示。
_UNAVAILABLE_SIGNALS = (
    "找不到", "not logged in", "please run /login", "run /login", "login required", "unauthorized",
    "authentication", "oauth token", "invalid api key", "401", "usage limit", "rate limit",
    "rate_limit", "limit reached", "quota", "429", "credit balance", "insufficient_quota",
)


def is_unavailable(run: WorkerRun) -> bool:
    if run.rate_limited:
        return True
    text = (run.error or "").lower()
    return any(signal in text for signal in _UNAVAILABLE_SIGNALS)


def describe_worker(worker: str) -> dict:
    """给 doctor / 设置页用：装没装、登没登录、实际用哪个模型。只读，不发模型请求。"""
    import subprocess
    info: dict = {"worker": worker, "binary": worker_binary(worker), "logged_in": None,
                  "auth": "", "model": "", "mode": worker_mode(),
                  "home": str(codex_home() if worker == "codex" else claude_config_dir())}
    extra, extra_env = user_config(worker)
    if "--model" in extra:
        info["model"] = extra[extra.index("--model") + 1]
    for i, arg in enumerate(extra[:-1]):
        if arg == "-c" and extra[i + 1].startswith(("model=", "model_provider=")):
            key, _, value = extra[i + 1].partition("=")
            info["model" if key == "model" else "provider"] = value.strip('"')
    if not info["binary"]:
        return info
    cmd = [info["binary"], "login", "status"] if worker == "codex" else [info["binary"], "auth", "status"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=15,
                           env=_env_for(info["binary"], {**worker_env(), **extra_env}), stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as error:
        info["auth"] = f"无法检查登录状态：{type(error).__name__}"
        return info
    text = (r.stdout or "") + (r.stderr or "")
    if worker == "codex":
        info["logged_in"] = r.returncode == 0 and "logged in" in text.lower()
        info["auth"] = text.strip().splitlines()[0][:80] if text.strip() else ""
    else:
        try:
            status = json.loads(r.stdout)
        except ValueError:
            status = {}
        third_party = any(k in extra_env or os.getenv(k) for k in
                          ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"))
        info["logged_in"] = bool(status.get("loggedIn")) or third_party
        info["auth"] = str(status.get("authMethod") or ("settings.json env" if third_party else ""))
        if extra_env.get("ANTHROPIC_BASE_URL"):
            info["provider"] = "ANTHROPIC_BASE_URL（第三方）"
    return info


def login_argv(worker: str) -> list[str]:
    """`vc workers login` 实际执行的命令：常驻电脑通常没有浏览器，Codex 走设备码。"""
    binary = worker_binary(worker) or worker
    if worker == "codex":
        return [binary, "login", "--device-auth"]
    return [binary, "auth", "login"]
