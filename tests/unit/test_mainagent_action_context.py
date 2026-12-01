"""Actual model request and execution wiring, with offline scripted responses."""

from src.agents.gate import make_confirm_gate
import json

import pytest

from src.agents.main_agent import MainAgent, Tool


class Model:
    def __init__(self, actions):
        self.actions = iter(actions)
        self.requests = []

    def response(self, messages, native):
        self.requests.append(messages)
        action = next(self.actions)
        if isinstance(action, str):
            return {"content": action}
        name, args = action
        if native:
            return {"content": "", "tool_calls": [{"id": f"c{len(self.requests)}", "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)}}]}
        return {"content": json.dumps({"tool": name, "args": args})}

    async def chat(self, messages, **kwargs):
        return self.response(messages, False)

    async def chat_with_tools(self, messages, tools, **kwargs):
        return self.response(messages, True)


async def test_request_build_is_retired_from_agent_runtime():
    agent = MainAgent([], plan_tool=True)
    runtime = agent._tool_runtime(lambda _: None)
    assert "request_build" not in agent.tools
    assert (await runtime.execute("request_build", {}, "plan")).status == "blocked"
    assert (await runtime.execute("request_build", {}, "build")).status == "blocked"


@pytest.mark.parametrize("native", [True, False])
async def test_confirm_timeout_blocks_writes_and_new_human_turn_can_retry(native):
    asked, written, events = [], [], []
    async def human(message, kind=None):
        asked.append(kind)
        if len(asked) == 1:
            raise TimeoutError("private transport detail")
        return True
    async def write(args):
        written.append(args)
        return "written"
    llm = Model([("write", {}), "尚未执行。", ("write", {}), "已经执行。"])
    gate = make_confirm_gate(human, can_ask_human=True)
    agent = MainAgent(
        [Tool("write", "Write", {}, write, read_only=False, operation_kind='write', confirm=gate)],
        llm=llm,
        native=native,
        plan_tool=True,
        confirm_gate=gate,
        on_tool_event=lambda stage, event: events.append((stage, event)),
    )
    await agent.run_turn("请处理这件事")
    assert asked == ["write"] and written == []
    tool_feedback = str(llm.requests[1])
    assert "private transport detail" not in tool_feedback
    finishes = [event for stage, event in events if stage == "finish"]
    assert len(finishes) == 1 and finishes[0]["status"] == "blocked"
    await agent.run_turn("现在重新请求授权后处理")
    assert asked == ["write", "write"] and len(written) == 1


@pytest.mark.parametrize("native", [True, False])
async def test_new_request_remains_explicit_when_old_goal_and_plan_are_reintroduced(native):
    llm = Model(["按本次要求处理。"])
    agent = MainAgent([], llm=llm, native=native, max_history=4, compact=False)
    agent.history = [{"role": "user", "content": "发一份日报；以前批准过。"}]
    for i in range(10):
        agent.history.append({"role": "assistant", "content": f"历史讨论 {i}"})
    agent.plan = [{"step": "继续发日报", "status": "pending"}]
    original_system = agent._system("plan")
    await agent.run_turn("取消日报，这次只查天气，不发送。", mode="plan")
    messages = llm.requests[0]
    assert messages[0]["content"] == original_system
    assert "仅历史背景" in messages[1]["content"] and messages[1]["content"].endswith("发一份日报；以前批准过。")
    latest = messages[-1]["content"]
    assert "取消日报，这次只查天气，不发送。" in latest
    assert "既有工作草稿" in latest and "先核对是否符合本次请求" in latest
    assert agent._task_anchor == "发一份日报；以前批准过。"
