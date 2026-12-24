"""ADR-043 Phase 6 单元测试：5 大多 Agent CLI 引擎协议、管道化长 JSONL 实时流、跨引擎无损交接注入与内置助理默认接线。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import stat
import sys

from src.agents.backends.execution import ExecutionRef, ExecutionState
from src.agents.backends.tool_adapters import (
    STANDARD_ACP_SPECS,
    STANDARD_CLI_SPECS,
    AcpAgentAdapter,
    AcpAgentSpec,
    AdapterRegistry,
    CliAgentAdapter,
    CliAgentSpec,
    CliStreamAccumulator,
    ToolProbeInfo,
    ToolPromptContext,
    ToolTurnOutcome,
    default_tool_registry,
)
from src.workflow.workbench_space import WorkbenchService


def test_all_five_cli_specs_build_accurate_prompt_and_resume_argvs():
    specs = {s.tool_id: s for s in STANDARD_CLI_SPECS}
    acp_specs = {s.tool_id: s for s in STANDARD_ACP_SPECS}
    assert {
        "claude-code",
        "codex",
        "gemini-cli",
        "opencode",
        "qwen-code",
        "cursor-agent",
        "pi",
        "aider",
        "goose",
    } == set(specs.keys())
    assert {"antigravity", "deepseek-harness"} == set(acp_specs.keys())

    # 默认注册表完整覆盖 Orca 原生多平台引擎矩阵（含 Antigravity、Claude、Codex、Gemini、DeepSeek 等）
    reg_ids = default_tool_registry().list_ids()
    for required in (
        "claude-code",
        "codex",
        "gemini-cli",
        "antigravity",
        "opencode",
        "qwen-code",
        "deepseek-harness",
        "cursor-agent",
        "pi",
        "aider",
        "goose",
        "builtin",
        "terminal",
        "browser",
    ):
        assert required in reg_ids

    # 1. Claude Code
    assert specs["claude-code"].prompt_argv_builder("/bin/claude", "fix auth", None) == (
        "/bin/claude", "-p", "fix auth", "--output-format", "stream-json", "--verbose"
    )
    assert specs["claude-code"].prompt_argv_builder("/bin/claude", "continue", "sid-1") == (
        "/bin/claude", "-p", "continue", "--output-format", "stream-json", "--verbose", "--resume", "sid-1"
    )

    # 2. Codex
    assert specs["codex"].prompt_argv_builder("/bin/codex", "fix auth", None) == (
        "/bin/codex", "exec", "--json", "fix auth"
    )
    assert specs["codex"].prompt_argv_builder("/bin/codex", "continue", "th-9") == (
        "/bin/codex", "exec", "resume", "th-9", "continue", "--json"
    )

    # 3. OpenCode
    assert specs["opencode"].prompt_argv_builder("/bin/opencode", "fix auth", None) == (
        "/bin/opencode", "run", "--format", "json", "fix auth"
    )
    assert specs["opencode"].prompt_argv_builder("/bin/opencode", "continue", "oc-2") == (
        "/bin/opencode", "run", "--format", "json", "--session", "oc-2", "continue"
    )

    # 4. Gemini CLI
    assert specs["gemini-cli"].prompt_argv_builder("/bin/gemini", "fix auth", None) == (
        "/bin/gemini", "-p", "fix auth", "--output-format", "stream-json"
    )
    assert specs["gemini-cli"].prompt_argv_builder("/bin/gemini", "continue", "gem-3") == (
        "/bin/gemini", "-p", "continue", "--output-format", "stream-json", "--resume", "gem-3"
    )

    # 5. Qwen Code
    assert specs["qwen-code"].prompt_argv_builder("/bin/qwen", "fix auth", None) == (
        "/bin/qwen", "-p", "fix auth", "--output-format", "stream-json"
    )
    assert specs["qwen-code"].prompt_argv_builder("/bin/qwen", "continue", "qw-4") == (
        "/bin/qwen", "-p", "continue", "--output-format", "stream-json", "--resume", "qw-4"
    )


def test_stream_accumulator_normalizes_claude_codex_opencode_and_gemini_events():
    # Claude Code wire format (with leading ANSI color sequence)
    acc_claude = CliStreamAccumulator()
    e1 = acc_claude.feed_line(
        "\x1b[32m"
        + json.dumps({"type": "system", "subtype": "init", "session_id": "claude-sid-1"})
        + "\x1b[0m"
    )
    assert e1 == []
    e2 = acc_claude.feed_line(
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "thinking", "thinking": "Inspecting auth middleware"},
                        {"type": "tool_use", "id": "tu_1", "name": "Edit", "input": {"file_path": "src/auth.py"}},
                    ]
                },
            }
        )
    )
    assert [ev["event_type"] for ev in e2] == ["thinking", "tool_call"]
    assert e2[1]["payload"]["tool"] == "Edit"
    assert e2[1]["payload"]["summary"] == "src/auth.py"

    e3 = acc_claude.feed_line(
        json.dumps(
            {
                "type": "user",
                "message": {
                    "content": [{"type": "tool_result", "tool_use_id": "tu_1", "content": "Updated 3 lines"}]
                },
            }
        )
    )
    assert len(e3) == 1 and e3[0]["event_type"] == "tool_result"

    acc_claude.feed_line(
        json.dumps(
            {
                "type": "result",
                "result": "Auth middleware fixed.",
                "usage": {"input_tokens": 1200, "output_tokens": 350},
                "total_cost_usd": 0.024,
            }
        )
    )
    text, sid, usage, _, limited = acc_claude.finalize()
    assert text == "Auth middleware fixed."
    assert sid == "claude-sid-1"
    assert usage.input_tokens == 1200 and usage.output_tokens == 350 and usage.cost_usd == 0.024
    assert limited is False

    # Codex wire format (thread.started + reasoning + command_execution + file_change + turn.completed)
    acc_codex = CliStreamAccumulator()
    acc_codex.feed_line(json.dumps({"type": "thread.started", "thread_id": "codex-th-99"}))
    ce_start = acc_codex.feed_line(
        json.dumps(
            {
                "type": "item.started",
                "item": {"id": "c1", "type": "command_execution", "command": "pytest -q"},
            }
        )
    )
    assert ce_start[0]["event_type"] == "tool_call"
    assert ce_start[0]["payload"]["summary"] == "pytest -q"

    ce_done = acc_codex.feed_line(
        json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "id": "c1",
                    "type": "command_execution",
                    "command": "pytest -q",
                    "exit_code": 0,
                    "aggregated_output": "12 passed",
                },
            }
        )
    )
    assert ce_done[0]["event_type"] == "tool_result"
    assert ce_done[0]["payload"]["mutatesFiles"] is True

    fc_ev = acc_codex.feed_line(
        json.dumps(
            {
                "type": "item.completed",
                "item": {"type": "file_change", "changes": [{"path": "src/a.py"}, {"path": "tests/test_a.py"}]},
            }
        )
    )
    assert fc_ev[0]["event_type"] == "tool_result"
    assert "src/a.py" in fc_ev[0]["payload"]["summary"]

    acc_codex.feed_line(
        json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "All tests green."}})
    )
    acc_codex.feed_line(
        json.dumps({"type": "turn.completed", "usage": {"input_tokens": 800, "output_tokens": 200}})
    )
    ctext, csid, cusage, _, _ = acc_codex.finalize()
    assert ctext == "All tests green."
    assert csid == "codex-th-99"
    assert cusage.input_tokens == 800 and cusage.output_tokens == 200

    # Gemini / Qwen + OpenCode wire formats
    acc_gem = CliStreamAccumulator()
    acc_gem.feed_line(json.dumps({"type": "init", "session_id": "gem-7"}))
    gtu = acc_gem.feed_line(
        json.dumps({"type": "tool_use", "tool_name": "read_file", "tool_id": "t1", "parameters": {"path": "README.md"}})
    )
    assert gtu[0]["event_type"] == "tool_call" and gtu[0]["payload"]["tool"] == "read_file"
    acc_gem.feed_line(json.dumps({"type": "message", "role": "assistant", "content": "Analyzed README."}))
    acc_gem.feed_line(json.dumps({"type": "result", "stats": {"input_tokens": 500, "output_tokens": 110}}))
    gtext, gsid, gusage, _, _ = acc_gem.finalize()
    assert gtext == "Analyzed README."
    assert gsid == "gem-7"
    assert gusage.input_tokens == 500 and gusage.output_tokens == 110


def test_piped_structured_cli_streams_long_jsonl_live_to_ws_subscribers(tmp_path: Path, monkeypatch):
    """验证真实管道化子进程执行：超长 3000 字符 JSONL 行不折断、实时推送 tool_call/tool_result/diff.dirty/usage。"""
    monkeypatch.setattr("src.sandbox.policy.shell_enabled", lambda: True)

    fake_cli = tmp_path / "fake_claude.py"
    fake_cli.write_text(
        f"""#!{sys.executable}
