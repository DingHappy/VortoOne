"""ADR-043 Phase 2 单元测试：策略持久化、元数据审计、BridgeMcp 与企业 Work Pull/Push 闭环。"""

from __future__ import annotations

import asyncio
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
    WorkbenchService,
    WorkbenchStore,
    local_default_policy,
)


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
    updated = svc.update_policy(good, updated_by="owner-1")
    assert updated["revision"] == 1
    assert updated["models"]["mode"] == "enterprise_gateway"

    # 重启服务实例后应恢复持久化策略与元数据审计记录
    svc2 = WorkbenchService(tmp_path)
    assert svc2.get_policy()["revision"] == 1
    assert svc2.get_policy()["models"]["mode"] == "enterprise_gateway"
    assert svc2.get_policy()["security"]["sandboxRequired"] is True
    audit = svc2.list_audit(limit=5)
    assert audit and audit[0].action == "policy_updated"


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
    assert "VERIFY_OK" in comments[0]["text"]
    assert "+1" in comments[0]["text"]

    # 元数据审计应同时记录 enterprise_pull 与 enterprise_push，且不含原始源码
    audit = svc.list_audit(org_id="local", limit=10)
    actions = [a.action for a in audit]
    assert "enterprise_push" in actions
    assert "enterprise_pull" in actions
