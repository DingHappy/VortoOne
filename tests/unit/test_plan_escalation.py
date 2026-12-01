"""§5.3 第 4–6 步契约：plan / build 模式已退役，统一由内核安全监管与确认门判定。

验证要点：
1. 三端（IM / Web / CLI）不再装配 `request_build` 工具，也不再挂载 `on_escalate` / `mode_switch_hint`；
2. 系统提示与 `mode` 无关（`_system("plan") == _system("build")`），永不出现 "Tab" 或 "/mode build" 切换指导，前缀缓存稳定；
3. 直接调用写工具（如 `write_file`）不再被 `plan` 模式拦一次再问一次，而是直接走内核 `gated_confirm`（只问一次，拒绝零落盘）；
4. 无人值守（`can_ask_human=False`）与污点回合仍严格 fail-closed / 问真人，不因拆除模式而放宽。
"""
from __future__ import annotations

import pytest

from src.agents import taint
from src.gateway.agent_session import build_session

KINDS = ("im", "web", "cli")


@pytest.fixture(autouse=True)
def _clean_taint():
    taint.reset_taint()
    yield
    taint.reset_taint()


def _agent(tmp_path, kind="im", confirm=None, **kw):
    return build_session(
        str(tmp_path),
        kind=kind,
        confirm=confirm,
        can_ask_human=confirm is not None,
        **kw,
    )


class _Asked(list):
    """记录被问到的确认文案与操作类别；回一个固定答复。"""

    def __init__(self, answer=True):
        super().__init__()
        self.answer = answer

    async def __call__(self, message, kind=None):
        self.append((str(kind), str(message)))
        return self.answer


@pytest.mark.parametrize("kind", KINDS)
def test_request_build_and_mode_switch_hints_are_retired_across_all_ends(tmp_path, kind):
    """三端均不再暴露 request_build 工具或按模式分支的系统提示。"""
    agent = _agent(tmp_path, kind, _Asked())
    assert "request_build" not in agent.tools
    assert "update_plan" in agent.tools
    assert agent._on_escalate is None
    assert agent._mode_switch_hint == ""

    p_plan = agent._system("plan")
    p_build = agent._system("build")
    assert p_plan == p_build, "系统提示不得随 mode 变化（保护上游前缀缓存）"
    assert "Tab" not in p_build
    assert "/mode build" not in p_build
    assert "request_build" not in p_build


@pytest.mark.parametrize("kind", KINDS)
async def test_write_tool_goes_directly_to_single_kernel_confirmation_gate(tmp_path, kind):
    """写工具不再经历「先问切 build、再问确认写」两次打断，而是直接走统一内核确认门（仅问一次）。"""
    asked = _Asked(True)
    agent = _agent(tmp_path, kind, asked, workspace_scope="project")
    await agent._run_tool(
        "write_file",
        {"path": "notes.txt", "content": "hello"},
        "plan",  # 即使旧客户端仍传 mode="plan"，也统一按安全监管判定
        lambda *_a: None,
    )
    assert len(asked) == 1
    assert asked[0][0] == "write"
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "hello"


@pytest.mark.parametrize("kind", KINDS)
async def test_declined_write_tool_blocks_cleanly_without_mode_lecture(tmp_path, kind):
    """用户拒绝确认时零落盘，且文案不引导用户去切模式或按键。"""
    asked = _Asked(False)
    agent = _agent(tmp_path, kind, asked, workspace_scope="project")
    out = str(
        await agent._run_tool(
            "write_file",
            {"path": "notes.txt", "content": "nope"},
            "build",
            lambda *_a: None,
        )
    )
    assert len(asked) == 1
    assert "Tab" not in out and "/mode build" not in out
    assert not (tmp_path / "notes.txt").exists()


async def test_unattended_remains_fail_closed_without_plan_mode(tmp_path):
    """无人值守（can_ask_human=False）不因去掉 plan 模式而放宽，写文件依然零落盘。"""
    agent = build_session(
        str(tmp_path),
        kind="web",
        workspace_scope="project",
        confirm=None,
        can_ask_human=False,
        capability_profile="unattended",
    )
    await agent._run_tool(
        "write_file",
        {"path": "blocked.txt", "content": "nope"},
        "build",
        lambda *_a: None,
    )
    assert not (tmp_path / "blocked.txt").exists()
