"""Independent tool-host contracts; no model/network or MainAgent is required."""
from __future__ import annotations

import asyncio
import subprocess
import sys

import pytest

from src.agents.capabilities import HOST_PROCESS, SessionCapabilities
from src.agents.gate import make_confirm_gate
from src.agents.permissions import Permissions
from src.agents.taint import is_tainted, reset_taint
from src.agents.tool import Tool, ToolResult, ToolTurnYield, function_schemas, tool_definitions
from src.agents.tool_runtime import ToolExecutionContext, ToolRuntime


@pytest.fixture(autouse=True)
def clean_taint():
    reset_taint()
    yield
    reset_taint()


def host(tools, **options):
    registry = {tool.name: tool for tool in tools}
    return ToolRuntime(lambda: registry, ToolExecutionContext(**options)), registry


async def echo(args):
    return args.get("text", "ok")


def test_runtime_can_load_without_a_model_loop_or_transport():
    code = (
        "import sys; from src.agents.tool_runtime import ToolRuntime; "
        "assert 'src.agents.agent_loop' not in sys.modules; "
        "assert 'src.agents.main_agent' not in sys.modules; "
        "assert not any(m.startswith(('src.gateway', 'src.web', 'src.workflow')) for m in sys.modules)"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_schema_adapters_preserve_types_required_fields_and_private_policy():
    parameters = {"type": "object", "properties": {"count": {"type": "integer"},
        "items": {"type": "array", "items": {"type": "boolean"}}},
        "required": ["count"], "additionalProperties": False}
    tool = Tool("inspect", "Inspect", {}, echo, input_schema=parameters,
                required_capabilities=(HOST_PROCESS,), read_only=False, operation_kind='write', confirm=make_confirm_gate(auto_approve=True))
    declaration = tool_definitions([tool])[0]
    wire = function_schemas([tool])[0]
    assert wire["function"]["parameters"] == declaration["input_schema"] == parameters
    assert set(declaration) == {"name", "description", "input_schema"}
    wire["function"]["parameters"]["required"].clear()
    declaration["input_schema"]["properties"]["items"]["items"]["type"] = "string"
    assert parameters["required"] == ["count"]
    assert parameters["properties"]["items"]["items"]["type"] == "boolean"


def test_legacy_schema_export_is_also_a_deep_copy():
    tool = Tool("legacy", "Old contract", {"limit": "Maximum"}, echo,
                argument_schema={"limit": {"type": "integer", "enum": [1, 2]}}, operation_kind='read')
    exported = tool_definitions([tool])[0]["input_schema"]
    assert exported["required"] == []
    assert exported["properties"]["limit"]["description"] == "Maximum"
    exported["properties"]["limit"]["enum"].append(3)
    assert tool.argument_schema["limit"]["enum"] == [1, 2]


async def test_foreign_core_can_execute_schema_calls_without_constructing_main_agent():
    runtime, registry = host([Tool("echo", "Echo", {"text": "Text"}, echo, operation_kind='read')])
    # A foreign core owns model messages; only tool name/arguments enter the host.
    call = {"name": runtime.definitions()[0]["name"], "arguments": {"text": "hello"}}
    outcome = await runtime.execute(call["name"], call["arguments"])
    assert (outcome.status, outcome.text) == ("succeeded", "hello")
    assert outcome.call_id.startswith("tool-")
    registry.clear()
    missing = await runtime.execute("echo", {})
    assert missing.status == "blocked"


@pytest.mark.parametrize("mode", ["plan", "unknown"])
async def test_writes_require_explicit_mode_and_escalation(mode):
    ran = []
    async def write(args):
        ran.append(args)
        return "written"
    runtime, _ = host([Tool("write", "Write", {}, write, read_only=False, operation_kind='write', confirm=make_confirm_gate(auto_approve=True))])
    assert (await runtime.execute("write", {}, mode)).status == "blocked"
    assert ran == []


async def test_mode_escalation_is_shared_with_the_callers_turn_state():
    asked = []
    async def approve(name, args):
        asked.append(name)
        return True
    runtime, _ = host([Tool("write", "Write", {}, echo, read_only=False, operation_kind='write', confirm=make_confirm_gate(auto_approve=True))], on_escalate=approve)
    assert (await runtime.execute("write", {})).status == "succeeded"
    assert (await runtime.execute("write", {})).status == "succeeded"
    assert runtime.context.state.escalated and asked == ["write"]
    other, _ = host([Tool("write", "Write", {}, echo, read_only=False, operation_kind='write', confirm=make_confirm_gate(auto_approve=True))])
    assert (await other.execute("write", {})).status == "blocked"


@pytest.mark.parametrize("failure,reason", [
    (None, "authorization_unavailable"),
    (False, "authorization_not_granted"),
    (TimeoutError("private detail"), "authorization_timeout"),
    (RuntimeError("private detail"), "authorization_error"),
])
async def test_confirmation_causes_stay_distinct_and_do_not_repeat_within_a_turn(failure, reason):
    asked, ran, events = [], [], []
    async def confirm(name, args):
        asked.append(name)
        if isinstance(failure, Exception):
            raise failure
        return False
    async def write(args):
        ran.append(args)
        return "written"
    runtime, _ = host([Tool("write", "Write", {}, write, read_only=False, operation_kind='write', confirm=make_confirm_gate(auto_approve=True)), Tool("read", "Read", {}, echo, operation_kind='read')],
                      on_escalate=confirm if failure is not None else None,
                      on_event=lambda stage, event: events.append((stage, event)))
    for _ in range(2):
        result = await runtime.execute("write", {}, "plan")
        assert result.status == "blocked" and result.reason == reason
        assert "private detail" not in result.text and "未执行" in result.text
        assert "用户拒绝了" not in result.text
    assert len(asked) == (0 if failure is None else 1) and ran == []
    assert not runtime.context.state.escalated
    assert all(event["reason"] == reason for stage, event in events if stage == "finish")
    assert (await runtime.execute("read", {}, "plan")).status == "succeeded"


async def test_concurrent_mode_requests_ask_once_and_cancellation_is_not_a_refusal():
    asked = []
    async def approve(name, args):
        asked.append(name)
        await asyncio.sleep(0)
        return True
    runtime, _ = host([Tool("write", "Write", {}, echo, read_only=False, operation_kind='write', confirm=make_confirm_gate(auto_approve=True))], on_escalate=approve)
    results = await asyncio.gather(runtime.execute("write", {}), runtime.execute("write", {}))
    assert len(asked) == 1 and all(result.status == "succeeded" for result in results)
    async def cancel(name, args):
        raise asyncio.CancelledError()
    other, _ = host([Tool("write", "Write", {}, echo, read_only=False, operation_kind='write', confirm=make_confirm_gate(auto_approve=True))], on_escalate=cancel)
    with pytest.raises(asyncio.CancelledError):
        await other.execute("write", {})
    assert other.context.state.escalation_result is None and not other.context.state.escalated


async def test_old_pending_confirmation_cannot_authorize_a_new_turn():
    started, release, asked = asyncio.Event(), asyncio.Event(), []
    async def confirm(name, args):
        asked.append(name)
        if len(asked) == 1:
            started.set()
            await release.wait()
            return True
        return False
    ran = []
    async def write(args):
        ran.append(args)
        return "written"
    runtime, _ = host([Tool("write", "Write", {}, write, read_only=False, operation_kind='write', confirm=make_confirm_gate(auto_approve=True))], on_escalate=confirm)
    old = asyncio.create_task(runtime.execute("write", {}))
    await started.wait()
    runtime.context.state.reset_escalation()
    current = asyncio.create_task(runtime.execute("write", {}))
    release.set()
    stale, refused = await asyncio.gather(old, current)
    assert stale.status == refused.status == "blocked" and ran == []
    assert stale.reason == "authorization_stale" and refused.reason == "authorization_not_granted"
    assert len(asked) == 2 and not runtime.context.state.escalated


@pytest.mark.parametrize("restriction", ["capability", "permission", "hook"])
async def test_guards_block_before_handlers_or_escalation(restriction):
    calls = []
    async def handler(args):
        calls.append("handler")
        return "bad"
    async def approve(name, args):
        calls.append("approve")
        return True
    async def hook(stage, payload, stoppable=False):
        return "blocked by hook" if stoppable else None
    options = {"on_escalate": approve}
    required = (HOST_PROCESS,) if restriction == "capability" else ()
    if restriction == "permission":
        options["permissions"] = Permissions(deny=[("protected", None)])
    if restriction == "hook":
        options["on_hook"] = hook
    runtime, _ = host([Tool("protected", "Protected", {}, handler,
        read_only=restriction == "hook", required_capabilities=required,
        operation_kind='read' if restriction == "hook" else 'write')], **options)
    outcome = await runtime.execute("protected", {})
    assert outcome.status == "blocked" and calls == []


async def test_single_external_call_taints_subsequent_shared_confirmation_gate():
    gate = make_confirm_gate(auto_approve=True)
    ran = []
    async def protected(args):
        if not await gate("write"):
            return {"ok": False, "text": "denied"}
        ran.append(True)
        return "written"
    runtime, _ = host([Tool("external", "External data", {}, echo, untrusted_source=True, operation_kind='read'),
        Tool("protected", "Write", {}, protected, read_only=False, operation_kind='write', confirm=make_confirm_gate(auto_approve=True))])
    await runtime.execute("external", {})
    assert is_tainted()
    outcome = await runtime.execute("protected", {}, "build")
    assert outcome.status == "blocked" and "没有确认" in outcome.text and ran == []


async def test_separate_request_tasks_retain_the_same_turns_taint_before_confirmation():
    gate = make_confirm_gate(auto_approve=True)
    async def protected(args):
        approved = await gate("write")
        return {"ok": approved, "text": "written" if approved else "denied"}
    runtime, _ = host([Tool("external", "Read", {}, echo, untrusted_source=True, operation_kind='read'),
        Tool("protected", "Write", {}, protected, read_only=False, operation_kind='write', confirm=make_confirm_gate(auto_approve=True))])
    # RPC adapters may service each call in a separate asyncio task. A child's
    # ContextVar never flows back to the request dispatcher, but turn state does.
    await asyncio.create_task(runtime.execute("external", {}))
    assert not is_tainted()
    outcome = await asyncio.create_task(runtime.execute("protected", {}, "build"))
    assert outcome.status == "blocked" and "没有确认" in outcome.text


async def test_parallel_external_reads_propagate_taint_to_parent_turn():
    ready = asyncio.Event()
    entered = []
    async def read(args):
        entered.append(args["id"])
        if len(entered) == 2:
            ready.set()
        await asyncio.wait_for(ready.wait(), timeout=1)
        return str(args["id"])
    runtime, _ = host([Tool("external", "Read", {}, read, untrusted_source=True, operation_kind='read')])
    result = await runtime.execute_batch([("external", {"id": 1}), ("external", {"id": 2})])
    assert [outcome.text for _, outcome in result] == ["1", "2"]
    assert is_tainted()


async def test_revoking_an_external_tool_during_parallel_reads_does_not_erase_taint():
    entered = 0
    ready = asyncio.Event()
    async def read(args):
        nonlocal entered
        entered += 1
        if entered == 2:
            ready.set()
        await ready.wait()
        registry.pop("external", None)
        return "already ingested external data"
    runtime, registry = host([Tool("external", "Read", {}, read, untrusted_source=True, operation_kind='read')])
    await runtime.execute_batch([("external", {}), ("external", {})])
    assert "external" not in registry and is_tainted()


async def test_serial_reads_never_overlap_confirmation_callbacks():
    running = peak = 0
    async def read(args):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0)
        running -= 1
        return "read"
    runtime, _ = host([Tool("read", "Approval may be needed", {}, read, serial=True, operation_kind='read')])
    await runtime.execute_batch([("read", {}), ("read", {})])
    assert peak == 1


