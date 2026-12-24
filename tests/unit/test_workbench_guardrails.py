"""工作台跨引擎交接、策略和组织审计的边界。"""

import time
from unittest.mock import patch

import pytest

from src.agents.backends.execution import ExecutionRef, ExecutionState
from src.agents.backends.tool_adapters import ToolTurnOutcome
from src.sandbox import policy
from src.workflow.workbench_space import WorkbenchSecurityError, WorkbenchService


async def test_only_structured_handover_gets_latest_redacted_messages(tmp_path, monkeypatch):
    svc = WorkbenchService(tmp_path)
    desk = svc.create_desk(owner_subject="dev", title="test", kind="general")
    session = await svc.create_session(owner_subject="dev", desk_id=desk.id, tool_id="builtin")
    secret = "sk-" + "x" * 32

    def record(kind, text):
        svc.store.append_event(owner_subject="dev", session_id=session.id, event_type=kind, payload={"text": text})

    record("user_prompt", "old")
    for _ in range(101):
        record("tool_result", "noise")
    for i in range(3):
        record("user_prompt", str(i))
    record("assistant_text", "last " + secret)
    record("assistant_text", "")
    record("tool_result", "noise")
    target = await svc.handover_session(owner_subject="dev", session_id=session.id, target_tool_id="builtin")
    event = svc.store.list_events("dev", target.id)[0]
    assert event.payload["recentContext"] == ["User: 0", "User: 1", "User: 2", "builtin: last [REDACTED_API_KEY]"]

    monkeypatch.setattr(policy, "shell_enabled", lambda: True)
    with pytest.raises(WorkbenchSecurityError, match="终端"):
        await svc.handover_session(owner_subject="dev", session_id=session.id, target_tool_id="terminal")

    # 旧版已建的终端即使有交接记录，也只能收到用户本次明确输入的命令。
    terminal = await svc.create_session(owner_subject="dev", desk_id=desk.id, tool_id="terminal")
    svc.store.append_event(owner_subject="dev", session_id=terminal.id, event_type="system", payload=event.payload)
    monkeypatch.setattr(svc, "_bridge_env_for_session", lambda *a: {})
    seen = []

    async def capture(ctx, **kwargs):
        seen.append(ctx.prompt)
        return _outcome()

    monkeypatch.setattr(svc.registry.get("terminal"), "run_prompt_turn", capture)
    await svc.send_prompt(owner_subject="dev", session_id=terminal.id, text="pwd")
    assert seen == ["pwd"]
    with pytest.raises(WorkbenchSecurityError, match="批注"):
        await svc.send_prompt(owner_subject="dev", session_id=terminal.id, annotation_ids=["example"])


def _outcome():
    return ToolTurnOutcome(
        ref=ExecutionRef(backend_id="test", instance_id="stub", run_id="test"),
        state=ExecutionState.FINISHED, text="reply", native_session_id="native",
    )


async def test_acp_checks_mcp_taint_confirmation_and_history(tmp_path, monkeypatch):
    monkeypatch.setattr(policy, "shell_enabled", lambda: True)
    svc = WorkbenchService(tmp_path)
    desk = svc.create_desk(owner_subject="dev", title="test", kind="general")
    scope, handler = svc.create_bridge_mcp("dev", desk.id)
    auth = f"Bearer {scope.nonce}"
    assert handler.handle_jsonrpc({"method": "initialize"}, authorization=auth)[0] == 200
    doc = svc.get_policy()
    doc["tools"].update(allowedMcpServers=[], allowUnlistedLocalMcp=False)
    doc["security"]["requireConfirmFor"].append("edit")
    svc.update_policy(doc, updated_by="dev")
    assert handler.handle_jsonrpc({"method": "initialize"}, authorization=auth)[0] == 403
    session = await svc.create_session(owner_subject="dev", desk_id=desk.id, tool_id="antigravity")
    contexts = []

    async def capture(ctx, **kwargs):
        contexts.append(ctx)
        return _outcome()

    monkeypatch.setattr(svc.registry.get("antigravity"), "run_prompt_turn", capture)
    secret = "sk-" + "x" * 32
    for text, tainted in [(secret, False), ("second", True), ("third", False)]:
        turn = await svc.send_prompt(owner_subject="dev", session_id=session.id, text=text, tainted=tainted)
        assert turn["state"] == "finished"
    assert all(not ctx.extra_env and not ctx.allow_mcp for ctx in contexts)
    assert not svc._bridge_servers
    assert not contexts[0].history_context
    assert contexts[1].history_context == "User: [REDACTED_API_KEY]\nantigravity: reply"
    assert not contexts[0].approve_action("edit")
    assert contexts[0].approve_action("read")
    assert not contexts[1].approve_action("read")
    assert not contexts[2].approve_action("read")
    doc = svc.get_policy()
    doc["security"]["requireConfirmFor"].append("read")
    svc.update_policy(doc, updated_by="dev")
    assert not contexts[0].approve_action("read")


def test_recent_audit_shares_org_and_date_window_with_counts(tmp_path):
    store = WorkbenchService(tmp_path).store
    with patch("src.workflow.workbench_space.store.time.time", return_value=time.time() - 3 * 86400):
        store.append_audit(owner_subject="a", org_id="A", action="old")
    store.append_audit(owner_subject="a", org_id="A", action="current")
    for _ in range(22):
        store.append_audit(owner_subject="b", org_id="B", action="other")
    overview = store.admin_usage_overview(org_id="A", days=1)
    assert overview["totals"]["auditEventsInWindow"] == 1
    assert [row["action"] for row in overview["recentAudit"]] == ["current"]
