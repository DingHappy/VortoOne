"""Exercise coordinator grants and durable fan-out receipts without an HTTP listener or model."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.agents.worktree import personal_git
from src.workflow.workbench_space import WorkbenchSecurityError, WorkbenchService, bridge_mcp


@pytest.fixture
async def workspace(tmp_path, monkeypatch, isolated_personal_codex_git):
    repo = tmp_path / "repo"
    repo.mkdir()
    personal_git(repo, "init", "-b", "main")
    personal_git(repo, "config", "user.name", "Test")
    personal_git(repo, "config", "user.email", "test@example.org")
    personal_git(repo, "commit", "--allow-empty", "-m", "init")

    def start(server):
        server._port = 12345
        return server

    monkeypatch.setattr(bridge_mcp.BridgeMcpLoopbackServer, "start", start)
    monkeypatch.setattr(
        bridge_mcp.BridgeMcpLoopbackServer, "running", property(lambda srv: srv.port > 0)
    )
    prompts = []

    async def run(ctx):
        prompts.append(ctx.prompt)
        return {"text": "done"}

    svc = WorkbenchService(tmp_path / "state", builtin_runner=run)
    desk = svc.create_desk(owner_subject="dev", title="Project", kind="code", repo_root=str(repo))
    source = await svc.create_session(
        owner_subject="dev", desk_id=desk.id, tool_id="builtin", coordinator=True
    )
    server = svc.ensure_desk_bridge_server("dev", desk, source_session_id=source.id)
    try:
        yield SimpleNamespace(svc=svc, desk=desk, source=source, server=server, prompts=prompts)
    finally:
        await svc.shutdown()
        assert not server.running


def _rpc(server, name=None, **args):
    request = {"id": 1, "jsonrpc": "2.0", "method": "tools/list"}
    if name:
        request.update(method="tools/call", params={"name": name, "arguments": args})
    return server.handler.handle_jsonrpc(request, authorization=f"Bearer {server.scope.nonce}")


async def _dispatch(server, **overrides):
    args = {"request_id": "task-01", "prompt": "review", "tool_id": "builtin", **overrides}
    status, response = await asyncio.to_thread(_rpc, server, "workbench_fanout_worker", **args)
    assert status == 200
    return response["result"]


async def test_only_bound_coordinator_receives_extra_tools_until_deleted(workspace):
    svc, desk, source, coordinator = (
        workspace.svc,
        workspace.desk,
        workspace.source,
        workspace.server,
    )
    ordinary = await svc.create_session(
        owner_subject="dev", desk_id=desk.id, tool_id="builtin", create_worktree=False
    )
    public = svc.ensure_desk_bridge_server("dev", desk, source_session_id=ordinary.id)
    assert public is svc.ensure_desk_bridge_server("dev", desk)
    assert coordinator is svc.ensure_desk_bridge_server("dev", desk, source_session_id=source.id)
    assert [len(_rpc(srv)[1]["result"]["tools"]) for srv in (public, coordinator)] == [3, 6]
    assert _rpc(public, "workbench_list_sessions")[1]["error"]["code"] == -32601
    assert (
        _rpc(public, "workbench_fanout_worker", source_session_id=source.id)[1]["error"]["code"]
        == -32601
    )
    for session, expected in [(source, coordinator), (ordinary, public)]:
        env = svc._bridge_env_for_session("dev", desk, session)
        assert env["VORTOONE_BRIDGE_MCP_TOKEN"] == expected.scope.nonce
    assert public.scope.nonce != coordinator.scope.nonce
    other = svc.create_desk(
        owner_subject="dev", title="Other", kind="code", repo_root=desk.repo_root
    )
    with pytest.raises(WorkbenchSecurityError):
        svc.ensure_desk_bridge_server("dev", other, source_session_id=source.id)
    await svc.delete_session("dev", source.id)
    assert not coordinator.running and public.running
    assert _rpc(coordinator)[0] == 403
    await svc.delete_desk("dev", desk.id)
    assert not public.running


async def test_coordinator_checks_worktree_identity_and_policy_on_every_request(workspace):
    svc, server = workspace.svc, workspace.server
    settings = svc.get_policy()
    settings["tools"].update(allowedMcpServers=[], allowUnlistedLocalMcp=False)
    svc.store.save_policy(settings, org_id="", updated_by="dev")
    assert _rpc(server)[0] == 403
    settings["tools"]["allowUnlistedLocalMcp"] = True
    svc.store.save_policy(settings, org_id="", updated_by="dev")
    assert _rpc(server)[0] == 200
    checkout = Path(workspace.source.worktree_path)
    checkout.rename(checkout.with_name("moved"))
    checkout.mkdir()
    assert _rpc(server)[0] == 403


async def test_titles_pulled_content_and_dispatch_receipts_are_redacted(workspace):
    svc, server = workspace.svc, workspace.server
    marker = "sk-" + "synthetic" * 3
    subject = "Review " + marker
    svc.store.upsert_enterprise_link(
        owner_subject="dev",
        desk_id=workspace.desk.id,
        org_id="test",
        resource_type="work",
        resource_id="demo",
        title=subject,
        snapshot={"items": [subject]},
    )
    receipt = await _dispatch(server, title=subject)
    child = receipt["structuredContent"]["sessionId"]
    assert not svc.store.is_coordinator("dev", child)
    assert svc.store.session_has_taint("dev", child)
    assert "worktree_path" not in str(receipt)
    results = [
        receipt,
        _rpc(server, "workbench_list_sessions"),
        _rpc(server, "workbench_read_session_summary", session_id=child),
        _rpc(server, "workbench_list_pulled_context"),
        _rpc(server, "workbench_get_pulled_context", resource_id="demo"),
    ]
    for result in results:
        text = json.dumps(result)
        assert marker not in text and "[REDACTED_API_KEY]" in text


async def test_slow_checkout_reuses_receipt_without_duplicate_commands(workspace, monkeypatch):
    svc, server = workspace.svc, workspace.server
    started, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
    create = svc.create_session
    dispatch = svc.fanout_desk_workers

    async def delayed(**kwargs):
        started.set()
        await release.wait()
        return await create(**kwargs)

    async def observe(**kwargs):
        response = await dispatch(**kwargs)
        finished.set()
        return response

    monkeypatch.setattr(svc, "create_session", delayed)
    monkeypatch.setattr(svc, "fanout_desk_workers", observe)
    monkeypatch.setattr(bridge_mcp, "_FANOUT_WAIT_SECONDS", 0.05)
    try:
        first = await _dispatch(server)
        await asyncio.wait_for(started.wait(), 3)
        monkeypatch.setattr(bridge_mcp, "_FANOUT_WAIT_SECONDS", 5)
        second = await _dispatch(server)
        for result in (first, second):
            assert result["structuredContent"]["state"] == "pending"
            assert result["structuredContent"]["requestId"] == "task-01"
        assert not workspace.prompts
    finally:
        release.set()
    await asyncio.wait_for(finished.wait(), 8)
    result = await _dispatch(server)
    assert not result["isError"] and result["structuredContent"]["requestId"] == "task-01"
    sid = result["structuredContent"]["sessionId"]
    await asyncio.gather(*list(svc._turn_tasks.values()))
    assert workspace.prompts == ["review"]
    assert (await _dispatch(server, prompt="changed"))["isError"]
    await svc.delete_session("dev", sid)
    assert (await _dispatch(server))["structuredContent"]["state"] == "deleted"
    assert workspace.prompts == ["review"]


async def test_policy_change_during_checkout_prevents_first_command(workspace, monkeypatch):
    svc, server = workspace.svc, workspace.server
    create = svc.create_session

    async def revoke(**kwargs):
        child = await create(**kwargs)
        settings = svc.get_policy()
        settings["tools"].update(allowedMcpServers=[], allowUnlistedLocalMcp=False)
        svc.update_policy(settings, updated_by="dev")
        return child

    monkeypatch.setattr(svc, "create_session", revoke)
    outcome = await _dispatch(server)
    assert outcome["isError"] and outcome["structuredContent"]["state"] == "failed"
    assert outcome["structuredContent"]["requestId"] == "task-01"
    assert workspace.prompts == []
    assert _rpc(server)[0] == 403


async def test_fanout_rejects_missing_id_invalid_inputs_and_caller_supplied_source(workspace):
    server = workspace.server
    for args in [
        {"request_id": ""},
        {"request_id": "id with spaces"},
        {"request_id": "x" * 97},
        {"source_session_id": workspace.source.id},
        {"prompt": "x" * 8001},
        {"prompt": ["text"]},
    ]:
        assert (await _dispatch(server, **args))["isError"]
    assert workspace.prompts == []


async def test_coordinator_grant_and_taint_propagation_on_real_adapter_path(workspace, monkeypatch):
    """Stub the engine call only. The service must select the right token for each ACP turn."""
    from src.agents.backends.execution import ExecutionRef, ExecutionState
    from src.agents.backends.tool_adapters import ToolTurnOutcome
    from src.sandbox import policy

    svc, desk = workspace.svc, workspace.desk
    contexts = {}
    monkeypatch.setattr(policy, "shell_enabled", lambda: True)

    async def capture(ctx, **kwargs):
        contexts[ctx.session_id] = ctx
        return ToolTurnOutcome(
            ref=ExecutionRef(backend_id="test", instance_id="stub", run_id=ctx.session_id),
            state=ExecutionState.FINISHED,
            text="ok",
        )

    monkeypatch.setattr(svc.registry.get("antigravity"), "run_prompt_turn", capture)
    parent = await svc.create_session(
        owner_subject="dev", desk_id=desk.id, tool_id="antigravity", coordinator=True
    )
    await svc.send_prompt(owner_subject="dev", session_id=parent.id, text="plan", tainted=True)
    server = svc.ensure_desk_bridge_server("dev", desk, source_session_id=parent.id)
    assert contexts[parent.id].extra_env["VORTOONE_BRIDGE_MCP_TOKEN"] == server.token
    child = (await _dispatch(server, tool_id="antigravity"))["structuredContent"]["sessionId"]
    await asyncio.gather(*list(svc._turn_tasks.values()))
    assert not contexts[parent.id].approve_action("edit")
    assert not contexts[child].approve_action("edit")
    assert contexts[child].extra_env["VORTOONE_BRIDGE_MCP_TOKEN"] != server.token
    assert (
        len(
            _rpc(svc.ensure_desk_bridge_server("dev", desk, source_session_id=child))[1]["result"][
                "tools"
            ]
        )
        == 3
    )
