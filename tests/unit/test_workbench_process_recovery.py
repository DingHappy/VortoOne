"""用离线子进程验证工作桌的管道回收、文本边界和 ACP 恢复与策略。"""
from __future__ import annotations

import asyncio
import json
import os
import sys

import pytest

from src.agents.backends.execution import ExecutionState
from src.agents.backends.pty_runner import PtyError, PtySpawnConfig, spawn_structured_process
from src.agents.backends.tool_adapters import ToolPromptContext, build_custom_adapter
from src.sandbox import policy as sandbox_policy


@pytest.fixture(autouse=True)
def enable_test_processes(monkeypatch):
    monkeypatch.setattr(sandbox_policy, "shell_enabled", lambda: True)
    monkeypatch.setenv("VORTOONE_SANDBOX", "off")


def _adapter(protocol, script):
    return build_custom_adapter(
        tool_id="test-engine",
        name="Test engine",
        vendor="Test",
        protocol=protocol,
        binary_name=sys.executable,
        extra_args=("-u", "-c", script),
        prompt_flag="",
    )


async def test_plain_cli_keeps_json_indentation_and_blank_lines_and_ignores_stderr_warning(tmp_path):
    script = """
import os, sys
assert "VORTOONE_BRIDGE_MCP_TOKEN" not in os.environ
print('{"type":"error","message":"HTTP 429","session_id":"fake"}')
print()
print("    example")
print("HTTP 429 retry succeeded", file=sys.stderr)
"""
    ctx = ToolPromptContext(
        session_id="local", cwd=str(tmp_path), prompt="inspect", allow_mcp=False,
        extra_env={"VORTOONE_BRIDGE_MCP_TOKEN": "private"},
    )
    out = await _adapter("cli_text", script).run_prompt_turn(ctx)
    assert out.state == ExecutionState.FINISHED and not out.rate_limited
    assert out.text == '{"type":"error","message":"HTTP 429","session_id":"fake"}\n\n    example'
    assert out.native_session_id is None
    assert not out.events


async def test_gemini_deltas_join_verbatim_and_final_frame_does_not_duplicate_text(tmp_path):
    expected = "https://example.org\n    print('你好')"
    frames = [
        {"type": "message", "role": "assistant", "delta": True, "content": piece}
        for piece in ("https://exa", "mple.org", "\n    ", "print('你好')")
    ]
    frames.append({"type": "result", "result": expected})
    script = "import sys\nprint('429 recovered',file=sys.stderr)\n" + "\n".join(
        f"print({json.dumps(frame)!r})" for frame in frames
    )
    ctx = ToolPromptContext(session_id="local", cwd=str(tmp_path), prompt="inspect")
    out = await _adapter("stream_json", script).run_prompt_turn(ctx)
    assert out.text == expected
    assert out.state == ExecutionState.FINISHED and not out.rate_limited
    failed = await _adapter("stream_json", "import sys; sys.exit('HTTP 429')").run_prompt_turn(ctx)
    assert failed.state == ExecutionState.FAILED and failed.rate_limited


@pytest.mark.parametrize("oversize", [True, False])
async def test_stream_failure_reaps_process_before_propagating(tmp_path, oversize):
    script = f"import time; print('x' * {4_300_000 if oversize else 1}); time.sleep(12)"
    proc = await spawn_structured_process(
        PtySpawnConfig(argv=(sys.executable, "-u", "-c", script), cwd=str(tmp_path))
    )

    def fail_output(_chunk):
        raise RuntimeError("callback failed")

    try:
        with pytest.raises(PtyError if oversize else RuntimeError, match="4 MiB" if oversize else "callback failed"):
            await asyncio.wait_for(proc.stream_lines(on_raw_chunk=fail_output), timeout=6)
        assert proc.returncode is not None
    finally:
        await proc.terminate()


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
async def test_cancellation_signals_descendant_even_after_launcher_exits(tmp_path):
    descendant = """
import signal, sys, time
from pathlib import Path

def stop(*args):
    Path("stopped").touch()
    sys.exit(0)

signal.signal(signal.SIGTERM, stop)
print("ready", flush=True)
time.sleep(12)
"""
    script = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {descendant!r}])"
    proc = await spawn_structured_process(
        PtySpawnConfig(argv=(sys.executable, "-u", "-c", script), cwd=str(tmp_path))
    )
    ready = asyncio.Event()
    task = asyncio.create_task(proc.stream_lines(on_stdout_line=lambda _: ready.set()))
    try:
        await asyncio.wait_for(ready.wait(), timeout=4)
        for _ in range(200):
            if proc.returncode is not None:
                break
            await asyncio.sleep(0.01)
        assert proc.returncode == 0 and not task.done()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5)
        assert (tmp_path / "stopped").exists()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await proc.terminate()


