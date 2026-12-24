"""ADR-043 Phase 2 单元测试：策略持久化、元数据审计、BridgeMcp 与企业 Work Pull/Push 闭环。"""

from __future__ import annotations

import asyncio
import csv
import io
import json
from pathlib import Path
import sqlite3
import subprocess

import pytest

from src.workflow.board.store import Board
from src.workflow.workbench_space import (
    BridgeMcpHandler,
    BridgeMcpScope,
    PolicyGuard,
    WorkbenchConflict,
    WorkbenchError,
    WorkbenchSecurityError,
    WorkbenchService,
    WorkbenchStore,
    local_default_policy,
)
from src.workflow.workbench_space.enterprise_bridge import format_delivery_card_markdown


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@vorto.local"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Vorto Test"], cwd=repo, check=True)
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def test_store_migrates_v1_schema_seamlessly_and_persists_policy_and_audit(tmp_path: Path):
    store = WorkbenchStore(tmp_path)
    # 模拟遗留 v1 版本标记，再次打开应无缝升至 v2
    with sqlite3.connect(str(store.db_path)) as conn:
        conn.execute("UPDATE schema_meta SET value = '1' WHERE key = 'schema_version'")
        conn.commit()
    reopened = WorkbenchStore(tmp_path)
    assert reopened.get_policy() is None

    saved1 = reopened.save_policy(local_default_policy().to_dict(), updated_by="owner-1")
    assert saved1["revision"] == 1
    saved2 = reopened.save_policy(saved1, updated_by="owner-1")
    assert saved2["revision"] == 2
    loaded = reopened.get_policy()
    assert loaded is not None and loaded["revision"] == 2

    rec = reopened.append_audit(
        owner_subject="owner-1",
        org_id="local",
        action="enterprise_pull",
        desk_id="desk_1234567890abcdef",
        resource_ref="work:iss-1",
        metadata={"work_number": 7},
    )
    listed = reopened.list_audit(org_id="local", limit=10)
    assert len(listed) == 1
    assert listed[0].id == rec.id
    assert listed[0].metadata == {"work_number": 7}


def test_service_policy_update_fail_closed_and_persists_across_restart(tmp_path: Path):
    svc = WorkbenchService(tmp_path)
    assert svc.get_policy()["models"]["mode"] == "local_default"

    # enterprise_gateway 缺少 allowedProviders 必须 fail-closed 拒绝
    bad_policy = svc.get_policy()
    bad_policy["models"]["mode"] = "enterprise_gateway"
    bad_policy["models"]["allowedProviders"] = []
    with pytest.raises(WorkbenchError):
        svc.update_policy(bad_policy, updated_by="owner-1")

    # 合法切换至 enterprise_gateway
    good = svc.get_policy()
    good["models"]["mode"] = "enterprise_gateway"
    good["models"]["allowedProviders"] = ["company-gateway"]
    good["security"]["sandboxRequired"] = True
    updated = svc.update_policy(good, updated_by="owner-1", org_id="local")
    assert updated["revision"] == 1
    assert updated["models"]["mode"] == "enterprise_gateway"

    # 重启服务实例后应恢复持久化策略与元数据审计记录
    svc2 = WorkbenchService(tmp_path)
    assert svc2.get_policy()["orgId"] == "local"
    assert svc2.get_policy()["revision"] == 1
    assert svc2.get_policy()["models"]["mode"] == "enterprise_gateway"
    assert svc2.get_policy()["security"]["sandboxRequired"] is True
    audit = svc2.list_audit(limit=5)
    assert audit and audit[0].action == "policy_updated"