import json, sys
long_note = "A" * 3000
print(json.dumps({{"type": "system", "session_id": "live-sid-42"}}), flush=True)
print(json.dumps({{"type": "assistant", "message": {{"content": [
    {{"type": "thinking", "thinking": "Step 1: check config"}},
    {{"type": "tool_use", "id": "tu-1", "name": "Edit", "input": {{"file_path": "app.py", "note": long_note}}}}
]}}}}), flush=True)
print(json.dumps({{"type": "user", "message": {{"content": [
    {{"type": "tool_result", "tool_use_id": "tu-1", "content": "OK " + long_note[:100]}}
]}}}}), flush=True)
print(json.dumps({{"type": "result", "result": "Done cleanly", "usage": {{"input_tokens": 900, "output_tokens": 150}}, "total_cost_usd": 0.015}}), flush=True)
""",
        encoding="utf-8",
    )
    fake_cli.chmod(fake_cli.stat().st_mode | stat.S_IXUSR)

    spec = CliAgentSpec(
        tool_id="claude-code",
        name="Claude Code",
        vendor="Anthropic",
        binary_name=str(fake_cli),
        interactive_args=(),
        prompt_argv_builder=lambda b, p, sid: (b, p),
        capabilities=frozenset({"structured_stream", "resume"}),
        summary_zh="fake",
        summary_en="fake",
        install_url="",
        auth_command="",
    )
    adapter = CliAgentAdapter(spec)
    # _resolve_binary 使用绝对路径直接返回
    monkeypatch.setattr(adapter, "_resolve_binary", lambda: str(fake_cli))

    svc = WorkbenchService(tmp_path, registry=AdapterRegistry({"claude-code": adapter}))

    async def _run():
        try:
            desk = svc.create_desk(
                owner_subject="owner-1",
                title="Streaming Desk",
                kind="general",
                working_dir=str(tmp_path),
            )
            sess = await svc.create_session(
                owner_subject="owner-1",
                desk_id=desk.id,
                tool_id="claude-code",
                create_worktree=False,
            )
            frames: list[dict] = []
            async with svc.subscribe(desk.id) as q:
                accepted = await svc.send_prompt(
                    owner_subject="owner-1",
                    session_id=sess.id,
                    text="run streaming fix",
                    wait=False,
                )
                assert accepted["state"] == "running"
                while True:
                    frame = await asyncio.wait_for(q.get(), timeout=10.0)
                    frames.append(frame)
                    if frame.get("event") == "session.state" and frame.get("state") in (
                        "finished",
                        "failed",
                        "quota_limited",
                    ):
                        break
            # 等后台 done callback 清理 _turn_tasks
            await asyncio.sleep(0.05)
            assert sess.id not in svc._turn_tasks
            return sess.id, frames
        finally:
            await svc.shutdown()

    sid, frames = asyncio.run(_run())
    ev_types = [f["eventType"] for f in frames if f.get("event") == "session.event"]
    assert "user_prompt" in ev_types
    assert "thinking" in ev_types
    assert "tool_call" in ev_types
    assert "tool_result" in ev_types
    assert "assistant_text" in ev_types

    final_state = [f for f in frames if f.get("event") == "session.state"][-1]
    assert final_state["state"] == "finished"
    assert final_state["usage"]["input_tokens"] == 900
    assert final_state["usage"]["cost_usd"] == 0.015

    detail = svc.get_session_detail("owner-1", sid)
    assert detail["session"]["native_session_id"] == "live-sid-42"


def test_cross_engine_handover_injects_context_only_on_first_turn(tmp_path: Path, monkeypatch):
    """验证跨引擎交接后，接手引擎首条 Prompt 自动携带脱敏历史上下文与分支信息，第二条不再重复注入。"""
    monkeypatch.setattr("src.sandbox.policy.shell_enabled", lambda: True)
    received_by_codex: list[str] = []

    class _StubAdapter:
        def __init__(self, tool_id: str, name: str, sink: list[str] | None = None):
            self.tool_id = tool_id
            self.name = name
            self.vendor = "Test"
            self.tool_kind = "agent_cli"
            self.capabilities = frozenset({"structured_stream"})
            self._sink = sink

        def probe(self) -> ToolProbeInfo:
            return ToolProbeInfo(
                tool_id=self.tool_id,
                name=self.name,
                vendor=self.vendor,
                tool_kind="agent_cli",
                status="ready",
                binary_name=self.tool_id,
                binary_path=f"/bin/{self.tool_id}",
                capabilities=("structured_stream",),
                summary_zh="",
                summary_en="",
            )

        async def spawn_interactive_pty(self, **kwargs):
            raise NotImplementedError

        async def run_prompt_turn(self, ctx: ToolPromptContext, *, on_output=None) -> ToolTurnOutcome:
            if self._sink is not None:
                self._sink.append(ctx.prompt)
            return ToolTurnOutcome(
                ref=ExecutionRef(backend_id=self.tool_id, instance_id="i1", run_id="r1", session_id=ctx.session_id),
                state=ExecutionState.FINISHED,
                text=f"{self.tool_id} done (secret sk-1234567890abcdefghijklmnop)",
                exit_code=0,
                native_session_id=f"{self.tool_id}-native-1",
            )

    reg = AdapterRegistry(
        {
            "claude-code": _StubAdapter("claude-code", "Claude Code"),
            "codex": _StubAdapter("codex", "Codex", sink=received_by_codex),
        }
    )
    svc = WorkbenchService(tmp_path, registry=reg)

    async def _run():
        try:
            desk = svc.create_desk(owner_subject="u1", title="Handover Desk", kind="general", working_dir=str(tmp_path))
            s_claude = await svc.create_session(owner_subject="u1", desk_id=desk.id, tool_id="claude-code")
            await svc.send_prompt(owner_subject="u1", session_id=s_claude.id, text="Investigate login timeout", wait=True)

            s_codex = await svc.handover_session(
                owner_subject="u1",
                session_id=s_claude.id,
                target_tool_id="codex",
                note="Claude hit quota; finish tests",
            )
            await svc.send_prompt(owner_subject="u1", session_id=s_codex.id, text="Finish the remaining unit tests", wait=True)
            await svc.send_prompt(owner_subject="u1", session_id=s_codex.id, text="Now summarize changes", wait=True)
            return s_codex.id
        finally:
            await svc.shutdown()

    codex_sid = asyncio.run(_run())
    assert len(received_by_codex) == 2
    # 首条发给 Codex 的 Prompt 自动注入交接上下文且经过 DLP 脱敏
    assert "[Cross-Engine Handover Context]" in received_by_codex[0]
    assert "claude-code" in received_by_codex[0]
    assert "Claude hit quota; finish tests" in received_by_codex[0]
    assert "Investigate login timeout" in received_by_codex[0]
    assert "sk-1234567890abcdefghijklmnop" not in received_by_codex[0]
    assert "[REDACTED_API_KEY]" in received_by_codex[0]
    assert "Finish the remaining unit tests" in received_by_codex[0]
    # 第二条不再重复注入
    assert "[Cross-Engine Handover Context]" not in received_by_codex[1]
    assert received_by_codex[1] == "Now summarize changes"
    # UI 存储的 user_prompt 保持用户原话干净无污染
    detail = svc.get_session_detail("u1", codex_sid)
    user_prompts = [e["payload"]["text"] for e in detail["events"] if e["event_type"] == "user_prompt"]
    assert user_prompts == ["Finish the remaining unit tests", "Now summarize changes"]


def test_builtin_assistant_default_runner_reports_clean_guidance_when_unconfigured(tmp_path: Path, monkeypatch):
    from src.utils.ids import workspace_owner_id

    monkeypatch.setattr("src.llm.providers.default_chat_ready", lambda: False)
    monkeypatch.setattr("src.llm.providers.role_models", lambda: {})
    svc = WorkbenchService(tmp_path)
    owner = workspace_owner_id(tmp_path)

    async def _run():
        try:
            desk = svc.create_desk(
                owner_subject=owner,
                title="Hosted Spec",
                kind="general",
                execution_host="server_hosted",
            )
            sess = await svc.create_session(owner_subject=owner, desk_id=desk.id, tool_id="builtin")
            res = await svc.send_prompt(owner_subject=owner, session_id=sess.id, text="Draft PRD", wait=True)
            return res
        finally:
            await svc.shutdown()

    res = asyncio.run(_run())
    assert res["state"] == "failed"
    assert "对话模型" in res["error"]


def test_acp_agent_adapter_runs_antigravity_style_jsonrpc_with_bridge_mcp_and_custom_registration(
    tmp_path: Path, monkeypatch
):
    """验证原生 ACP 适配器（Antigravity / DeepSeek / 自定义 ACP）完整跑通：
    initialize -> session/new（收到 loopback BridgeMcp mcpServers）-> session/prompt -> 实时输出与结果返回，
    以及动态注册/持久化/移除自定义多平台引擎。
    """
    monkeypatch.setattr("src.sandbox.policy.shell_enabled", lambda: True)

    fake_acp = tmp_path / "fake_agy.py"
    fake_acp.write_text(
        f"""#!{sys.executable}
