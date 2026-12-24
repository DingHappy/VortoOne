"""PTY 运行器与统一 ToolAdapter 契约测试（离线、确定性、隔离环境变量）。"""

from __future__ import annotations

import asyncio
import sys

import pytest

from src.agents.backends.execution import ExecutionState
from src.agents.backends.pty_runner import PtyDisabledError, PtySpawnConfig, spawn_pty
from src.agents.backends.tool_adapters import (
    BuiltinAssistantAdapter,
    CliAgentAdapter,
    CliAgentSpec,
    PtyTerminalAdapter,
    ToolPromptContext,
    _extract_stream_json_events,
    default_tool_registry,
)
from src.sandbox import policy as sandbox_policy


async def test_spawn_pty_fails_closed_when_shell_disabled(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox_policy, "shell_enabled", lambda: False)
    with pytest.raises(PtyDisabledError):
        await spawn_pty(PtySpawnConfig(argv=("/bin/echo", "hi"), cwd=str(tmp_path)))


async def test_spawn_pty_streams_output_strips_secrets_and_reports_exit_code(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox_policy, "shell_enabled", lambda: True)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "super-secret-admin-token")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-host-key-123456789")
    monkeypatch.setenv("VORTOONE_SANDBOX", "off")

    chunks: list[bytes] = []
    proc = await spawn_pty(
        PtySpawnConfig(
            argv=(
                sys.executable,
                "-c",
                "import os, sys; print('HELLO_PTY'); "
                "print('LEAK_API=' + os.environ.get('VORTOONE_API_TOKEN', '')); "
                "print('LEAK_OAI=' + os.environ.get('OPENAI_API_KEY', '')); "
                "sys.exit(7)",
            ),
            cwd=str(tmp_path),
            use_sandbox=False,
        ),
        on_output=lambda data: chunks.append(data),
    )
    code = await proc.wait()
    text = b"".join(chunks).decode("utf-8", errors="replace")
    assert code == 7
    assert "HELLO_PTY" in text
    assert "super-secret-admin-token" not in text
    assert "sk-secret-host-key-123456789" not in text
    assert "LEAK_API=\r\n" in text or "LEAK_API=\n" in text


async def test_pty_interactive_write_resize_and_terminate(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox_policy, "shell_enabled", lambda: True)
    monkeypatch.setenv("VORTOONE_SANDBOX", "off")

    chunks: list[bytes] = []
    got_echo = asyncio.Event()

    def _on_data(data: bytes) -> None:
        chunks.append(data)
        if b"GOT:PING_OK" in b"".join(chunks):
            got_echo.set()

    proc = await spawn_pty(
        PtySpawnConfig(
            argv=(
                sys.executable,
                "-u",
                "-c",
                "import sys\n"
                "for line in sys.stdin:\n"
                "    print('GOT:' + line.strip(), flush=True)\n",
            ),
            cwd=str(tmp_path),
            use_sandbox=False,
        ),
        on_output=_on_data,
    )
    try:
        proc.resize(100, 30)
        await proc.write(b"PING_OK\n")
        await asyncio.wait_for(got_echo.wait(), timeout=5.0)
        assert b"GOT:PING_OK" in b"".join(chunks)
    finally:
        exit_code = await proc.terminate(grace_seconds=1.0)
    assert exit_code is not None
    assert proc.running is False


def test_stream_json_parser_extracts_text_session_usage_and_rate_limit():
    raw = "\n".join(
        [
            '{"type":"system","session_id":"sess_abc123"}',
            '{"type":"assistant","message":{"content":[{"type":"text","text":"已修复登录校验"}]}}',
            '{"type":"result","result":"全部测试通过","usage":{"input_tokens":120,"output_tokens":45},"total_cost_usd":0.012}',
            '{"type":"rate_limit_event","status":"throttled"}',
        ]
    )
    text, sid, usage, events, limited = _extract_stream_json_events(raw)
    assert sid == "sess_abc123"
    assert "已修复登录校验" in text and "全部测试通过" in text
    assert usage.input_tokens == 120 and usage.output_tokens == 45 and usage.cost_usd == 0.012
    assert len(events) == 4
    assert limited is True


async def test_default_registry_adapters_and_fake_cli_turn(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox_policy, "shell_enabled", lambda: True)
    monkeypatch.setenv("VORTOONE_SANDBOX", "off")

    registry = default_tool_registry(builtin_runner=lambda ctx: asyncio.sleep(0, result=f"echo:{ctx.prompt}"))
    ids = set(registry.list_ids())
    assert {"claude-code", "codex", "opencode", "gemini-cli", "qwen-code", "builtin", "terminal", "browser"} <= ids

    builtin = registry.get("builtin")
    assert isinstance(builtin, BuiltinAssistantAdapter)
    out = await builtin.run_prompt_turn(ToolPromptContext(session_id="ts_1", cwd=str(tmp_path), prompt="你好"))
    assert out.state == ExecutionState.FINISHED and out.text == "echo:你好"

    term = PtyTerminalAdapter()
    term_out = await term.run_prompt_turn(
        ToolPromptContext(session_id="ts_2", cwd=str(tmp_path), prompt="echo VERIFY_OK")
    )
    assert term_out.state == ExecutionState.FINISHED and term_out.exit_code == 0
    assert "VERIFY_OK" in term_out.text

    # 模拟 CLI 适配器走真实子进程（使用当前 python 可执行文件）
    spec = CliAgentSpec(
        tool_id="mock-cli",
        name="Mock CLI",
        vendor="Test",
        binary_name=sys.executable,
        interactive_args=(),
        prompt_argv_builder=lambda b, p, _s: (
            b,
            "-c",
            f"import json; print(json.dumps({{'type':'result','session_id':'ns_1','result':'ok:'+{p!r}}}))",
        ),
        capabilities=frozenset({"structured_stream"}),
        summary_zh="mock",
        summary_en="mock",
        install_url="",
        auth_command="",
    )
    adapter = CliAgentAdapter(spec)
    monkeypatch.setattr(adapter, "_resolve_binary", lambda: sys.executable)
    cli_out = await adapter.run_prompt_turn(
        ToolPromptContext(session_id="ts_3", cwd=str(tmp_path), prompt="fix bug")
    )
    assert cli_out.state == ExecutionState.FINISHED
    assert cli_out.native_session_id == "ns_1"
    assert cli_out.text == "ok:fix bug"