def test_saved_enterprise_gateway_blocks_existing_and_new_cli_sessions(tmp_path, monkeypatch):
    monkeypatch.setattr("src.sandbox.policy.shell_enabled", lambda: True)
    svc = WorkbenchService(tmp_path)
    desk = svc.create_desk(owner_subject="owner", title="Before update", kind="general")
    session = asyncio.run(svc.create_session(owner_subject="owner", desk_id=desk.id, tool_id="codex"))

    admin = WorkbenchService(tmp_path)
    policy = admin.get_policy()
    policy["models"].update(mode="enterprise_gateway", allowedProviders=["company"])
    admin.update_policy(policy, updated_by="owner", org_id="acme")
    for client in (svc, WorkbenchService(tmp_path)):
        with pytest.raises(WorkbenchSecurityError, match="BYOS"):
            asyncio.run(client.send_prompt(owner_subject="owner", session_id=session.id, text="hello"))
        with pytest.raises(WorkbenchSecurityError, match="BYOS"):
            asyncio.run(client.create_session(owner_subject="owner", desk_id=desk.id, tool_id="codex"))
        with pytest.raises(WorkbenchSecurityError, match="BYOS"):
            asyncio.run(client.handover_session(
                owner_subject="owner", session_id=session.id, target_tool_id="claude-code"
            ))
        assert len(client.store.list_sessions("owner", desk.id)) == 1

    # 升级自未记录当前组织的数据库，仍应找到最近的策略。
    with sqlite3.connect(svc.store.db_path) as conn:
        conn.execute("DELETE FROM schema_meta WHERE key = 'active_policy'")
    assert WorkbenchService(tmp_path).get_policy()["orgId"] == "acme"
    with sqlite3.connect(svc.store.db_path) as conn:
        conn.execute("UPDATE workbench_policies SET policy_json = 'null'")
    with pytest.raises(WorkbenchError):
        WorkbenchService(tmp_path)


def test_audit_export_does_not_inherit_list_limit(tmp_path):
    svc = WorkbenchService(tmp_path)
    ids = {
        svc.store.append_audit(owner_subject="owner", org_id="org", action="pull").id
        for _ in range(211)
    }
    svc.store.append_audit(owner_subject="owner", org_id="other", action="pull")
    assert len(svc.list_audit(org_id="org", limit=500)) == 200
    _, csv_data = svc.export_audit(org_id="org", fmt="csv")
    _, jsonl_data = svc.export_audit(org_id="org", fmt="jsonl")
    assert {row["id"] for row in csv.DictReader(io.StringIO(csv_data))} == ids
    assert {json.loads(row)["id"] for row in jsonl_data.splitlines()} == ids
    assert len(svc.export_audit(org_id="org", limit=10)[1].splitlines()) == 10


def test_hosted_pull_is_distinct_and_summary_is_not_verified(tmp_path):
    board = Board(str(tmp_path))
    issue = board.create(
        {"type": "person", "id": "owner"}, {"title": "Meeting notes"},
        audience={"mode": "everyone", "userIds": [], "channelId": None},
    )
    svc = WorkbenchService(tmp_path)
    pull = dict(owner_subject="owner", org_id="org", work_id=issue["id"])
    local = svc.pull_enterprise_work(**pull)
    hosted = svc.pull_enterprise_work(**pull, execution_host="server_hosted")
    desk_id = hosted["desk"]["id"]
    assert desk_id != local["desk"]["id"]
    assert svc.pull_enterprise_work(**pull, execution_host="server_hosted")["desk"]["id"] == desk_id
    assert svc.list_enterprise_work("owner", org_id="other")[0]["linkedDeskId"] is None
    bundle = asyncio.run(svc.create_staging_bundle(owner_subject="owner", desk_id=desk_id, summary="Notes"))
    svc.push_staging_bundle(owner_subject="owner", actor_id="owner", desk_id=desk_id, bundle_id=bundle.id)
    card = next(event["text"] for event in board.activity(issue["id"]) if event["kind"] == "comment")
    assert "未运行验证" in card and "Verified" not in card