import json, sys

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    rid = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {{}}
    if method == "initialize":
        print(json.dumps({{
            "jsonrpc": "2.0",
            "id": rid,
            "result": {{
                "protocolVersion": 1,
                "agentCapabilities": {{"mcpCapabilities": {{"http": True}}}},
            }},
        }}), flush=True)
    elif method == "session/new":
        mcps = params.get("mcpServers") or []
        has_bridge = any(m.get("name") == "vortoone-bridge" for m in mcps if isinstance(m, dict))
        print(json.dumps({{
            "jsonrpc": "2.0",
            "id": rid,
            "result": {{"sessionId": "agy-sess-1" if has_bridge else "agy-no-bridge"}},
        }}), flush=True)
    elif method == "session/prompt":
        sid = params.get("sessionId")
        prompt_text = params.get("prompt", [{{}}])[0].get("text", "")
        print(json.dumps({{
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {{
                "sessionId": sid,
                "update": {{
                    "sessionUpdate": "agent_message_chunk",
                    "content": {{"type": "text", "text": f"Antigravity ACP reply [{{sid}}]: {{prompt_text}}"}},
                }},
            }},
        }}), flush=True)
        print(json.dumps({{
            "jsonrpc": "2.0",
            "id": rid,
            "result": {{"stopReason": "end_turn"}},
        }}), flush=True)
        break
