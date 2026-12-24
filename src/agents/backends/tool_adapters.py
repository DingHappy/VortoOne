"""个人工具聚合空间统一工具适配器合同与标准实现（ADR-043 Phase 1 PR-2）。

分层边界（由 ``tests/unit/test_layering.py`` 钉住）：
- 仅依赖标准库、``src.sandbox.policy``、``src.agents.backends.execution`` 与 ``src.agents.backends.pty_runner``。
- 不导入 ``workflow`` / ``gateway`` / ``scheduling`` / ``web`` / ``im``。
- 通过一套标准协议承载 4 类工具（Agent CLI / PTY Terminal / Builtin Assistant / Interactive Browser），
  消除为单个外部客户端编写几十个特化粘合文件的维护黑洞。
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import shutil
import time
from typing import Any, Awaitable, Callable, Literal, Mapping, Optional, Protocol

from src.agents.backends.execution import (
    ExecutionRef,
    ExecutionState,
    ExecutionUsage,
    new_run_id,
    process_instance,
)
from src.agents.backends.pty_runner import (
    PtyDisabledError,
    PtyOutputCallback,
    PtyProcess,
    PtySpawnConfig,
    spawn_pty,
)
from src.sandbox import policy as sandbox_policy

ToolKindLiteral = Literal["agent_cli", "terminal", "interactive"]


@dataclass(frozen=True)
class ToolProbeInfo:
    tool_id: str
    name: str
    vendor: str
    tool_kind: ToolKindLiteral
    status: Literal["ready", "cli_missing", "shell_disabled", "unavailable"]
    binary_name: str
    binary_path: Optional[str]
    capabilities: tuple[str, ...]
    summary_zh: str
    summary_en: str
    install_url: str = ""
    auth_command: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["capabilities"] = list(self.capabilities)
        return data


@dataclass(frozen=True)
class ToolPromptContext:
    session_id: str
    cwd: str
    prompt: str
    native_session_id: Optional[str] = None
    require_isolation: bool = False
    extra_env: Mapping[str, str] = field(default_factory=dict)
    # 由服务端鉴权后填充，内置助理只读取该主体名下的当前会话。
    owner_subject: str = ""


@dataclass(frozen=True)
class ToolTurnOutcome:
    ref: ExecutionRef
    state: ExecutionState
    text: str
    exit_code: Optional[int] = None
    native_session_id: Optional[str] = None
    usage: ExecutionUsage = field(default_factory=ExecutionUsage)
    events: tuple[dict[str, Any], ...] = ()
    error: str = ""
    rate_limited: bool = False


class ToolAdapter(Protocol):
    tool_id: str
    name: str
    vendor: str
    tool_kind: ToolKindLiteral
    capabilities: frozenset[str]

    def probe(self) -> ToolProbeInfo: ...

    async def spawn_interactive_pty(
        self,
        *,
        cwd: str,
        cols: int = 120,
        rows: int = 36,
        require_isolation: bool = False,
        extra_env: Optional[Mapping[str, str]] = None,
        on_output: Optional[PtyOutputCallback] = None,
    ) -> PtyProcess: ...

    async def run_prompt_turn(
        self,
        ctx: ToolPromptContext,
        *,
        on_output: Optional[PtyOutputCallback] = None,
    ) -> ToolTurnOutcome: ...


def _detect_rate_limit(text: str) -> bool:
    lowered = (text or "").lower()
    return any(
        needle in lowered
        for needle in (
            "rate_limit",
            "rate limit",
            "quota exceeded",
            "usage limit",
            "too many requests",
            "429",
        )
    )


def _extract_stream_json_events(
    raw_output: str, *, failed: bool = False,
) -> tuple[str, Optional[str], ExecutionUsage, list[dict[str, Any]], bool]:
    """宽容解析 Claude Code / Codex / ACP CLI 的 JSONL 输出，同时兼容纯文本输出。"""
    text_parts: list[str] = []
    parsed_events: list[dict[str, Any]] = []
    native_sid: Optional[str] = None
    in_tok: Optional[int] = None
    out_tok: Optional[int] = None
    cost: Optional[float] = None
    rate_limited = False
    codex_answer = ""

    for raw_line in (raw_output or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if not line.startswith("{"):
            text_parts.append(raw_line)
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            text_parts.append(raw_line)
            continue
        if not isinstance(obj, dict):
            continue
        parsed_events.append(obj)
        ev_type = str(obj.get("type") or "")
        # Claude 每轮也会发送正常额度通知。只按明确拒绝/错误判断，
        # 避免把讨论 HTTP 429 的正常答复当成限流。
        if ev_type == "rate_limit_event":
            info = obj.get("rate_limit_info")
            status = info.get("status") if isinstance(info, dict) else obj.get("status")
            if str(status).lower() in {"rejected", "throttled"}:
                rate_limited = True
        if ev_type in {"error", "turn.failed"} or obj.get("error") or obj.get("is_error"):
            detail = obj.get("error") or obj.get("message") or obj.get("result") or obj.get("errors")
            if _detect_rate_limit(str(detail)):
                rate_limited = True
        item = obj.get("item")
        if ev_type == "item.completed" and isinstance(item, dict) and item.get("type") == "agent_message":
            # 与 external_workers.fold_event 一致，最后一条才是 Codex 结论。
            if isinstance(item.get("text"), str) and item["text"].strip():
                codex_answer = item["text"].strip()
        for key in ("session_id", "thread_id", "conversation_id"):
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                native_sid = val.strip()
        result_val = obj.get("result")
        if isinstance(result_val, str) and result_val.strip():
            # Claude 的 result 通常会原样重发最后一条 assistant 消息。
            if not text_parts or text_parts[-1].strip() != result_val.strip():
                text_parts.append(result_val)
        elif ev_type in ("assistant", "message", "text"):
            content = obj.get("text") or obj.get("content")
            if isinstance(content, str) and content:
                text_parts.append(content)
            elif isinstance(obj.get("message"), dict):
                msg_content = obj["message"].get("content")
                if isinstance(msg_content, list):
                    for block in msg_content:
                        if isinstance(block, dict) and block.get("type") == "text":
                            bt = block.get("text")
                            if isinstance(bt, str) and bt:
                                text_parts.append(bt)
        usage = obj.get("usage")
        if isinstance(usage, dict):
            if isinstance(usage.get("input_tokens"), int):
                in_tok = usage["input_tokens"]
            if isinstance(usage.get("output_tokens"), int):
                out_tok = usage["output_tokens"]
        if isinstance(obj.get("total_cost_usd"), (int, float)) and not isinstance(obj.get("total_cost_usd"), bool):
            cost = float(obj["total_cost_usd"])

    combined = codex_answer or "\n".join(part for part in text_parts if part).strip()
    if failed and _detect_rate_limit(combined):
        rate_limited = True
    usage_obj = ExecutionUsage(input_tokens=in_tok, output_tokens=out_tok, cost_usd=cost)
    return combined, native_sid, usage_obj, parsed_events, rate_limited


async def _wait_for_turn(proc: PtyProcess) -> int:
    """结构化回合独占子进程，取消完成前必须回收，交接才可复用工作树。"""
    try:
        return await proc.wait()
    except asyncio.CancelledError:
        await proc.terminate()
        raise


class PtyTerminalAdapter:
    """宿主机隔离 PTY 终端适配器。"""

    tool_id = "terminal"
    name = "Terminal"
    vendor = "Local Shell"
    tool_kind: ToolKindLiteral = "terminal"
    capabilities = frozenset({"pty", "worktree"})

    def __init__(self, shell_binary: Optional[str] = None) -> None:
        self._shell_override = shell_binary

    def _shell(self) -> str:
        if self._shell_override:
            return self._shell_override
        env_shell = os.environ.get("SHELL", "").strip()
        if env_shell and Path(env_shell).is_file():
            return env_shell
        return shutil.which("zsh") or shutil.which("bash") or "/bin/sh"

    def probe(self) -> ToolProbeInfo:
        shell_bin = self._shell()
        status: Literal["ready", "cli_missing", "shell_disabled", "unavailable"] = (
            "ready" if sandbox_policy.shell_enabled() else "shell_disabled"
        )
        return ToolProbeInfo(
            tool_id=self.tool_id,
            name=self.name,
            vendor=self.vendor,
            tool_kind=self.tool_kind,
            status=status,
            binary_name=Path(shell_bin).name,
            binary_path=shell_bin,
            capabilities=tuple(sorted(self.capabilities)),
            summary_zh="隔离工作树内的交互式本机终端（支持 PTY 渲染与沙箱写保护）",
            summary_en="Interactive local PTY terminal scoped to the desk worktree",
        )

    async def spawn_interactive_pty(
        self,
        *,
        cwd: str,
        cols: int = 120,
        rows: int = 36,
        require_isolation: bool = False,
        extra_env: Optional[Mapping[str, str]] = None,
        on_output: Optional[PtyOutputCallback] = None,
    ) -> PtyProcess:
        shell_bin = self._shell()
        argv = (shell_bin,) if self._shell_override else (shell_bin, "-l")
        return await spawn_pty(
            PtySpawnConfig(
                argv=argv,
                cwd=cwd,
                cols=cols,
                rows=rows,
                require_isolation=require_isolation,
                extra_env=extra_env,
            ),
            on_output=on_output,
        )

    async def run_prompt_turn(
        self,
        ctx: ToolPromptContext,
        *,
        on_output: Optional[PtyOutputCallback] = None,
    ) -> ToolTurnOutcome:
        """在非交互模式下运行单条终端命令并返回精确退出码。"""
        ref = ExecutionRef(
            backend_id=self.tool_id,
            instance_id=process_instance(self.tool_id),
            run_id=new_run_id(),
            session_id=ctx.session_id,
        )
        chunks: list[bytes] = []

        async def _capture(chunk: bytes) -> None:
            chunks.append(chunk)
            if on_output is not None:
                res = on_output(chunk)
                if asyncio.iscoroutine(res) or isinstance(res, Awaitable):
                    await res

        try:
            proc = await spawn_pty(
                PtySpawnConfig(
                    argv=("/bin/sh", "-c", ctx.prompt),
                    cwd=ctx.cwd,
                    require_isolation=ctx.require_isolation,
                    extra_env=ctx.extra_env,
                ),
                on_output=_capture,
            )
            exit_code = await _wait_for_turn(proc)
        except PtyDisabledError as err:
            return ToolTurnOutcome(
                ref=ref,
                state=ExecutionState.FAILED,
                text="",
                exit_code=None,
                error=str(err),
            )
        output = b"".join(chunks).decode("utf-8", errors="replace").strip()
        state = ExecutionState.FINISHED if exit_code == 0 else ExecutionState.FAILED
        return ToolTurnOutcome(
            ref=ref,
            state=state,
            text=output,
            exit_code=exit_code,
            error="" if exit_code == 0 else f"命令退出码 {exit_code}",
        )


@dataclass(frozen=True)
class CliAgentSpec:
    tool_id: str
    name: str
    vendor: str
    binary_name: str
    interactive_args: tuple[str, ...]
    prompt_argv_builder: Callable[[str, str, Optional[str]], tuple[str, ...]]
    capabilities: frozenset[str]
    summary_zh: str
    summary_en: str
    install_url: str
    auth_command: str


def _claude_prompt_argv(binary: str, prompt: str, native_sid: Optional[str]) -> tuple[str, ...]:
    argv = [binary, "-p", prompt, "--output-format", "stream-json", "--verbose"]
    if native_sid:
        argv.extend(["--resume", native_sid])
    return tuple(argv)


def _codex_prompt_argv(binary: str, prompt: str, native_sid: Optional[str]) -> tuple[str, ...]:
    if native_sid:
        return (binary, "exec", "resume", native_sid, prompt, "--json")
    return (binary, "exec", "--json", prompt)


def _generic_acp_prompt_argv(binary: str, prompt: str, _native_sid: Optional[str]) -> tuple[str, ...]:
    return (binary, "run", prompt)


class CliAgentAdapter:
    """标准外部编码 CLI 适配器（Claude Code / Codex / OpenCode / Gemini CLI / Qwen Code）。"""

    tool_kind: ToolKindLiteral = "agent_cli"

    def __init__(self, spec: CliAgentSpec) -> None:
        self.spec = spec
        self.tool_id = spec.tool_id
        self.name = spec.name
        self.vendor = spec.vendor
        self.capabilities = spec.capabilities

    def _resolve_binary(self) -> Optional[str]:
        return shutil.which(self.spec.binary_name)

    def probe(self) -> ToolProbeInfo:
        binary = self._resolve_binary()
        if not binary:
            status: Literal["ready", "cli_missing", "shell_disabled", "unavailable"] = "cli_missing"
        elif not sandbox_policy.shell_enabled():
            status = "shell_disabled"
        else:
            status = "ready"
        return ToolProbeInfo(
            tool_id=self.tool_id,
            name=self.name,
            vendor=self.vendor,
            tool_kind=self.tool_kind,
            status=status,
            binary_name=self.spec.binary_name,
            binary_path=binary,
            capabilities=tuple(sorted(self.capabilities)),
            summary_zh=self.spec.summary_zh,
            summary_en=self.spec.summary_en,
            install_url=self.spec.install_url,
            auth_command=self.spec.auth_command,
        )

    async def spawn_interactive_pty(
        self,
        *,
        cwd: str,
        cols: int = 120,
        rows: int = 36,
        require_isolation: bool = False,
        extra_env: Optional[Mapping[str, str]] = None,
        on_output: Optional[PtyOutputCallback] = None,
    ) -> PtyProcess:
        binary = self._resolve_binary()
        if not binary:
            raise PtyDisabledError(f"本机未安装 {self.name} CLI（未找到 `{self.spec.binary_name}`）")
        return await spawn_pty(
            PtySpawnConfig(
                argv=(binary, *self.spec.interactive_args),
                cwd=cwd,
                cols=cols,
                rows=rows,
                require_isolation=require_isolation,
                extra_env=extra_env,
            ),
            on_output=on_output,
        )

    async def run_prompt_turn(
        self,
        ctx: ToolPromptContext,
        *,
        on_output: Optional[PtyOutputCallback] = None,
    ) -> ToolTurnOutcome:
        ref = ExecutionRef(
            backend_id=self.tool_id,
            instance_id=process_instance(self.tool_id),
            run_id=new_run_id(),
            session_id=ctx.session_id,
        )
        binary = self._resolve_binary()
        if not binary:
            return ToolTurnOutcome(
                ref=ref,
                state=ExecutionState.FAILED,
                text="",
                error=f"本机未安装 {self.name} CLI（未找到 `{self.spec.binary_name}`）",
            )
        argv = self.spec.prompt_argv_builder(binary, ctx.prompt, ctx.native_session_id)
        chunks: list[bytes] = []

        async def _capture(chunk: bytes) -> None:
            chunks.append(chunk)
            if on_output is not None:
                res = on_output(chunk)
                if asyncio.iscoroutine(res) or isinstance(res, Awaitable):
                    await res

        try:
            proc = await spawn_pty(
                PtySpawnConfig(
                    argv=argv,
                    cwd=ctx.cwd,
                    require_isolation=ctx.require_isolation,
                    extra_env=ctx.extra_env,
                ),
                on_output=_capture,
            )
            exit_code = await _wait_for_turn(proc)
        except PtyDisabledError as err:
            return ToolTurnOutcome(
                ref=ref,
                state=ExecutionState.FAILED,
                text="",
                error=str(err),
            )

        raw = b"".join(chunks).decode("utf-8", errors="replace")
        text, native_sid, usage, events, rate_limited = _extract_stream_json_events(raw, failed=exit_code != 0)
        if exit_code == 0 and not rate_limited:
            state = ExecutionState.FINISHED
            err_msg = ""
        else:
            state = ExecutionState.FAILED
            err_msg = "引擎触发额度限流" if rate_limited else f"{self.name} 退出码 {exit_code}"
        return ToolTurnOutcome(
            ref=ref,
            state=state,
            text=text,
            exit_code=exit_code,
            native_session_id=native_sid or ctx.native_session_id,
            usage=usage,
            events=tuple(events),
            error=err_msg,
            rate_limited=rate_limited,
        )


BuiltinTurnRunner = Callable[[ToolPromptContext], Awaitable[str]]


class BuiltinAssistantAdapter:
    """内置 VortoOne 私人助理适配器（不依赖外部 CLI，支持调用方注入真实模型回合）。"""

    tool_id = "builtin"
    name = "VortoOne Assistant"
    vendor = "VortoOne"
    tool_kind: ToolKindLiteral = "agent_cli"
    capabilities = frozenset({"resume"})

    def __init__(self, runner: Optional[BuiltinTurnRunner] = None) -> None:
        self._runner = runner

    def probe(self) -> ToolProbeInfo:
        ready = getattr(self._runner, "ready", None)
        available = self._runner is not None and (ready is None or ready())
        return ToolProbeInfo(
            tool_id=self.tool_id,
            name=self.name,
            vendor=self.vendor,
            tool_kind=self.tool_kind,
            status="ready" if available else "unavailable",
            binary_name="builtin",
            binary_path=None,
            capabilities=tuple(sorted(self.capabilities)),
            summary_zh="内置助理仅使用当前会话对话，不访问文件和工具" if available else "未配置符合工作台策略的对话模型",
            summary_en="Chat using this session only, with no file or tool access" if available else "No configured chat model meets the workbench policy",
        )

    async def spawn_interactive_pty(
        self,
        *,
        cwd: str,
        cols: int = 120,
        rows: int = 36,
        require_isolation: bool = False,
        extra_env: Optional[Mapping[str, str]] = None,
        on_output: Optional[PtyOutputCallback] = None,
    ) -> PtyProcess:
        raise PtyDisabledError("内置助理走结构化对话通道，不启动 PTY 终端")

    async def run_prompt_turn(
        self,
        ctx: ToolPromptContext,
        *,
        on_output: Optional[PtyOutputCallback] = None,
    ) -> ToolTurnOutcome:
        ref = ExecutionRef(
            backend_id=self.tool_id,
            instance_id=process_instance(self.tool_id),
            run_id=new_run_id(),
            session_id=ctx.session_id,
        )
        if self._runner is None:
            return ToolTurnOutcome(
                ref=ref,
                state=ExecutionState.FAILED,
                text="",
                error="内置助理模型运行器尚未绑定",
            )
        text = await self._runner(ctx)
        return ToolTurnOutcome(
            ref=ref,
            state=ExecutionState.FINISHED,
            text=text,
            exit_code=0,
            native_session_id=ctx.native_session_id or ctx.session_id,
            events=({"type": "assistant", "text": text, "at": time.time()},),
        )


class BrowserToolAdapter:
    """内嵌交互式浏览器面板适配器（前端复用 BrowserCard 观看/接管/交回协议）。"""

    tool_id = "browser"
    name = "Embedded Browser"
    vendor = "VortoOne"
    tool_kind: ToolKindLiteral = "interactive"
    capabilities = frozenset({"browser_live", "human_takeover"})

    def probe(self) -> ToolProbeInfo:
        return ToolProbeInfo(
            tool_id=self.tool_id,
            name=self.name,
            vendor=self.vendor,
            tool_kind=self.tool_kind,
            status="ready",
            binary_name="browser",
            binary_path=None,
            capabilities=tuple(sorted(self.capabilities)),
            summary_zh="内嵌实时浏览器面板，支持人工接管登录/验证码并交回 Agent 继续操作",
            summary_en="Embedded live browser pane with seamless human takeover",
        )

    async def spawn_interactive_pty(
        self,
        *,
        cwd: str,
        cols: int = 120,
        rows: int = 36,
        require_isolation: bool = False,
        extra_env: Optional[Mapping[str, str]] = None,
        on_output: Optional[PtyOutputCallback] = None,
    ) -> PtyProcess:
        raise PtyDisabledError("浏览器面板使用帧流协议，不启动 PTY 终端")

    async def run_prompt_turn(
        self,
        ctx: ToolPromptContext,
        *,
        on_output: Optional[PtyOutputCallback] = None,
    ) -> ToolTurnOutcome:
        ref = ExecutionRef(
            backend_id=self.tool_id,
            instance_id=process_instance(self.tool_id),
            run_id=new_run_id(),
            session_id=ctx.session_id,
        )
        return ToolTurnOutcome(
            ref=ref,
            state=ExecutionState.FINISHED,
            text="",
            exit_code=0,
        )


STANDARD_CLI_SPECS: tuple[CliAgentSpec, ...] = (
    CliAgentSpec(
        tool_id="claude-code",
        name="Claude Code",
        vendor="Anthropic",
        binary_name="claude",
        interactive_args=(),
        prompt_argv_builder=_claude_prompt_argv,
        capabilities=frozenset({"pty", "structured_stream", "resume", "worktree", "mcp_inject"}),
        summary_zh="Anthropic Claude Code CLI，支持结构化流事件、原生续聊与隔离工作树",
        summary_en="Anthropic Claude Code CLI with streaming JSON, resume, and isolated worktrees",
        install_url="https://docs.anthropic.com/en/docs/claude-code",
        auth_command="claude login",
    ),
    CliAgentSpec(
        tool_id="codex",
        name="ChatGPT (Codex)",
        vendor="OpenAI / ChatGPT",
        binary_name="codex",
        interactive_args=(),
        prompt_argv_builder=_codex_prompt_argv,
        capabilities=frozenset({"pty", "structured_stream", "resume", "worktree", "mcp_inject"}),
        summary_zh="OpenAI Codex CLI，复用 ChatGPT 订阅或 API 账号在工作树内独立运行",
        summary_en="OpenAI Codex CLI running cleanly in isolated worktrees via BYOS or gateway",
        install_url="https://developers.openai.com/codex/cli/",
        auth_command="codex login",
    ),
    CliAgentSpec(
        tool_id="opencode",
        name="OpenCode",
        vendor="OpenCode",
        binary_name="opencode",
        interactive_args=(),
        prompt_argv_builder=_generic_acp_prompt_argv,
        capabilities=frozenset({"pty", "acp", "worktree", "mcp_inject"}),
        summary_zh="开源多模型编码 CLI（支持 ACP 与本机/云端端点）",
        summary_en="Open-source multi-model coding CLI with ACP support",
        install_url="https://opencode.ai/",
        auth_command="opencode auth",
    ),
    CliAgentSpec(
        tool_id="gemini-cli",
        name="Gemini CLI",
        vendor="Google",
        binary_name="gemini",
        interactive_args=(),
        prompt_argv_builder=_generic_acp_prompt_argv,
        capabilities=frozenset({"pty", "acp", "worktree", "mcp_inject"}),
        summary_zh="Google Gemini CLI 编码与研究引擎",
        summary_en="Google Gemini CLI coding and research agent",
        install_url="https://github.com/google-gemini/gemini-cli",
        auth_command="gemini auth",
    ),
    CliAgentSpec(
        tool_id="qwen-code",
        name="Qwen Code",
        vendor="Alibaba Cloud",
        binary_name="qwen",
        interactive_args=(),
        prompt_argv_builder=_generic_acp_prompt_argv,
        capabilities=frozenset({"pty", "acp", "worktree", "mcp_inject"}),
        summary_zh="通义千问开源编码 CLI 引擎",
        summary_en="Qwen Code open-source coding CLI",
        install_url="https://github.com/QwenLM/qwen-code",
        auth_command="qwen auth",
    ),
)


class AdapterRegistry:
    """按 tool_id 管理所有统一工具适配器。"""

    def __init__(self, adapters: Optional[Mapping[str, ToolAdapter]] = None) -> None:
        self._adapters: dict[str, ToolAdapter] = dict(adapters or {})

    def register(self, adapter: ToolAdapter) -> None:
        self._adapters[adapter.tool_id] = adapter

    def get(self, tool_id: str) -> Optional[ToolAdapter]:
        return self._adapters.get(tool_id)

    def list_ids(self) -> tuple[str, ...]:
        return tuple(self._adapters.keys())

    def probe_all(self) -> list[ToolProbeInfo]:
        return [adapter.probe() for adapter in self._adapters.values()]


def default_tool_registry(
    *,
    builtin_runner: Optional[BuiltinTurnRunner] = None,
) -> AdapterRegistry:
    registry = AdapterRegistry()
    for spec in STANDARD_CLI_SPECS:
        registry.register(CliAgentAdapter(spec))
    registry.register(BuiltinAssistantAdapter(runner=builtin_runner))
    registry.register(PtyTerminalAdapter())
    registry.register(BrowserToolAdapter())
    return registry