def test_bridge_mcp_enforces_bearer_nonce_and_scoped_read_only_context(tmp_path: Path):
    store = WorkbenchStore(tmp_path)
    guard = PolicyGuard(local_default_policy())
    desk_a = store.create_desk(
        owner_subject="u1", title="Desk A", kind="general", working_dir=str(tmp_path)
    )
    desk_b = store.create_desk(
        owner_subject="u1", title="Desk B", kind="general", working_dir=str(tmp_path)
    )

    store.upsert_enterprise_link(
        owner_subject="u1",
        desk_id=desk_a.id,
        org_id="local",
        resource_type="work",
        resource_id="work-a",
        title="#1 Auth",
        snapshot={"secretLeak": "sk-1234567890abcdefghijklmnop", "title": "Auth"},
    )
    store.upsert_enterprise_link(
        owner_subject="u1",
        desk_id=desk_b.id,
        org_id="local",
        resource_type="work",
        resource_id="work-b",
        title="#2 Secret",
        snapshot={"title": "Other Desk"},
    )

    scope = BridgeMcpScope.create(owner_subject="u1", desk_id=desk_a.id)
    handler = BridgeMcpHandler(store, guard, scope)

    # 缺失或错误 Nonce 必须返回 401
    code, err = handler.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert code == 401
    assert err["error"]["code"] == -32001

    auth = f"Bearer {scope.nonce}"
    code, tools_res = handler.handle_jsonrpc(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, authorization=auth
    )
    assert code == 200
    assert len(tools_res["result"]["tools"]) == 3

    # 读取已 Pull 上下文自动触发 DLP 脱敏，且越权读取 Desk B 资源会被拒
    code, got_a = handler.handle_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "workbench_get_pulled_context", "arguments": {"resource_id": "work-a"}},
        },
        authorization=auth,
    )
    assert code == 200
    assert got_a["result"]["isError"] is False
    snap = got_a["result"]["structuredContent"]["snapshot"]
    assert snap["secretLeak"] == "[REDACTED_API_KEY]"

    code, got_b = handler.handle_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "workbench_get_pulled_context", "arguments": {"resource_id": "work-b"}},
        },
        authorization=auth,
    )
    assert code == 200
    assert got_b["result"]["isError"] is True

    # 写暂存笔记只落本机 draft，绝不推送到企业空间
    code, note = handler.handle_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "workbench_append_staging_note",
                "arguments": {"summary": "Unit tests verified"},
            },
        },
        authorization=auth,
    )
    assert code == 200
    assert note["result"]["structuredContent"]["push_state"] == "draft"