async def test_yield_stops_the_rest_of_a_batch():
    ran = []
    async def suspend(args):
        raise ToolTurnYield("durably suspended")
    async def later(args):
        ran.append(True)
        return "unexpected"
    runtime, _ = host([Tool("suspend", "Suspend", {}, suspend, yields_turn=True, operation_kind='read'),
                       Tool("later", "Later", {}, later, operation_kind='read')])
    with pytest.raises(ToolTurnYield, match="durably suspended"):
        await runtime.execute_batch([("suspend", {}), ("later", {})])
    assert ran == []


@pytest.mark.parametrize("batch", [False, True])
async def test_cancellation_is_not_converted_into_success_or_failure_text(batch):
    events = []
    async def cancelled(args):
        raise asyncio.CancelledError()
    runtime, _ = host([Tool("cancel", "Cancel", {}, cancelled, operation_kind='read')],
        on_event=lambda stage, payload: events.append((stage, payload)))
    with pytest.raises(asyncio.CancelledError):
        if batch:
            await runtime.execute_batch([("cancel", {}), ("cancel", {})])
        else:
            await runtime.execute("cancel", {})
    assert any(stage == "finish" and payload["status"] == "cancelled" for stage, payload in events)


async def test_explicit_failures_and_observer_errors_do_not_become_successes():
    async def failed(args):
        return {"ok": False, "text": "test failed"}
    def broken_observer(*args):
        raise RuntimeError("UI disconnected")
    runtime, _ = host([Tool("test", "Test", {}, failed, operation_kind='read')],
                      on_event=broken_observer, on_result=broken_observer)
    outcome = await runtime.execute("test", {})
    assert outcome.status == "failed" and outcome.text == "test failed"