""",
        encoding="utf-8",
    )
    fake_acp.chmod(fake_acp.stat().st_mode | stat.S_IXUSR)

    # 1. 测试通过动态自定义引擎注册一个 ACP 引擎，并验证重启持久化 + live 执行收到 BridgeMcp
    svc = WorkbenchService(tmp_path)
    try:
        reg = svc.register_custom_tool(
            owner_subject="owner-1",
            tool_id="my-agy-custom",
            name="My Antigravity ACP",
            vendor="Google DeepMind",
            protocol="acp",
            binary_name=str(fake_acp),
            extra_args=("acp",),
        )
        assert reg["toolId"] == "my-agy-custom"
        tools_map = {t["tool_id"]: t for t in svc.list_tools(execution_host="local_sidecar")}
        assert "antigravity" in tools_map
        assert "deepseek-harness" in tools_map
        assert "cursor-agent" in tools_map
        assert tools_map["my-agy-custom"]["status"] == "ready"
        assert "acp" in tools_map["my-agy-custom"]["capabilities"]

        async def _run_acp():
            desk = svc.create_desk(
                owner_subject="owner-1",
                title="ACP Desk",
                kind="general",
                working_dir=str(tmp_path),
            )
            sess = await svc.create_session(
                owner_subject="owner-1",
                desk_id=desk.id,
                tool_id="my-agy-custom",
                create_worktree=False,
            )
            return await svc.send_prompt(
                owner_subject="owner-1",
                session_id=sess.id,
                text="inspect auth flow",
                wait=True,
            )

        out = asyncio.run(_run_acp())
        assert out["state"] == "finished"
        assert "Antigravity ACP reply [agy-sess-1]: inspect auth flow" in out["text"]
    finally:
        asyncio.run(svc.shutdown())

    # 2. 新实例启动时自动从 SQLite 恢复已注册自定义引擎；删除后从目录消失
    svc2 = WorkbenchService(tmp_path)
    try:
        assert svc2.registry.get("my-agy-custom") is not None
        svc2.delete_custom_tool(owner_subject="owner-1", tool_id="my-agy-custom")
        assert svc2.registry.get("my-agy-custom") is None
    finally:
        asyncio.run(svc2.shutdown())

    # 3. 直接测试 AcpAgentAdapter probe 拒绝不存在二进制
    missing = AcpAgentAdapter(
        AcpAgentSpec(
            tool_id="missing-acp",
            name="Missing",
            vendor="Test",
            binary_name="definitely-nonexistent-acp-bin-xyz",
            acp_args=("acp",),
            interactive_args=(),
            capabilities=frozenset({"acp"}),
            summary_zh="",
            summary_en="",
            install_url="",
            auth_command="",
        )
    )
    assert missing.probe().status == "cli_missing"
