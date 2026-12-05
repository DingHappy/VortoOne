"""Checkpoint failures stop actions before they can outlive a recoverable turn."""

import pytest

from src.agents.main_agent import MainAgent
from src.agents.tool import PreparedToolCall, Tool
from src.agents.tool_runtime import ToolExecutionContext, ToolRuntime
from src.agents.tools.memory import build_memory_tools
from src.agents.turn_effects import TurnEffectFenceError, fence_turn_effect, guard_turn_effects
from src.hooks import Hook, HookEventType, HookResult, HookSystem


def test_guard_is_scoped_and_a_failure_is_latched():
    events = []

    def broken_checkpoint():
        events.append("fence")
        raise OSError("disk error")

    fence_turn_effect()
    with guard_turn_effects(lambda: events.append("outer")):
        fence_turn_effect()
        with guard_turn_effects(broken_checkpoint):
            with pytest.raises(TurnEffectFenceError) as error:
                fence_turn_effect()
            assert isinstance(error.value.__cause__, OSError)
            with pytest.raises(TurnEffectFenceError):
                fence_turn_effect()
        fence_turn_effect()
    fence_turn_effect()
    assert events == ["outer", "fence", "outer"]


async def test_parallel_read_tool_batch_aborts_without_starting_any_handler():
    events = []

    async def inspect(args):
        events.append(args["item"])
        return "ok"

    tool = Tool("inspect", "Inspect", {"item": "Item"}, inspect, operation_kind="read")
    runtime = ToolRuntime(lambda: {"inspect": tool}, ToolExecutionContext())

    def fail_first():
        events.append("fence")
        if events == ["fence"]:
            raise OSError("transient write error")

    with guard_turn_effects(fail_first), pytest.raises(TurnEffectFenceError):
        await runtime.execute_batch([("inspect", {"item": "A"}), ("inspect", {"item": "B"})], "plan")
    assert events == ["fence"]


@pytest.mark.parametrize("fail_at", [1, 2])
async def test_prepared_call_is_fenced_before_preparation_and_execution(fail_at):
    events = []

    async def invoke():
        events.append("invoke")
        return "ok"

    async def prepare(_args):
        events.append("prepare")
        return PreparedToolCall(invoke, "Inspect?")

    def checkpoint():
        events.append("fence")
        if events.count("fence") == fail_at:
            raise OSError("disk error")

    tool = Tool.prepared("inspect", "Inspect", {}, prepare, operation_kind="read")
    with guard_turn_effects(checkpoint), pytest.raises(TurnEffectFenceError):
        await tool.handler({})
    assert events == (["fence"] if fail_at == 1 else ["fence", "prepare", "fence"])


class _Reply:
    def __init__(self, events):
        self.events = events

    async def chat(self, messages, **kwargs):
        self.events.append("model")
        return {"content": "reply"}


class _RecordingHook(Hook):
    def __init__(self, events, event_type, *, matcher=None):
        super().__init__("test-hook", [event_type], matcher=matcher)
        self.events = events

    async def execute(self, event):
        self.events.append(event.event_type.value)
        return HookResult(success=True)


def _hooks(tmp_path, monkeypatch, hook):
    monkeypatch.chdir(tmp_path)
    hooks = HookSystem()
    for builtin in hooks.list_hooks():
        hooks.unregister_hook(builtin.name)
    hooks.register_hook(hook)
    return hooks


async def test_only_host_preflight_can_skip_fencing_builtin_recall(tmp_path):
    events = []
    agent = MainAgent(build_memory_tools(str(tmp_path)), llm=_Reply(events), auto_recall=True)
    with guard_turn_effects(lambda: events.append("fence")):
        assert await agent.run_turn("ordinary question", mode="plan") == "reply"
        assert events == ["model"]
        await agent._run_tool("recall_memory", {"query": "ordinary question", "_automatic": True},
                              "plan", lambda _message: None)
    assert events == ["model", "fence"]


@pytest.mark.parametrize("event_type", [
    HookEventType.AGENT_START, HookEventType.PRE_TOOL_USE, HookEventType.POST_TOOL_USE,
])
async def test_configured_hooks_are_fenced_even_during_automatic_recall(tmp_path, monkeypatch, event_type):
    events = []
    tool_events = []
    matcher = None if event_type is HookEventType.AGENT_START else "^recall_memory$"
    hooks = _hooks(tmp_path, monkeypatch, _RecordingHook(events, event_type, matcher=matcher))
    agent = MainAgent(
        build_memory_tools(str(tmp_path)), llm=_Reply(events), auto_recall=True, hook_system=hooks,
        on_tool_event=lambda stage, payload: tool_events.append((stage, payload)),
    )

    def checkpoint():
        events.append("fence")
        raise OSError("disk error")

    with guard_turn_effects(checkpoint), pytest.raises(TurnEffectFenceError):
        await agent.run_turn("ordinary question", mode="plan")
    assert events == ["fence"]
    recall_events = [(stage, payload.get("status")) for stage, payload in tool_events
                     if payload.get("name") == "recall_memory"]
    expected = [] if event_type is HookEventType.AGENT_START else [("start", None), ("finish", "failed")]
    assert recall_events == expected


async def test_unmatched_hook_does_not_fence_read_only_preflight(tmp_path, monkeypatch):
    events = []
    hook = _RecordingHook(events, HookEventType.PRE_TOOL_USE, matcher="^some_other_tool$")
    hooks = _hooks(tmp_path, monkeypatch, hook)
    agent = MainAgent(build_memory_tools(str(tmp_path)), llm=_Reply(events), auto_recall=True, hook_system=hooks)
    with guard_turn_effects(lambda: events.append("fence")):
        assert await agent.run_turn("ordinary question", mode="plan") == "reply"
    assert events == ["model"]