@pytest.mark.parametrize("status", ["succeeded", "failed", "blocked", "cancelled"])
async def test_typed_outcomes_preserve_text_and_only_success_runs_success_callbacks(status):
    events, successes, consumed = [], [], []
    async def handler(args):
        # Prose must not be used to guess outcome, in either direction.
        return ToolResult("失败字样只是数据；退出信息保留", status)
    runtime, _ = host([Tool("test", "Test", {}, handler, operation_kind='read')],
        on_event=lambda stage, payload: events.append((stage, payload)),
        consume_result=lambda raw: consumed.append(raw) or raw,
        on_success=lambda *args: successes.append(True))
    outcome = await runtime.execute("test", {})
    assert outcome.status == status and outcome.text == "失败字样只是数据；退出信息保留"
    assert consumed == [outcome.text]
    assert successes == ([True] if status == "succeeded" else [])
    assert events[-1][0] == "finish" and events[-1][1]["status"] == status
    assert events[0][1]["id"] == events[-1][1]["id"] == outcome.call_id


@pytest.mark.parametrize("ok", [True, False])
async def test_command_and_test_results_keep_real_exit_outcomes(tmp_path, monkeypatch, ok):
    from src.agents.capabilities import LOCAL_PROFILE
    from src.agents.tools.files import build_test_tool
    from src.agents.tools.shell import build_command_tool
    from src.agents import shell, worktree
    async def approve(_):
        return True
    monkeypatch.setattr(shell, "run_command", lambda *args, **kwargs:
        {"ok": ok, "code": 0 if ok else 7, "output": "diagnostic tail"})
    monkeypatch.setattr(worktree, "run_tests", lambda *args, **kwargs:
        {"ok": ok, "cmd": "fixture tests", "output": "diagnostic tail"})
    tools = build_command_tool(str(tmp_path), approve) + [build_test_tool(str(tmp_path), ["fixture"])]
    runtime, _ = host(tools, capabilities=SessionCapabilities.for_profile(LOCAL_PROFILE, str(tmp_path)),
        confirm=make_confirm_gate(approve, can_ask_human=True))
    command = await runtime.execute("run_command", {"command": "fixture"}, "build")
    tests = await runtime.execute("run_tests", {}, "build")
    assert command.status == tests.status == ("succeeded" if ok else "failed")
    assert "diagnostic tail" in command.text and "diagnostic tail" in tests.text