@pytest.mark.usefixtures("isolated_personal_codex_git")
def test_enterprise_pull_and_verified_push_end_to_end(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("src.sandbox.policy.shell_enabled", lambda: True)
    _init_git_repo(tmp_path)
    board = Board(str(tmp_path))
    issue = board.create(
        {"type": "person", "id": "owner-1"},
        {
            "title": "Fix login token expiry",
            "description": "Rotate token cleanly; do not leak sk-1234567890abcdefghijklmnop",
            "priority": "high",
            "criteria": [{"text": "pytest passes"}],
        },
        audience={"mode": "everyone", "userIds": [], "channelId": None},
    )

    svc = WorkbenchService(tmp_path)
    listed = svc.list_enterprise_work("owner-1", org_id="local")
    assert len(listed) == 1
    assert listed[0]["id"] == issue["id"]
    assert listed[0]["linkedDeskId"] is None

    # 1. Pull 到个人工具台（生成 Desk + 脱敏上下文文件）
    pulled = svc.pull_enterprise_work(
        owner_subject="owner-1", org_id="local", work_id=issue["id"]
    )
    assert pulled["reused"] is False
    desk_id = pulled["desk"]["id"]
    ctx_text = Path(pulled["contextPath"]).read_text(encoding="utf-8")
    assert "[REDACTED_API_KEY]" in ctx_text
    assert "sk-1234567890abcdefghijklmnop" not in ctx_text

    # 幂等再次 Pull 应复用同一 Desk
    pulled_again = svc.pull_enterprise_work(
        owner_subject="owner-1", org_id="local", work_id=issue["id"]
    )
    assert pulled_again["reused"] is True
    assert pulled_again["desk"]["id"] == desk_id

    # 列表应已标注 linkedDeskId
    listed_after = svc.list_enterprise_work("owner-1", org_id="local")
    assert listed_after[0]["linkedDeskId"] == desk_id

    # 2. 在仓库产生真实改动并生成含失败证据的暂存包 -> 推送必须被拦截
    (tmp_path / "README.md").write_text("# Demo\nfixed token expiry\n", encoding="utf-8")
    bad_bundle = asyncio.run(
        svc.create_staging_bundle(
            owner_subject="owner-1",
            desk_id=desk_id,
            summary="attempted fix",
            verify_command="exit 1",
        )
    )
    assert "验证失败" in format_delivery_card_markdown(bad_bundle, svc.guard, desk_title="Fix")
    with pytest.raises(WorkbenchConflict):
        svc.push_staging_bundle(
            owner_subject="owner-1",
            actor_id="owner-1",
            desk_id=desk_id,
            bundle_id=bad_bundle.id,
        )

    # 3. 生成验证通过的暂存包并 Push 回企业 Work
    good_bundle = asyncio.run(
        svc.create_staging_bundle(
            owner_subject="owner-1",
            desk_id=desk_id,
            summary="Fixed token expiry and verified",
            verify_command="echo VERIFY_OK",
        )
    )
    pushed = svc.push_staging_bundle(
        owner_subject="owner-1",
        actor_id="owner-1",
        desk_id=desk_id,
        bundle_id=good_bundle.id,
        move_to_review=True,
    )
    assert pushed["bundle"]["push_state"] == "pushed_enterprise"
    assert pushed["movedToReview"] is True
    assert pushed["workId"] == issue["id"]

    # 验证企业看板确实收到交付卡评论且状态已流转至 in_review
    updated_issue = board.read_issue(issue["id"])
    assert updated_issue is not None
    assert updated_issue["status"] == "in_review"
    activities = board.activity(issue["id"])
    comments = [a for a in activities if a["kind"] == "comment"]
    assert len(comments) == 1
    assert "Verified by VortoOne Workbench" in comments[0]["text"]
    assert "VERIFY_OK" in comments[0]["text"]
    assert "+1" in comments[0]["text"]

    # 元数据审计应同时记录 enterprise_pull 与 enterprise_push，且不含原始源码
    audit = svc.list_audit(org_id="local", limit=10)
    actions = [a.action for a in audit]
    assert "enterprise_push" in actions
    assert "enterprise_pull" in actions


def test_bridge_mcp_loopback_server_and_cli_env_injection(tmp_path: Path, monkeypatch):
    """验证本机外部 CLI 自动获得临时回环 BridgeMcp 环境变量（绝不含企业主 Token），
    且可通过真实 127.0.0.1 HTTP POST /mcp 读取已 Pull 上下文与写本机暂存笔记，
    同时 server_hosted 绝不暴露回环端口并在 shutdown 时确定性关闭。
    """
    monkeypatch.setattr("src.sandbox.policy.shell_enabled", lambda: True)
    import urllib.error
    import urllib.request

    from src.agents.backends.execution import ExecutionRef
    from src.agents.backends.tool_adapters import (
        AdapterRegistry,
        ToolProbeInfo,
        ToolPromptContext,
        ToolTurnOutcome,
    )

    captured_envs: list[dict[str, str]] = []

    class _CaptureCliAdapter:
        tool_id = "claude-code"
        name = "Claude Code"
        vendor = "Anthropic"
        tool_kind = "agent_cli"
        capabilities = frozenset({"structured_turn"})

        def probe(self) -> ToolProbeInfo:
            return ToolProbeInfo(
                tool_id=self.tool_id,
                name=self.name,
                vendor=self.vendor,
                tool_kind="agent_cli",
                status="ready",
                binary_name="claude",
                binary_path="/usr/local/bin/claude",
                capabilities=("structured_turn",),
                summary_zh="fake",
                summary_en="fake",
            )

        async def spawn_interactive_pty(self, **kwargs):
            raise NotImplementedError

        async def run_prompt_turn(self, ctx: ToolPromptContext, *, on_output=None) -> ToolTurnOutcome:
            captured_envs.append(dict(ctx.extra_env))
            return ToolTurnOutcome(
                ref=ExecutionRef(run_id="r1", backend_kind="cli", process_instance="p1"),
                state="finished",
                text="ok",
                exit_code=0,
            )

    board = Board(str(tmp_path))
    issue = board.create(
        {"type": "person", "id": "owner-1"},
        {"title": "Bridge Loopback Test", "description": "Read-only enterprise context"},
        audience={"mode": "everyone", "userIds": [], "channelId": None},
    )

    reg = AdapterRegistry({"claude-code": _CaptureCliAdapter()})
    svc = WorkbenchService(tmp_path, registry=reg)
    try:
        pulled = svc.pull_enterprise_work(
            owner_subject="owner-1",
            org_id="acme",
            work_id=issue["id"],
            execution_host="local_sidecar",
        )
        desk_id = pulled["desk"]["id"]
        session = asyncio.run(
            svc.create_session(
                owner_subject="owner-1",
                desk_id=desk_id,
                tool_id="claude-code",
                create_worktree=False,
            )
        )
        asyncio.run(
            svc.send_prompt(
                owner_subject="owner-1",
                session_id=session.id,
                text="check pulled context",
                wait=True,
            )
        )

        assert len(captured_envs) == 1
        env = captured_envs[0]
        assert env["VORTOONE_BRIDGE_MCP_URL"].startswith("http://127.0.0.1:")
        assert env["VORTOONE_BRIDGE_MCP_URL"].endswith("/mcp")
        assert len(env["VORTOONE_BRIDGE_MCP_TOKEN"]) >= 16
        assert env["VORTOONE_BRIDGE_DESK_ID"] == desk_id
        assert "VORTOONE_API_TOKEN" not in env

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def _post(url: str, payload: dict, auth: str | None = None) -> tuple[int, dict]:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    **({"Authorization": auth} if auth else {}),
                },
                method="POST",
            )
            try:
                with opener.open(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                return err.code, json.loads(err.read().decode("utf-8"))

        url = env["VORTOONE_BRIDGE_MCP_URL"]
        bearer = f"Bearer {env['VORTOONE_BRIDGE_MCP_TOKEN']}"

        # 无凭证或伪造 Nonce 必须返回 401
        st_unauth, _ = _post(url, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert st_unauth == 401

        # 合法 Nonce 可读取已 Pull 上下文并记录本机暂存笔记
        st_list, res_list = _post(
            url,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "workbench_list_pulled_context", "arguments": {}},
            },
            auth=bearer,
        )
        assert st_list == 200
        pulled_items = res_list["result"]["structuredContent"]["items"]
        assert len(pulled_items) == 1
        assert pulled_items[0]["resource_id"] == issue["id"]

        st_note, res_note = _post(
            url,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "workbench_append_staging_note",
                    "arguments": {"summary": "Loopback MCP verified"},
                },
            },
            auth=bearer,
        )
        assert st_note == 200
        assert res_note["result"]["structuredContent"]["push_state"] == "draft"

        # server_hosted 绝不启动回环 BridgeMcp
        hosted_desk = svc.create_desk(
            owner_subject="member-1",
            title="Hosted Only",
            kind="general",
            execution_host="server_hosted",
        )
        assert svc.ensure_desk_bridge_server("member-1", hosted_desk) is None

        srv = svc._bridge_servers.get(desk_id)
        assert srv is not None and srv.running
    finally:
        asyncio.run(svc.shutdown())

    assert svc._bridge_servers == {}
    assert not srv.running