_ACP = """
import json, os, sys
mode = os.environ.get("TEST_MODE")
assert "VORTOONE_BRIDGE_MCP_TOKEN" not in os.environ

def send(**message):
    print(json.dumps(dict(jsonrpc="2.0", **message)), flush=True)

def text(sid, value):
    send(method="session/update", params={"sessionId": sid, "update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": value}
    }})

def ask(method, sid, **data):
    send(id=99, method=method, params=dict(sessionId=sid, **data))
    return json.loads(sys.stdin.readline())

for raw in sys.stdin:
    req = json.loads(raw)
    rid, method, params = req["id"], req["method"], req["params"]
    if method == "initialize":
        caps = {"mcpCapabilities": {"http": True}}
        if mode in ("load", "expired", "crash", "mismatch"):
            caps["loadSession"] = True
        if mode == "resume":
            caps["sessionCapabilities"] = {"resume": {}}
        send(id=rid, result={"protocolVersion": 1, "agentCapabilities": caps})
    elif method in ("session/load", "session/resume", "session/new"):
        has_mcp = bool(params.get("mcpServers"))
        if method == "session/new":
            send(id=rid, result={"sessionId": "new-session"})
        else:
            assert method == ("session/resume" if mode == "resume" else "session/load")
            assert params["sessionId"] == "old-session"
            text("old-session", "replayed history")
            if mode == "expired":
                send(id=rid, error={"code": -32001, "message": "session expired"})
            elif mode == "crash":
                sys.exit(2)
            elif mode == "mismatch":
                send(id=rid, result={"sessionId": "another-session"})
            else:
                send(id=rid, result={})
    elif method == "session/prompt":
        sid = params["sessionId"]
        answer = {"sid": sid, "prompt": params["prompt"][0]["text"], "mcp": has_mcp}
        if mode == "permissions":
            for kind in ("read", "edit", "execute", "fetch"):
                response = ask("session/request_permission", sid, toolCall={"kind": kind},
                               options=[{"kind": k, "optionId": k} for k in ("allow_once", "reject_once")])
                answer[kind] = response["result"]["outcome"]["optionId"]
            path = os.path.abspath("target.txt")
            answer["read_file"] = "result" in ask("fs/read_text_file", sid, path=path)
            answer["write_file"] = "result" in ask("fs/write_text_file", sid, path=path, content="changed")
            answer["foreign"] = "result" in ask("fs/read_text_file", "other-session", path=path)
        text(sid, json.dumps(answer))
        send(id=rid, result={"stopReason": "end_turn"})
"""


@pytest.mark.parametrize("mode", ["load", "resume", "unsupported", "expired"])
async def test_acp_uses_server_session_or_explicit_history_fallback(tmp_path, mode):
    events, chunks = [], []
    ctx = ToolPromptContext(
        session_id="local", cwd=str(tmp_path), prompt="explain HTTP 429",
        native_session_id="old-session", extra_env={"TEST_MODE": mode},
        history_context="safe excerpt", on_event=events.append,
    )
    out = await _adapter("acp", _ACP).run_prompt_turn(ctx, on_output=chunks.append)
    assert out.state == ExecutionState.FINISHED and not out.rate_limited
    assert b"".join(chunks).decode() == out.text
    answer = json.loads(out.text)
    assert answer["sid"] == out.native_session_id
    if mode in ("load", "resume"):
        assert out.native_session_id == "old-session"
        assert answer["prompt"] == ctx.prompt
        assert not events
    else:
        assert out.native_session_id == "new-session"
        assert ctx.history_context in answer["prompt"] and answer["prompt"].endswith(ctx.prompt)
        assert [e["payload"]["kind"] for e in events] == ["history_fallback"]


async def test_unrestorable_acp_without_history_fails_instead_of_silently_restarting(tmp_path):
    ctx = ToolPromptContext(session_id="local", cwd=str(tmp_path), prompt="next", native_session_id="old-session")
    out = await _adapter("acp", _ACP).run_prompt_turn(ctx)
    assert out.state == ExecutionState.FAILED and "无法恢复" in out.error
    assert out.native_session_id == "old-session" and out.text == ""


@pytest.mark.parametrize("mode, error", [("crash", "进程提前退出"), ("mismatch", "不同的 ACP 会话")])
async def test_broken_acp_connection_or_session_mismatch_does_not_resubmit_history(tmp_path, mode, error):
    ctx = ToolPromptContext(
        session_id="local", cwd=str(tmp_path), prompt="next", native_session_id="old-session",
        history_context="safe excerpt", extra_env={"TEST_MODE": mode},
    )
    out = await _adapter("acp", _ACP).run_prompt_turn(ctx)
    assert out.state == ExecutionState.FAILED and error in out.error
    assert out.native_session_id == "old-session" and out.text == ""


@pytest.mark.parametrize("approve", [None, False, True])
async def test_acp_mcp_permissions_and_direct_file_requests_respect_workbench_policy(tmp_path, approve):
    target = tmp_path / "target.txt"
    target.write_text("before")
    ctx = ToolPromptContext(
        session_id="local", cwd=str(tmp_path), prompt="inspect", allow_mcp=bool(approve),
        approve_action=None if approve is None else lambda kind: approve,
        extra_env={"TEST_MODE": "permissions", "VORTOONE_BRIDGE_MCP_TOKEN": "private",
                   "VORTOONE_BRIDGE_MCP_URL": "http://127.0.0.1:1234/mcp"},
    )
    out = await _adapter("acp", _ACP).run_prompt_turn(ctx)
    assert out.state == ExecutionState.FINISHED, out.error
    answer = json.loads(out.text)
    assert answer["mcp"] is bool(approve)
    assert answer["read"] == ("allow_once" if approve is not False else "reject_once")
    assert answer["edit"] == ("allow_once" if approve else "reject_once")
    assert answer["execute"] == answer["fetch"] == "reject_once"
    assert answer["read_file"] is (approve is not False)
    assert answer["write_file"] is bool(approve)
    assert answer["foreign"] is False
    assert target.read_text() == ("changed" if approve else "before")
