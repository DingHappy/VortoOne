"""§5.3 第 1 步契约测试：拆除 plan / build 模式前的全量工具安全审计与运行期防线。

本测试全部基于真实装配与真实运行调用，不靠源码 grep：
1. 构造期不变量：``read_only=False`` 的工具不能只申报 ``read``，否则去掉 plan 模式后会绕过统一确认门。
2. 全档案工具清单审计：覆盖全部 ``build_session`` 会话档案与可选工具工厂，校验每个工具都有合法的
   ``operation_kind`` / ``possible_operations``、统一走 ``invoke_tool_handler`` 包装、交互式会话下非只读非内部工具
   均绑定确认门。
3. ``mode="build"``（无 plan 兜底）行为阻断：拒绝确认或无人值守时，代表性写/执行/外发/不可逆工具不落地副作用；
   混合读写工具（``codex_supervision``、``dispatch_answer_memory``）读路径不误弹确认，写路径必过确认门。
4. 批量执行串行化：带非 ``read`` 操作类别或确认标记的工具即使未显式写 ``serial=True``，也不会在 ``run_tool_batch``
   中并发竞态确认卡。
5. 手机 ``owner_device`` 能力档案补齐：新加的任务协作状态变更工具（``task_answer`` / ``task_release`` /
   ``task_reconcile``）与其它派活写工具一致被拒绝。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.agents import taint, trust
from src.agents.capabilities import OWNER_DEVICE_PROFILE, SessionCapabilities
from src.agents.gate import make_confirm_gate
from src.agents.tool import Tool
from src.agents.tool_runtime import ToolExecutionContext, ToolRuntime
from src.gateway.agent_session import MemberSpace, build_session


@pytest.fixture(autouse=True)
def _clean_taint():
    taint.reset_taint()
    yield
    taint.reset_taint()


async def _noop(_args: dict) -> str:
    return "ok"


async def _deny(*_args, **_kwargs) -> bool:
    return False


def _register_resident_project(tmp_path: Path, monkeypatch) -> Path:
    """在工作区之外的隔离 HOME 下登记一个常驻项目，确保 build_dispatch_tools 与 BrowserConnections 正常挂载。"""
    home = tmp_path / "fake_home"
    home.mkdir(parents=True, exist_ok=True)
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir(exist_ok=True)
    registry = home / "resident_projects.json"
    registry.write_text(
        json.dumps({"projects": [{"name": "DemoRepo", "repo_root": str(proj_dir), "port": 8082}]}),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("VORTOONE_RESIDENT_PROJECTS", str(registry))
    return workspace


def test_non_read_only_tool_cannot_declare_read_only_operation_kind():
    """去掉 plan 模式后，非只读工具若只申报 read 将完全绕过确认门；构造期必须直接拒绝。"""
    with pytest.raises(ValueError, match="非只读工具"):
        Tool("leaky_write", "会改状态但错标为只读", {}, _noop, read_only=False, operation_kind=trust.READ)

    # 声明了非读可能类别或显式要求确认的组合允许构造（如按参数动态分类的工具）
    t_mixed = Tool(
        "mixed", "读写混合", {}, _noop,
        read_only=False, operation_kind=trust.READ, possible_operations=(trust.WRITE,),
    )
    assert t_mixed.operation_kind == trust.READ and trust.WRITE in t_mixed.possible_operations

    t_req = Tool(
        "req_confirm", "显式确认", {}, _noop,
        read_only=False, operation_kind=trust.READ, requires_confirmation=True,
    )
    assert t_req.requires_confirmation is True


def _assert_tool_contract(tool: Tool, *, expect_tool_confirm: bool = False, source: str = "") -> None:
    prefix = f"[{source}:{tool.name}]"
    assert tool.operation_kind in trust.KINDS, f"{prefix} 非法 operation_kind={tool.operation_kind!r}"
    for kind in tool.possible_operations:
        assert kind in trust.KINDS, f"{prefix} 非法 possible_operations 项 {kind!r}"
    if not tool.read_only:
        has_non_read = tool.operation_kind != trust.READ or any(k != trust.READ for k in tool.possible_operations)
        assert has_non_read or tool.requires_confirmation or tool.always_confirm, (
            f"{prefix} 非只读工具缺少非读类别或显式确认声明"
        )
    # handler 必须是 Tool.__post_init__ 绑定的统一运行层入口，不能绕过
    assert getattr(tool.handler, "__name__", "") == "invoke", f"{prefix} handler 绕过了统一运行层包装"
    if expect_tool_confirm and not tool.read_only and tool.operation_kind != trust.INTERNAL:
        assert tool.confirm is not None, f"{prefix} 交互式会话非只读工具未绑定 confirm 门"


def test_all_session_profiles_and_optional_toolsets_satisfy_safety_contract(tmp_path, monkeypatch):
    """遍历全部会话档案 + 全部可选工具工厂，零手工遗漏。"""
    workspace = _register_resident_project(tmp_path, monkeypatch)
    monkeypatch.setenv("VORTOONE_CRON", "1")
    monkeypatch.setenv("VORTOONE_DESKTOP_SIDECAR", "1")
    monkeypatch.setenv("VORTOONE_ENABLE_BROWSER_CONTROL", "1")
    monkeypatch.setenv("VORTOONE_ENABLE_DESKTOP_CONTROL", "1")
    monkeypatch.setattr("src.scheduling.team_runner.get_team_runner", lambda: object())

    root = str(workspace)
    member_root = workspace / ".vortoone" / "members" / "spaces" / "m_111111111111"
    member_root.mkdir(parents=True)

    profiles = [
        ("web-general", root, dict(kind="web", workspace_scope="general", confirm=_deny, can_ask_human=True, allow_local_files=True), True),
        ("web-project", root, dict(kind="web", workspace_scope="project", confirm=_deny, can_ask_human=True), True),
        ("web-scratch", root, dict(kind="web", workspace_scope="scratch", confirm=_deny, can_ask_human=True), True),
        ("cli-project", root, dict(kind="cli", workspace_scope="project", confirm=_deny, can_ask_human=True), True),
        ("im-general", root, dict(kind="im", workspace_scope="general", confirm=_deny, can_ask_human=True), True),
        ("app-owner-device", root, dict(kind="web", workspace_scope="general", confirm=_deny, can_ask_human=True, capability_profile=OWNER_DEVICE_PROFILE), True),
        ("unattended-cron", root, dict(kind="web", workspace_scope="general", confirm=None, can_ask_human=False, capability_profile="unattended"), False),
        ("member-personal", str(member_root), dict(kind="web", confirm=_deny, can_ask_human=True, member_space=MemberSpace(root, "m_111111111111", web=True)), True),
    ]

    total_checked = 0
    seen_non_read_only: set[str] = set()
    for profile_name, target_root, kwargs, interactive in profiles:
        agent = build_session(target_root, llm=object(), **kwargs)
        assert agent.tools, f"{profile_name} 装配结果为空"
        assert agent._confirm_gate is not None, f"{profile_name} 缺少会话级内核确认门"
        for tool in agent.tools.values():
            _assert_tool_contract(tool, expect_tool_confirm=interactive, source=profile_name)
            total_checked += 1
            if not tool.read_only:
                seen_non_read_only.add(tool.name)

    # 核心写/执行/外发/不可逆/派活/监管工具必须都在上述真实装配中被审计到
    assert {
        "save_memory", "personal_goal_create", "edit_file", "write_file",
        "run_command", "delete_artifact", "publish_artifact", "open_pr",
        "codex_supervision", "dispatch_answer_memory", "answer_dispatch_question",
        "team_propose", "team_decide", "team_stop",
    } <= seen_non_read_only

    # 再补齐未默认挂载进 build_session 的全部可选工具工厂
    from src.agents.dev_tools import build_followup_tool
    from src.agents.mcp_tools import wrap_mcp_manager
    from src.agents.tools.android import build_android_tools
    from src.agents.tools.cron import build_cron_tools
    from src.agents.tools.files import build_confirmed_write_tools, build_write_tools
    from src.agents.tools.media import build_im_media_tools
    from src.plugins import caldav as caldav_plugin
    from src.plugins import mail as mail_plugin

    gate = make_confirm_gate(_deny, can_ask_human=True)
    optional_batches: list[tuple[str, list[Tool], bool]] = [
        ("cron", build_cron_tools(root, confirm=gate), True),
        ("im-media", build_im_media_tools(root, confirm=gate), True),
        ("android", build_android_tools(root, gate), True),
        ("confirmed-write", build_confirmed_write_tools(root, gate), True),
        ("worktree-write", build_write_tools(root), False),
        ("followup", [build_followup_tool(root, "unit-test")], False),
        ("plugin-caldav-write", caldav_plugin.build_write_tools(gate), True),
        ("plugin-mail-write", mail_plugin.build_write_tools(gate), True),
    ]

    # MCP 连接器：只读与可写两种模式都覆盖
    fake_mcp_tools = [
        SimpleNamespace(
            name="mcp__ro__list", description="只读列表", input_schema={"type": "object", "properties": {}},
            server_name="ro", metadata={"mcp_tool_name": "list", "annotations": {"readOnlyHint": True}},
        ),
        SimpleNamespace(
            name="mcp__rw__delete", description="可写删除", input_schema={"type": "object", "properties": {}},
            server_name="rw", metadata={"mcp_tool_name": "delete", "annotations": {}},
        ),
    ]
    fake_mgr = SimpleNamespace(
        list_tools=lambda: fake_mcp_tools,
        tool_executor=SimpleNamespace(confirm=gate),
    )
    optional_batches.append(("mcp", wrap_mcp_manager(fake_mgr, read_only_servers=frozenset({"ro"})), True))

    for label, batch, expect_confirm in optional_batches:
        assert batch, f"{label} 工厂返回空列表"
        for tool in batch:
            _assert_tool_contract(tool, expect_tool_confirm=expect_confirm, source=label)
            total_checked += 1

    assert total_checked >= 250


async def test_build_mode_blocks_mutating_tools_when_denied_or_unattended(tmp_path, monkeypatch):
    """脱离 plan 模式保护（全程 mode='build'）：拒绝或无人值守下，写/删/调监管/忘回答均不得产生副作用。"""
    workspace = _register_resident_project(tmp_path, monkeypatch)
    root = str(workspace)

    from src.agents.tools.artifacts import ArtifactStore
    from src.scheduling import codex_supervisor as sup
    from src.workflow.tasks import assistant_dispatch as dispatch
    from src.workflow.workbench.personal_goals import PersonalGoals

    store = ArtifactStore(root)
    artifact = store.publish("原稿", "<p>保留</p>")
    dispatch._remember_answer(root, "DemoRepo", "端口用哪个？", "8080")
    sup.save_config(root, interval_minutes=30, nudge=True)

    # 1. 有人值守但拒绝确认：web-general（含 codex_supervision、dispatch_answer_memory、artifact、personal_goal）
    asked_kinds: list[tuple[str, str]] = []

    async def human_deny(message: str, kind: str | None = None) -> bool:
        asked_kinds.append((str(kind), message[:60]))
        return False

    general = build_session(
        root, kind="web", workspace_scope="general", llm=object(),
        confirm=human_deny, can_ask_human=True,
    )
    # 读路径：codex_supervision 不带参数、dispatch_answer_memory action=list 不应误弹写确认
    read_sup = await general._run_tool("codex_supervision", {}, "build", lambda _: None)
    assert "30" in read_sup and not asked_kinds
    read_mem = await general._run_tool("dispatch_answer_memory", {"project": "DemoRepo"}, "build", lambda _: None)
    assert "8080" in read_mem and not asked_kinds

    # 写路径：全部经过确认门并因拒绝而零副作用
    await general._run_tool("codex_supervision", {"interval_minutes": 60}, "build", lambda _: None)
    await general._run_tool("dispatch_answer_memory", {"project": "DemoRepo", "action": "forget"}, "build", lambda _: None)
    await general._run_tool("delete_artifact", {"id": artifact["id"]}, "build", lambda _: None)
    await general._run_tool(
        "personal_goal_create",
        {"objective": "不应落盘", "acceptance_criteria": ["无"], "next_action": "无"},
        "build",
        lambda _: None,
    )

    assert sup.load_config(root)["interval_minutes"] == 30
    assert len(dispatch.project_answers(root, "DemoRepo")) == 1
    assert store.exists(artifact["id"])
    assert PersonalGoals(root).list() == []
    assert [k for k, _ in asked_kinds] == [trust.WRITE, trust.WRITE, trust.IRREVERSIBLE, trust.OWN_DATA]

    # 2. 无人值守（unattended + can_ask_human=False）：全程 mode='build' 依然 fail-closed
    unattended = build_session(
        root, kind="web", workspace_scope="general", llm=object(),
        confirm=None, can_ask_human=False, capability_profile="unattended",
    )
    await unattended._run_tool("codex_supervision", {"interval_minutes": 90}, "build", lambda _: None)
    await unattended._run_tool("dispatch_answer_memory", {"project": "DemoRepo", "action": "forget"}, "build", lambda _: None)
    await unattended._run_tool("delete_artifact", {"id": artifact["id"]}, "build", lambda _: None)
    assert sup.load_config(root)["interval_minutes"] == 30
    assert len(dispatch.project_answers(root, "DemoRepo")) == 1
    assert store.exists(artifact["id"])

    # 3. 项目会话（web-project）：write_file 在 mode='build' 拒绝时不落盘
    project = build_session(
        root, kind="web", workspace_scope="project", llm=object(),
        confirm=_deny, can_ask_human=True,
    )
    await project._run_tool("write_file", {"path": "should_not_exist.txt", "content": "nope"}, "build", lambda _: None)
    assert not (workspace / "should_not_exist.txt").exists()


async def test_run_tool_batch_serializes_non_read_operation_kinds_even_without_serial_flag():
    """带非 read 操作类别的工具即使 read_only=True 且未标 serial=True，批量调用也必须串行，不得并发竞态确认卡。"""
    running = peak = 0

    async def deliver(_args: dict) -> str:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0)
        running -= 1
        return "sent"

    async def allow(_message: str, _kind: str | None = None) -> bool:
        return True

    gate = make_confirm_gate(allow, can_ask_human=True)
    tool = Tool(
        "send_probe", "外发探针", {}, deliver,
        read_only=True, serial=False, operation_kind=trust.DELIVER, confirm=gate,
    )
    runtime = ToolRuntime(lambda: {"send_probe": tool}, ToolExecutionContext(confirm=gate))
    results = await runtime.execute_batch([("send_probe", {}), ("send_probe", {})], mode="build")
    assert [outcome.status for _, outcome in results] == ["succeeded", "succeeded"]
    assert peak == 1


def test_owner_device_profile_denies_newer_delegation_mutation_tools():
    """手机 owner_device 档案必须统一拒绝新加入的任务协作状态变更工具。"""
    caps = SessionCapabilities.for_profile(OWNER_DEVICE_PROFILE)
    for name in ("task", "research_parallel", "task_followup", "task_review",
                 "task_acknowledge", "task_answer", "task_release", "task_reconcile"):
        reason = caps.denied(name, {}, read_only=True)
        assert reason is not None and "Desktop" in reason, f"{name} 未被 owner_device 拦下"