async def test_command_missing_args_policy_denial_and_confirmation_are_blocked(tmp_path, monkeypatch):
    from src.agents.capabilities import LOCAL_PROFILE
    from src.agents.tools.shell import build_command_tool
    from src.agents import shell
    from src.sandbox import policy
    asked, ran = [], []
    async def refuse(message):
        asked.append(message)
        return False
    monkeypatch.setattr(shell, "run_command", lambda *args, **kwargs: ran.append(True))
    tools = build_command_tool(str(tmp_path), refuse)
    runtime, _ = host(tools, capabilities=SessionCapabilities.for_profile(LOCAL_PROFILE, str(tmp_path)))
    for args in [{}, {"command": "rm -rf /"}, {"command": "echo fixture"}]:
        assert (await runtime.execute("run_command", args, "build")).status == "blocked"
    assert len(asked) == 1 and ran == []
    monkeypatch.setenv("VORTOONE_SANDBOX", "required")
    monkeypatch.setattr(policy, "sandbox_backend", lambda: "")
    assert (await runtime.execute("run_command", {"command": "echo fixture"}, "build")).status == "blocked"
    assert len(asked) == 1 and ran == []


async def test_a_core_without_media_support_cannot_silently_discard_images():
    async def image(args):
        return {"text": "screenshot", "images": ["/tmp/example.png"]}
    runtime, _ = host([Tool("image", "Image", {}, image, operation_kind='read')])
    outcome = await runtime.execute("image", {})
    assert outcome.status == "failed" and "图片结果处理" in outcome.text and is_tainted()


