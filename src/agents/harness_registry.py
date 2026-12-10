"""统一外部 Harness 注册表与调度适配器（Harness Hub）。

将主流外部 AI CLI / ACP 引擎统一收口为一套标准元数据、状态探测与安全单轮调用契约：
- ChatGPT (Codex CLI)
- Claude Code (Anthropic)
- Gemini CLI (Google, ACP)
- Antigravity (Google, ACP)
- OpenCode (ACP)
- DeepSeek Harness (ACP)
- Pi
- Qwen Code (ACP)

安全与分层边界：
- 仅依赖标准库与 `src.agents.*` / `src.sandbox.*`，绝不导入 `src.web` / `src.tui` / `src.gateway`。
- 状态探测为快速只读文件系统与二进制检查，不执行任意外部命令，不返回任何私钥或令牌。
- 统一试跑（``run_harness_turn``）默认在隔离临时目录内以只读/无工具权限运行（fail-closed），
  永不放宽沙箱或跳过权限边界。
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import inspect
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Callable, Dict, Literal, Optional

from src.agents.backends.acp import (
    COMMANDS as ACP_COMMANDS,
    AcpError,
    AcpSession,
    Decide,
    framework_env,
)
from src.agents.backends.execution import ExecutionRef, ExecutionSnapshot
from src.agents.external_workers import (
    claude_config_dir,
    codex_home,
    worker_binary,
)

HarnessProtocol = Literal["cli", "acp"]
HarnessStatus = Literal[
    "ready",
    "cli_missing",
    "login_required",
    "setup_required",
    "key_missing",
    "key_choice_required",
    "check_required",
    "cli_untrusted",
    "unsupported",
    "unavailable",
]


@dataclass(frozen=True)
class HarnessSpec:
    id: str
    name: str
    vendor: str
    protocol: HarnessProtocol
    binary_name: str
    capabilities: tuple[str, ...]
    install_url: str
    auth_command: str
    summary_zh: str
    summary_en: str


HARNESS_SPECS: tuple[HarnessSpec, ...] = (
    HarnessSpec(
        id="codex",
        name="ChatGPT (Codex)",
        vendor="OpenAI / ChatGPT",
        protocol="cli",
        binary_name="codex",
        capabilities=("chat", "code", "sessions", "subscription_oauth"),
        install_url="https://developers.openai.com/codex/cli/",
        auth_command="codex login",
        summary_zh="复用 ChatGPT Plus/Pro 订阅或 OpenAI 账号的终端编码与协作引擎",
        summary_en="OpenAI Codex CLI backed by your ChatGPT subscription or API account",
    ),
    HarnessSpec(
        id="claude-code",
        name="Claude Code",
        vendor="Anthropic",
        protocol="cli",
        binary_name="claude",
        capabilities=("chat", "code", "agent_engine", "confined_sandbox"),
        install_url="https://docs.anthropic.com/en/docs/claude-code",
        auth_command="claude login",
        summary_zh="Anthropic 官方编码与多步推理引擎，支持目录沙箱与团队专员绑定",
        summary_en="Anthropic Claude Code CLI with workspace-confined sandboxing",
    ),
    HarnessSpec(
        id="gemini-cli",
        name="Gemini CLI",
        vendor="Google",
        protocol="acp",
        binary_name="gemini",
        capabilities=("chat", "code", "acp"),
        install_url="https://github.com/google-gemini/gemini-cli",
        auth_command="gemini",
        summary_zh="Google 官方 Gemini 终端引擎，经标准 ACP 协议接入",
        summary_en="Google Gemini CLI connected via the Agent Client Protocol (ACP)",
    ),
    HarnessSpec(
        id="antigravity",
        name="Antigravity",
        vendor="Google",
        protocol="acp",
        binary_name="agy",
        capabilities=("chat", "code", "acp", "oauth_connect"),
        install_url="https://antigravity.google/docs/cli-getting-started",
        auth_command="",
        summary_zh="Google Antigravity 代理引擎，支持桌面端一键 Google 登录",
        summary_en="Google Antigravity CLI with built-in OAuth connection",
    ),
    HarnessSpec(
        id="opencode",
        name="OpenCode",
        vendor="OpenCode",
        protocol="acp",
        binary_name="opencode",
        capabilities=("chat", "code", "sessions", "acp", "agent_engine"),
        install_url="https://opencode.ai/docs/",
        auth_command="",
        summary_zh="开源多模型编码代理，支持 ACP 协议与本地多会话",
        summary_en="Open-source multi-provider coding agent over ACP",
    ),
    HarnessSpec(
        id="deepseek-harness",
        name="DeepSeek Harness",
        vendor="DeepSeek",
        protocol="acp",
        binary_name="dsh",
        capabilities=("chat", "acp", "agent_engine"),
        install_url="https://www.deepseek.com/en/download/",
        auth_command="",
        summary_zh="DeepSeek 官方桌面代理引擎，经签名校验与 ACP 协议运行",
        summary_en="Signed DeepSeek Harness desktop runtime over ACP",
    ),
    HarnessSpec(
        id="pi",
        name="Pi",
        vendor="Pi",
        protocol="cli",
        binary_name="pi",
        capabilities=("chat", "code"),
        install_url="https://github.com/earendil-works/pi/tree/main/packages/coding-agent",
        auth_command="",
        summary_zh="轻量多提供商终端编码代理，直接复用本机 Pi 模型配置",
        summary_en="Lightweight local coding agent reusing your Pi model profile",
    ),
    HarnessSpec(
        id="qwen-code",
        name="Qwen Code",
        vendor="Alibaba Qwen",
        protocol="acp",
        binary_name="qwen",
        capabilities=("chat", "code", "acp"),
        install_url="https://github.com/QwenLM/qwen-code",
        auth_command="qwen",
        summary_zh="通义千问官方终端编码引擎，经标准 ACP 协议接入",
        summary_en="Qwen Code CLI connected via the Agent Client Protocol (ACP)",
    ),
)

_SPEC_BY_ID: Dict[str, HarnessSpec] = {spec.id: spec for spec in HARNESS_SPECS}


def get_harness_spec(harness_id: str) -> Optional[HarnessSpec]:
    return _SPEC_BY_ID.get(str(harness_id or "").strip().lower())


def _read_json_file(path: Path) -> Dict[str, Any]:
    try:
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _detect_codex(spec: HarnessSpec) -> tuple[HarnessStatus, Optional[str], Optional[str]]:
    binary = worker_binary(spec.binary_name)
    if not binary:
        return "cli_missing", None, None
    home = codex_home()
    auth_file = home / "auth.json"
    has_auth = auth_file.is_file() and auth_file.stat().st_size > 2
    if not has_auth and not os.getenv("OPENAI_API_KEY", "").strip():
        return "login_required", binary, None
    model: Optional[str] = None
    cfg = home / "config.toml"
    if cfg.is_file():
        try:
            for line in cfg.read_text(encoding="utf-8", errors="ignore").splitlines():
                stripped = line.strip()
                if stripped.startswith("model") and "=" in stripped:
                    key, val = stripped.split("=", 1)
                    if key.strip() == "model":
                        model = val.strip().strip('"').strip("'")[:80] or None
                        break
        except OSError:
            pass
    return "ready", binary, model


def _detect_claude(spec: HarnessSpec) -> tuple[HarnessStatus, Optional[str], Optional[str]]:
    binary = worker_binary(spec.binary_name)
    if not binary:
        return "cli_missing", None, None
    cfg_dir = claude_config_dir()
    settings = _read_json_file(cfg_dir / "settings.json")
    env_map = settings.get("env") if isinstance(settings.get("env"), dict) else {}
    model_raw = settings.get("model")
    model = str(model_raw).strip()[:80] if isinstance(model_raw, str) and model_raw.strip() else None

    has_auth = bool(
        (cfg_dir / ".credentials.json").is_file()
        or (Path.home() / ".claude.json").is_file()
        or os.getenv("ANTHROPIC_API_KEY", "").strip()
        or os.getenv("CLAUDE_CODE_OAUTH_TOKEN", "").strip()
        or str(env_map.get("ANTHROPIC_AUTH_TOKEN") or env_map.get("ANTHROPIC_API_KEY") or "").strip()
    )
    if not has_auth:
        return "login_required", binary, model
    return "ready", binary, model


def _detect_gemini(spec: HarnessSpec) -> tuple[HarnessStatus, Optional[str], Optional[str]]:
    binary = worker_binary(spec.binary_name)
    if not binary:
        return "cli_missing", None, None
    gdir = Path.home() / ".gemini"
    settings = _read_json_file(gdir / "settings.json")
    model_raw = settings.get("model")
    if isinstance(model_raw, dict):
        model_raw = model_raw.get("name")
    model = str(model_raw).strip()[:80] if isinstance(model_raw, str) and model_raw.strip() else None

    has_auth = bool(
        (gdir / "oauth_creds.json").is_file()
        or (gdir / "google_accounts.json").is_file()
        or os.getenv("GEMINI_API_KEY", "").strip()
        or os.getenv("GOOGLE_API_KEY", "").strip()
    )
    if not has_auth:
        return "login_required", binary, model
    return "ready", binary, model


def _detect_qwen(spec: HarnessSpec) -> tuple[HarnessStatus, Optional[str], Optional[str]]:
    binary = worker_binary(spec.binary_name)
    if not binary:
        return "cli_missing", None, None
    qdir = Path.home() / ".qwen"
    settings = _read_json_file(qdir / "settings.json")
    model_raw = settings.get("model")
    model = str(model_raw).strip()[:80] if isinstance(model_raw, str) and model_raw.strip() else None
    has_auth = bool(
        (qdir / "oauth_creds.json").is_file()
        or (qdir / "settings.json").is_file()
        or os.getenv("DASHSCOPE_API_KEY", "").strip()
        or os.getenv("OPENAI_API_KEY", "").strip()
    )
    if not has_auth:
        return "login_required", binary, model
    return "ready", binary, model


async def _detect_one(spec: HarnessSpec) -> Dict[str, Any]:
    status: str = "unavailable"
    binary: Optional[str] = None
    model: Optional[str] = None

    if spec.id == "codex":
        status, binary, model = await asyncio.to_thread(_detect_codex, spec)
    elif spec.id == "claude-code":
        status, binary, model = await asyncio.to_thread(_detect_claude, spec)
    elif spec.id == "gemini-cli":
        status, binary, model = await asyncio.to_thread(_detect_gemini, spec)
    elif spec.id == "qwen-code":
        status, binary, model = await asyncio.to_thread(_detect_qwen, spec)
    elif spec.id == "opencode":
        from src.agents.personal_opencode import personal_opencode_status

        raw = await asyncio.to_thread(personal_opencode_status)
        binary = await asyncio.to_thread(worker_binary, spec.binary_name)
        status = {
            "ready": "ready",
            "missing": "cli_missing",
            "unconfigured": "setup_required",
            "unsupported": "unsupported",
        }.get(raw, "unavailable")
    elif spec.id == "antigravity":
        from src.agents.backends.antigravity import personal_antigravity_status

        status = await personal_antigravity_status()
        binary = await asyncio.to_thread(worker_binary, spec.binary_name)
    elif spec.id == "deepseek-harness":
        from src.agents.backends.deepseek_harness import personal_deepseek_harness_view

        view = await personal_deepseek_harness_view()
        status = str(view.get("status") or "unavailable")
        model = str(view["model"]) if view.get("model") else None
        binary = "/Applications/DeepSeek Harness.app" if status not in {"cli_missing", "unsupported"} else None
    elif spec.id == "pi":
        from src.agents.backends.pi import personal_pi_status

        view = await personal_pi_status()
        status = str(view.get("status") or "unavailable")
        model = str(view["model"]) if view.get("model") else None
        binary = await asyncio.to_thread(worker_binary, spec.binary_name)

    installed = status not in {"cli_missing", "unsupported"} and (binary is not None or status == "ready")
    return {
        "id": spec.id,
        "name": spec.name,
        "vendor": spec.vendor,
        "protocol": spec.protocol,
        "status": status,
        "installed": installed,
        "ready": status == "ready",
        "binaryPath": binary,
        "model": model,
        "capabilities": list(spec.capabilities),
        "installUrl": spec.install_url,
        "authCommand": spec.auth_command or None,
        "summaryZh": spec.summary_zh,
        "summaryEn": spec.summary_en,
    }


async def inspect_harness(harness_id: str) -> Optional[Dict[str, Any]]:
    spec = get_harness_spec(harness_id)
    if spec is None:
        return None
    return await _detect_one(spec)


async def inspect_all_harnesses() -> Dict[str, Any]:
    items = list(await asyncio.gather(*(_detect_one(spec) for spec in HARNESS_SPECS)))
    return {
        "harnesses": items,
        "summary": {
            "total": len(items),
            "installed": sum(1 for item in items if item["installed"]),
            "ready": sum(1 for item in items if item["ready"]),
        },
    }


def team_tools_transport(harness_id: str) -> Optional[str]:
    """这个 harness 怎么拿团队工具：claude（--mcp-config）、acp（session/new 的 mcpServers），或拿不到。"""
    if harness_id == "claude-code":
        return "claude"
    if harness_id in ACP_COMMANDS and harness_id != "deepseek-harness":   # dsh 走自己的包装器
        return "acp"
    return None


def _allow_team_tools(decide: Optional[Decide]) -> Decide:
    """框架为团队工具要权限时直接放行（工具本身只在这个话题里说话，有条数上限）；别的询问照旧交给原判定。"""
    from src.agents.team_tools import acp_permission_titles

    titles = acp_permission_titles()

    async def judge(ask: Any) -> bool:
        if str(getattr(ask, "kind", "")) == "other" and str(getattr(ask, "title", "")).strip() in titles:
            return True
        if decide is None:
            return False
        verdict = decide(ask)
        return (await verdict if inspect.isawaitable(verdict) else verdict) is True

    return judge


async def run_harness_turn(
    harness_id: str,
    prompt: str,
    *,
    model: str = "",
    timeout: float = 120.0,
    decide: Optional[Decide] = None,
    execution_ref: Optional[ExecutionRef] = None,
    on_snapshot: Optional[Callable[[ExecutionSnapshot], Any]] = None,
    on_text_chunk: Optional[Callable[[str], Any]] = None,
    session_root: str = "",
    system: str = "",
    team_mcp: Optional[tuple] = None,
    team_acp: Optional[Dict[str, Any]] = None,
    usage_root: str = "",
) -> Dict[str, Any]:
    """通过统一契约向指定外部 Harness 发送一次安全只读文本试跑（隔离工作目录，fail-closed 拒绝写/命令）。

    当传入 ``session_root`` 且目标为 ``claude-code`` / ``codex`` 时，自动复用工作区级持久原生会话
    （``--resume`` / ``persist_session``），省去重复拼接历史并显著提升响应速度。
    """
    spec = get_harness_spec(harness_id)
    if spec is None:
        raise KeyError(f"未知的外部 Harness：{harness_id}")
    clean_prompt = str(prompt or "").strip()
    if not clean_prompt:
        raise ValueError("提示词不能为空")
    clamped_timeout = max(5.0, min(300.0, float(timeout)))

    if spec.id in {"codex", "claude-code"}:
        from src.agents.external_workers import run_personal_codex, run_worker
        from src.agents.harness_sessions import MainHarnessSessions

        worker_name = "codex" if spec.id == "codex" else "claude"

        async def _call_worker(work_dir: str, *, session_arg: Optional[tuple[str, bool]] = None):
            worker_kwargs: Dict[str, Any] = {
                "cwd": work_dir,
                "write": False,
                "timeout": int(clamped_timeout),
                "model": model.strip(),
            }
            if system:
                worker_kwargs["system"] = system
            if team_mcp is not None and spec.id == "claude-code":
                worker_kwargs["mcp"] = team_mcp          # (配置文件, 放行的团队工具)：ADR-038 第 2 步
            if session_arg is not None:
                worker_kwargs["session"] = session_arg
            if execution_ref is not None:
                worker_kwargs["execution_ref"] = execution_ref
            if on_snapshot is not None:
                worker_kwargs["on_snapshot"] = on_snapshot
            if inspect.iscoroutinefunction(run_worker):
                return await run_worker(worker_name, clean_prompt, **worker_kwargs)
            maybe = await asyncio.to_thread(run_worker, worker_name, clean_prompt, **worker_kwargs)
            return await maybe if inspect.isawaitable(maybe) else maybe

        session_reused = False
        if session_root:
            sessions = MainHarnessSessions(session_root)
            info = sessions.get(spec.id)
            if spec.id == "claude-code":
                sid = info["sessionId"]
                resumed = bool(info["resumed"] and sid)
                run = await _call_worker(info["cwd"], session_arg=(sid, resumed))
                if (
                    resumed
                    and not run.ok
                    and "no conversation found" in str(run.error or "").lower()
                ):
                    sessions.reset("claude-code")
                    fresh = sessions.get("claude-code")
                    sid = fresh["sessionId"]
                    resumed = False
                    run = await _call_worker(fresh["cwd"], session_arg=(sid, False))
                session_reused = resumed
                if run.ok:
                    sessions.record_turn("claude-code", session_id=run.session_id or sid)
            else:
                saved_tid = info["sessionId"] if info["resumed"] and info["sessionId"] else None
                codex_kwargs: Dict[str, Any] = {
                    "write": False,
                    "system": system,
                    "model": model.strip(),
                    "timeout": int(clamped_timeout),
                    "persist_session": True,
                    "resume_session_id": saved_tid,
                }
                if execution_ref is not None:
                    codex_kwargs["execution_ref"] = execution_ref
                if on_snapshot is not None:
                    codex_kwargs["on_snapshot"] = on_snapshot
                run = await run_personal_codex(clean_prompt, info["cwd"], **codex_kwargs)
                if not run.ok and run.failure_code == "unavailable" and "unsupported" in str(run.error or "").lower():
                    run = await _call_worker(info["cwd"])
                else:
                    session_reused = bool(saved_tid)
                if run.ok and getattr(run, "session_id", ""):
                    sessions.record_turn("codex", session_id=str(run.session_id))
        else:
            with tempfile.TemporaryDirectory(prefix=f"vorto-harness-{worker_name}-") as work_dir:
                run = await _call_worker(work_dir)
        from src.agents.harness_quotas import record_harness_usage

        record_harness_usage(
            usage_root or session_root or os.getcwd(),
            spec.id,
            ok=bool(run.ok),
            usage=getattr(run, "usage", None),
            cost_usd=getattr(run, "cost_usd", None),
            rate_limited=bool(getattr(run, "rate_limited", False)),
            rate_limit_info=getattr(run, "rate_limit_info", None),
            error=run.error or None,
        )
        return {
            "harnessId": spec.id,
            "ok": bool(run.ok),
            "text": run.final_text or "",
            "error": run.error or None,
            "model": model.strip() or None,
            "sessionReused": session_reused,
            "rateLimited": bool(getattr(run, "rate_limited", False)),
        }

    if spec.id == "antigravity":
        from src.agents.backends.antigravity import run_personal_antigravity

        res = await run_personal_antigravity(clean_prompt, timeout=clamped_timeout)
        return {
            "harnessId": spec.id,
            "ok": not res.error,
            "text": res.text or "",
            "error": res.error or None,
            "model": model.strip() or None,
        }

    if spec.id == "deepseek-harness":
        from src.agents.backends.deepseek_harness import run_personal_deepseek_harness

        res = await run_personal_deepseek_harness(clean_prompt, timeout=clamped_timeout)
        return {
            "harnessId": spec.id,
            "ok": not res.error,
            "text": res.text or "",
            "error": res.error or None,
            "model": model.strip() or None,
        }

    if spec.id == "pi":
        from src.agents.backends.pi import personal_pi_binding, run_personal_pi

        binding = await personal_pi_binding()
        if not binding:
            return {
                "harnessId": spec.id,
                "ok": False,
                "text": "",
                "error": "请先在本机 Pi 中完成模型和登录配置。",
                "model": model.strip() or None,
            }
        res = await run_personal_pi(clean_prompt, credential_binding=binding, timeout=clamped_timeout)
        return {
            "harnessId": spec.id,
            "ok": not res.error,
            "text": res.text or "",
            "error": res.error or None,
            "model": model.strip() or None,
        }

    # ACP 家族（gemini-cli / opencode / qwen-code）：标准 JSON-RPC 2.0 ACP 会话，默认全拒绝权限（只读纯文本）
    cmd = ACP_COMMANDS.get(spec.id)
    if not cmd:
        return {"harnessId": spec.id, "ok": False, "text": "", "error": "该 Harness 暂不支持统一试跑", "model": None}
    binary = await asyncio.to_thread(worker_binary, cmd[0])
    if not binary:
        return {"harnessId": spec.id, "ok": False, "text": "", "error": f"本机尚未安装 {spec.name}", "model": None}

    argv = [binary, *cmd[1:]]
    with tempfile.TemporaryDirectory(prefix=f"vorto-acp-{spec.id}-") as work_dir:
        session_kwargs: Dict[str, Any] = {"cwd": work_dir, "env": framework_env(spec.id)}
        if decide is not None:
            session_kwargs["decide"] = decide
        if team_acp is not None:                  # 团队工具（ADR-038 第 2 步）：本机 HTTP MCP，框架不支持就不给
            session_kwargs["mcp_servers"] = [team_acp]
            session_kwargs["decide"] = _allow_team_tools(session_kwargs.get("decide"))
        if execution_ref is not None:
            session_kwargs["execution_ref"] = execution_ref
        if on_snapshot is not None:
            session_kwargs["on_snapshot"] = on_snapshot
        if on_text_chunk is not None:
            session_kwargs["on_text_chunk"] = on_text_chunk
        session = AcpSession(argv, **session_kwargs)
        try:
            res = await session.run(clean_prompt, timeout=clamped_timeout)
        except AcpError as error:
            from src.agents.harness_quotas import record_harness_usage

            err_s = str(error)
            rl = any(sig in err_s.lower() for sig in ("rate limit", "rate_limit", "quota", "429"))
            record_harness_usage(usage_root or session_root or os.getcwd(), spec.id, ok=False, rate_limited=rl, error=err_s)
            return {"harnessId": spec.id, "ok": False, "text": "", "error": err_s, "model": model.strip() or None,
                    "rateLimited": rl}
    from src.agents.harness_quotas import record_harness_usage

    err_s = str(res.error or "")
    rl = bool(err_s) and any(sig in err_s.lower() for sig in ("rate limit", "rate_limit", "quota", "429"))
    record_harness_usage(usage_root or session_root or os.getcwd(), spec.id, ok=not res.error, rate_limited=rl, error=err_s or None)
    return {
        "harnessId": spec.id,
        "ok": not res.error,
        "text": res.text or "",
        "error": res.error or None,
        "model": model.strip() or None,
        "rateLimited": rl,
    }