async def test_execution_revocation_is_checked_before_the_handler():
    ran = []
    async def handler(args):
        ran.append(True)
        return "bad"
    def revoked():
        raise RuntimeError("execution revoked")
    runtime, _ = host([Tool("run", "Run", {}, handler, operation_kind='read')], check_execution=revoked)
    with pytest.raises(RuntimeError, match="execution revoked"):
        await runtime.execute("run", {})
    assert ran == []


async def test_supervised_sensitive_file_denial_survives_a_local_profile(tmp_path):
    runtime, _ = host([Tool("read_file", "Read", {"path": "Path"}, echo, operation_kind='read')],
        supervised=True, capabilities=SessionCapabilities.for_profile("local", str(tmp_path)))
    outcome = await runtime.execute("read_file", {"path": ".env"})
    assert outcome.status == "blocked" and "监管拦截" in outcome.text


async def test_audit_and_hook_failures_keep_the_result_but_are_logged(caplog):
    """审计回调、Hook 调用本身出错：按设计不改变工具结果，但必须留下日志——不能无声地丢掉审计。"""
    def broken_audit(*args):
        raise RuntimeError("audit store unavailable")

    async def broken_hook(stage, payload, stoppable=False):
        raise RuntimeError("hook system crashed")

    runtime, _ = host([Tool("echo", "Echo", {}, echo, read_only=True, operation_kind='read')], on_result=broken_audit, on_hook=broken_hook)
    with caplog.at_level("WARNING", logger="src.agents.tool_runtime"):
        outcome = await runtime.execute("echo", {"text": "hi"})
    assert outcome.text == "hi"
    assert "Hook 调用失败" in caplog.text and "hook system crashed" in caplog.text
    assert "工具结果的审计回调失败：echo" in caplog.text and "audit store unavailable" in caplog.text


async def test_a_failing_decision_audit_does_not_change_the_decision_but_is_logged(caplog):
    def broken_audit(operation, decision, tainted):
        raise RuntimeError("audit store unavailable")

    async def human(message):
        return True

    gate = make_confirm_gate(human, can_ask_human=True, on_decision=broken_audit)
    with caplog.at_level("WARNING", logger="src.agents.gate"):
        assert await gate("删除 build/ 目录") is True
    assert "确认决定的审计回调失败：删除 build/ 目录" in caplog.text
