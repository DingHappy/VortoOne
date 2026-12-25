"""ADR-043 Phase 9 后端测试：
1. Worktree 文件树浏览、文件名搜索、二进制/越界/软链防护、原子保存与 SHA-256 乐观并发锁；
2. Coordinator Fan-out 并行派发（原子策略预检、并发上限保护、独立 Worktree）；
3. 回环 BridgeMcp 编排工具（workbench_list_sessions / read_session_summary / fanout_worker）
   与跨工作桌隔离、DLP 脱敏和非所有者 HTTP 403 边界。
"""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
import json
from pathlib import Path
import subprocess
import urllib.request

from fastapi.testclient import TestClient
import pytest

from src.sandbox import policy as sandbox_policy
from src.web import app_views, member_auth
from src.web.server import app
from src.workflow.members.accounts import MemberAccounts
from src.workflow.members.registry import MemberRegistry
from src.workflow.workbench_space import (
    WorkbenchConflict,
    WorkbenchError,
    WorkbenchSecurityError,
    WorkbenchService,
)


pytestmark = pytest.mark.usefixtures("isolated_personal_codex_git")


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return res.stdout.strip()


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    return repo


def test_worktree_files_tree_quick_edit_security_and_optimistic_concurrency(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(sandbox_policy, "shell_enabled", lambda: True)
    monkeypatch.setenv("VORTOONE_SANDBOX", "off")
    repo = _init_repo(tmp_path)
    outside = tmp_path / "secret.txt"
    outside.write_text("OUTSIDE_SECRET", encoding="utf-8")

    svc = WorkbenchService(tmp_path / "state")

    async def _run():
        try:
            desk = svc.create_desk(owner_subject="owner", title="Files Desk", kind="code", repo_root=str(repo))
            sess = await svc.create_session(
                owner_subject="owner", desk_id=desk.id, tool_id="builtin", create_worktree=True
            )
            assert sess.worktree_path is not None
            wt = Path(sess.worktree_path)

            # 创建测试噪声目录、二进制文件和逃逸符号链接
            (wt / "node_modules").mkdir()
            (wt / "node_modules" / "ignored.js").write_text("x", encoding="utf-8")
            (wt / "logo.bin").write_bytes(b"\x89PNG\x00\x01\x02")
            (wt / "escape_link.txt").symlink_to(outside)

            # 1. 目录列举自动跳过 .git / node_modules / 逃逸软链
            root_list = await svc.list_session_files("owner", sess.id)
            names = {e["name"] for e in root_list["entries"]}
            assert {"src", "README.md"}.issubset(names)
            assert "node_modules" not in names
            assert ".git" not in names
            assert "escape_link.txt" not in names

            # 2. 递归文件名搜索
            found = await svc.list_session_files("owner", sess.id, query="app.py")
            assert [e["path"] for e in found["entries"]] == ["src/app.py"]

            # 3. 安全拦截：穿越、.git、逃逸软链、二进制文件
            for bad_path in ("../secret.txt", "/etc/passwd", ".git/config", "escape_link.txt"):
                with pytest.raises(WorkbenchSecurityError):
                    await svc.read_session_file("owner", sess.id, path=bad_path)
            with pytest.raises(WorkbenchError):
                await svc.read_session_file("owner", sess.id, path="logo.bin")

            # 4. 读取 + 乐观并发保存（不影响主仓）
            doc = await svc.read_session_file("owner", sess.id, path="src/app.py")
            assert doc["content"] == "print('hello')\n"
            assert doc["lineCount"] == 2
            old_sha = doc["sha256"]

            saved = await svc.write_session_file(
                "owner",
                sess.id,
                path="src/app.py",
                content="print('updated')\n",
                expected_sha256=old_sha,
            )
            assert saved["sha256"] != old_sha
            assert (wt / "src" / "app.py").read_text(encoding="utf-8") == "print('updated')\n"
            assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "print('hello')\n"

            # 5. 模拟后台 Agent 改动后，旧 sha256 写入触发 409 冲突且不覆盖 Agent 改动
            (wt / "src" / "app.py").write_text("print('agent edit')\n", encoding="utf-8")
            with pytest.raises(WorkbenchConflict):
                await svc.write_session_file(
                    "owner",
                    sess.id,
                    path="src/app.py",
                    content="print('stale human edit')\n",
                    expected_sha256=saved["sha256"],
                )
            assert (wt / "src" / "app.py").read_text(encoding="utf-8") == "print('agent edit')\n"
        finally:
            await svc.shutdown()

    asyncio.run(_run())


async def test_fleet_reviews_manual_edits_and_open_annotations(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(sandbox_policy, "shell_enabled", lambda: False)
    repo = _init_repo(tmp_path)
    svc = WorkbenchService(tmp_path / "state")
    try:
        desk = svc.create_desk(owner_subject="owner", title="Files", kind="code", repo_root=str(repo))
        session = await svc.create_session(
            owner_subject="owner", desk_id=desk.id, tool_id="builtin", create_worktree=True
        )

        async def check_lane(expected: str):
            fleet = await svc.get_fleet_overview("owner")
            card, = fleet["sessions"]
            assert card["lane"] == expected
            assert fleet["summary"][f"{expected}Count"] == 1
            return card

        assert (await check_lane("idle"))["worktreeDirty"] is False
        doc = await svc.read_session_file("owner", session.id, path="README.md")
        saved = await svc.write_session_file(
            "owner", session.id, path="README.md", content="# Edited\n", expected_sha256=doc["sha256"]
        )
        edited = await check_lane("review")
        assert edited["executionState"] == "idle"
        assert edited["worktreeDirty"] is True
        assert edited["changedFiles"] == 1
        assert edited["openAnnotations"] == 0

        for state, lane in [("waiting_user", "attention"), ("running", "running"), ("finished", "review")]:
            svc.store.update_session("owner", session.id, execution_state=state)
            await check_lane(lane)

        svc.store.update_session("owner", session.id, execution_state="idle")
        await svc.write_session_file(
            "owner", session.id, path="README.md", content=doc["content"], expected_sha256=saved["sha256"]
        )
        await check_lane("idle")
        note = svc.create_annotation(
            owner_subject="owner", session_id=session.id, file_path="README.md", side="new",
            start_line=1, end_line=1, line_snippet="# Demo", comment="Check the title",
        )
        annotated = await check_lane("review")
        assert annotated["worktreeDirty"] is False
        assert annotated["openAnnotations"] == 1
        svc.update_annotation("owner", note.id, status="resolved")
        await check_lane("idle")

        svc.store.update_session("owner", session.id, native_session_id="resume-id")
        await check_lane("idle")
        svc.store.update_session("owner", session.id, execution_state="finished")
        await check_lane("review")
    finally:
        await svc.shutdown()


def test_coordinator_fanout_and_bridge_mcp_orchestration_with_rbac(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sandbox_policy, "shell_enabled", lambda: True)
    monkeypatch.setenv("VORTOONE_SANDBOX", "off")
    if hasattr(app.state, "workbench_services"):
        app.state.workbench_services.clear()

    repo = _init_repo(tmp_path)

    async def _mock_builtin(ctx):
        return {"text": f"done:{ctx.prompt}", "usage": {"input_tokens": 10, "output_tokens": 5}}

    svc = WorkbenchService(tmp_path, builtin_runner=_mock_builtin)

    async def _run():
        try:
            desk_a = svc.create_desk(owner_subject="owner", title="Coord Desk", kind="code", repo_root=str(repo))
            desk_b = svc.create_desk(owner_subject="owner", title="Other Desk", kind="general")
            other_sess = await svc.create_session(
                owner_subject="owner", desk_id=desk_b.id, tool_id="builtin", create_worktree=False
            )

            # 1. 原子预检：若任一子任务非法（terminal 非 AI），整个 fanout 不创建任何会话
            with pytest.raises(WorkbenchError):
                await svc.fanout_desk_workers(
                    owner_subject="owner",
                    desk_id=desk_a.id,
                    tasks=[
                        {"toolId": "builtin", "title": "Task 1", "prompt": "do 1"},
                        {"toolId": "terminal", "title": "Bad", "prompt": "do 2"},
                    ],
                )
            assert svc.store.list_sessions("owner", desk_a.id) == []

            # 2. 正常并行派发 2 个隔离 Worktree Worker
            res = await svc.fanout_desk_workers(
                owner_subject="owner",
                desk_id=desk_a.id,
                tasks=[
                    {"toolId": "builtin", "title": "Auth worker", "prompt": "audit auth sk-proj-1234567890abcdef123456"},
                    {"toolId": "builtin", "title": "UI worker", "prompt": "check tokens"},
                ],
            )
            assert len(res["spawned"]) == 2
            assert res["spawned"][0]["branch"] != res["spawned"][1]["branch"]

            # 等待后台回合完成
            await asyncio.sleep(0.15)

            # 3. 真实回环 BridgeMcp：验证 6 个工具、列出同桌会话、DLP 脱敏摘要、跨桌拒绝与 fanout_worker
            coordinator = await svc.create_session(
                owner_subject="owner", desk_id=desk_a.id, tool_id="builtin", coordinator=True
            )
            srv = svc.ensure_desk_bridge_server("owner", desk_a, source_session_id=coordinator.id)
            assert srv is not None
            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {srv.scope.nonce}",
            }

            def _rpc(payload: dict) -> dict:
                req = urllib.request.Request(
                    srv.url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return json.loads(resp.read().decode("utf-8"))

            tools_reply = await asyncio.to_thread(_rpc, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            tool_names = {t["name"] for t in tools_reply["result"]["tools"]}
            assert {
                "workbench_list_pulled_context",
                "workbench_list_sessions",
                "workbench_read_session_summary",
                "workbench_fanout_worker",
            }.issubset(tool_names)

            listed = await asyncio.to_thread(
                _rpc,
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "workbench_list_sessions", "arguments": {}},
                },
            )
            assert len(listed["result"]["structuredContent"]["sessions"]) == 3

            # 读取同桌会话摘要（自动 DLP 脱敏）
            first_sid = res["spawned"][0]["sessionId"]
            summary = await asyncio.to_thread(
                _rpc,
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "workbench_read_session_summary", "arguments": {"session_id": first_sid}},
                },
            )
            excerpts_text = json.dumps(summary["result"]["structuredContent"], ensure_ascii=False)
            assert "sk-proj-" not in excerpts_text
            assert "[REDACTED_API_KEY]" in excerpts_text

            # 跨工作桌读取另一工作桌的会话被拒绝
            cross = await asyncio.to_thread(
                _rpc,
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "workbench_read_session_summary", "arguments": {"session_id": other_sess.id}},
                },
            )
            assert cross["result"]["isError"] is True

            # 通过回环 BridgeMcp 派发第 3 个隔离 Worktree Worker
            via_mcp = await asyncio.to_thread(
                _rpc,
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "workbench_fanout_worker",
                        "arguments": {"request_id": "req_phase9_coord_1", "tool_id": "builtin", "title": "MCP Worker", "prompt": "verify docs"},
                    },
                },
            )
            assert via_mcp["result"]["isError"] is False
            assert via_mcp["result"]["structuredContent"]["title"] == "MCP Worker"
            assert len(svc.store.list_sessions("owner", desk_a.id)) == 4
            child = via_mcp["result"]["structuredContent"]["sessionId"]
            assert svc.store.session_has_taint("owner", child)
            assert not svc.store.is_coordinator("owner", child)

            # 4. 超出 MAX_FANOUT_WORKERS_PER_DESK（6）上限报 409 拒绝失控扩散
            with pytest.raises(WorkbenchConflict):
                await svc.fanout_desk_workers(
                    owner_subject="owner",
                    desk_id=desk_a.id,
                    tasks=[{"toolId": "builtin", "prompt": f"task {i}"} for i in range(4)],
                )
        finally:
            await svc.shutdown()

    asyncio.run(_run())

    # 5. 非所有者成员访问本地文件树 API 一律 403
    monkeypatch.setenv("VORTOONE_API_TOKEN", "owner-token-p9")
    accs = MemberAccounts(str(tmp_path))
    reg = MemberRegistry(str(tmp_path))
    aid = accs.create_external_only("carol@corp.example", "Carol", "https://sso.corp.example", "sub-carol")
    mid = reg.provision_external_member(
        name="Carol", email="carol@corp.example", account=aid, issuer="https://sso.corp.example"
    )
    accs.bind_member(aid, mid)
    tok = accs.open_external_session(aid, "https://sso.corp.example", "sub-carol")

    m_client = TestClient(app)
    m_client.cookies.set(member_auth.MEMBER_COOKIE, tok)
    same_origin = {"Origin": "http://testserver"}
    assert m_client.post(
        "/api/workbench/desks/dk_deadbeefdeadbeefdeadbeef/fanout", headers=same_origin,
        json={"requestId": "denied", "tasks": [{"toolId": "builtin", "prompt": "test"}]},
    ).status_code == 403
    assert m_client.post(
        "/api/workbench/desks/dk_deadbeefdeadbeefdeadbeef/sessions", headers=same_origin,
        json={"toolId": "builtin", "coordinator": True},
    ).status_code == 403
    assert m_client.get("/api/workbench/sessions/ts_deadbeefdeadbeefdeadbeef/files", headers=same_origin).status_code == 403
    assert m_client.get("/api/workbench/sessions/ts_deadbeefdeadbeefdeadbeef/files/content?path=README.md", headers=same_origin).status_code == 403
    assert m_client.put(
        "/api/workbench/sessions/ts_deadbeefdeadbeefdeadbeef/files/content",
        headers=same_origin,
        json={"path": "README.md", "content": "x"},
    ).status_code == 403


async def _reply(ctx):
    return {"text": "done"}


async def test_fanout_shared_reservation_and_replay_across_services(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path)
    first = WorkbenchService(tmp_path, builtin_runner=_reply)
    other = WorkbenchService(tmp_path, builtin_runner=_reply)
    desk = first.create_desk(owner_subject="owner", kind="code", title="Queue", repo_root=str(repo))
    pending, release = asyncio.Event(), asyncio.Event()
    original = first.create_session

    async def delayed(**kwargs):
        pending.set()
        await release.wait()
        return await original(**kwargs)

    monkeypatch.setattr(first, "create_session", delayed)
    batch = dict(owner_subject="owner", desk_id=desk.id,
                 tasks=[{"toolId": "builtin", "prompt": f"task {i}"} for i in range(4)])
    task = asyncio.create_task(first.fanout_desk_workers(**batch, request_id="a"))
    try:
        await asyncio.wait_for(pending.wait(), 5)
        with pytest.raises(WorkbenchConflict, match="预留"):
            await other.fanout_desk_workers(**batch, request_id="b")
        with pytest.raises(WorkbenchConflict, match="派发中"):
            await other.fanout_desk_workers(**batch, request_id="a")
        release.set()
        result = await task
        assert len(result["spawned"]) == 4 and not result["failed"]
        assert all(item["state"] == item["session"]["execution_state"] for item in result["spawned"])
        assert len({item["session"]["worktree_path"] for item in result["spawned"]}) == 4
        replay = await other.fanout_desk_workers(**batch, request_id="a")
        assert [i["turnId"] for i in replay["spawned"]] == [i["turnId"] for i in result["spawned"]]
        assert len(first.store.list_sessions("owner", desk.id)) == 4
        assert len([a for a in first.store.list_audit() if a.action == "fanout_spawned"]) == 4
        batch["tasks"][0]["prompt"] = "changed"
        with pytest.raises(WorkbenchConflict, match="其他任务"):
            await other.fanout_desk_workers(**batch, request_id="a")
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await first.shutdown()
        await other.shutdown()


async def test_fanout_rolls_back_preparation_and_reports_partial_dispatch(tmp_path, monkeypatch):
    from src.workflow.workbench_space import service

    repo = _init_repo(tmp_path)
    svc = WorkbenchService(tmp_path, builtin_runner=_reply)
    desk = svc.create_desk(owner_subject="owner", kind="code", title="Batch", repo_root=str(repo))
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "shared").write_text("local")
    (repo / "vorto.yaml").write_text("worktree:\n  sharedDirectories: [node_modules]\n")
    initial = _git(repo, "worktree", "list", "--porcelain")
    bootstrap = service.apply_safe_worktree_bootstrap
    send = svc.send_prompt
    calls: list[str] = []
    prepared = 0

    def flaky_bootstrap(*args, **kwargs):
        nonlocal prepared
        prepared += 1
        if prepared == 2:
            raise OSError("test failure")
        return bootstrap(*args, **kwargs)

    async def flaky_send(**kwargs):
        calls.append(kwargs["text"])
        if len(calls) == 2:
            raise WorkbenchConflict("not accepted")
        return await send(**kwargs)

    monkeypatch.setattr(service, "apply_safe_worktree_bootstrap", flaky_bootstrap)
    monkeypatch.setattr(svc, "send_prompt", flaky_send)
    batch = dict(owner_subject="owner", desk_id=desk.id,
                 tasks=[{"toolId": "builtin", "prompt": f"task {i}"} for i in range(4)])
    try:
        rolled_back = await svc.fanout_desk_workers(**batch, request_id="prep")
        assert not calls and not rolled_back["spawned"]
        assert len(rolled_back["failed"]) == 4 and all(i["retryable"] for i in rolled_back["failed"])
        assert not svc.store.list_sessions("owner", desk.id)
        assert _git(repo, "worktree", "list", "--porcelain") == initial
        assert _git(repo, "branch", "--list", "vorto/wb-*") == ""
        assert (repo / "node_modules" / "shared").read_text() == "local"
        result = await svc.fanout_desk_workers(**batch, request_id="dispatch")
        assert [i["taskIndex"] for i in result["spawned"]] == [0, 2, 3]
        failure, = result["failed"]
        assert failure["taskIndex"] == 1 and failure["retryable"]
        assert len(svc.store.list_sessions("owner", desk.id)) == 3
        assert (await svc.fanout_desk_workers(**batch, request_id="dispatch"))["failed"] == [failure]
        assert len(calls) == 4
        retried = await svc.fanout_desk_workers(
            owner_subject="owner", desk_id=desk.id, tasks=batch["tasks"][1:2], request_id="retry"
        )
        assert len(retried["spawned"]) == 1 and calls == ["task 0", "task 1", "task 2", "task 3", "task 1"]
        assert len([a for a in svc.store.list_audit() if a.action == "fanout_failed"]) == 5
    finally:
        await svc.shutdown()


async def test_fanout_and_quick_editor_never_use_the_main_directory(tmp_path):
    repo = _init_repo(tmp_path)
    svc = WorkbenchService(tmp_path, builtin_runner=_reply)
    desk = svc.create_desk(owner_subject="owner", kind="code", title="Local", repo_root=str(repo))
    general = svc.create_desk(owner_subject="owner", kind="general", title="General")
    try:
        for target in (desk.id, general.id):
            with pytest.raises(WorkbenchSecurityError):
                await svc.fanout_desk_workers(
                    owner_subject="owner", desk_id=target,
                    tasks=[{"toolId": "builtin", "prompt": "test", "createWorktree": False}],
                )
        main = await svc.create_session(owner_subject="owner", desk_id=desk.id, tool_id="builtin", create_worktree=False)
        with pytest.raises(WorkbenchSecurityError):
            await svc.read_session_file("owner", main.id, path="README.md")
        isolated = await svc.create_session(owner_subject="owner", desk_id=desk.id, tool_id="builtin")
        wt = Path(isolated.worktree_path)
        _git(repo, "worktree", "remove", str(wt))
        wt.mkdir()
        with pytest.raises(WorkbenchConflict):
            await svc.write_session_file("owner", isolated.id, path="draft.txt", content="draft")
        assert not (wt / "draft.txt").exists() and not (repo / "draft.txt").exists()
    finally:
        await svc.shutdown()


def test_fanout_http_replay_and_conflict_have_distinct_status(tmp_path, monkeypatch):
    from src.workflow.workbench_space.bridge_mcp import FanoutPending

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VORTOONE_API_TOKEN", raising=False)
    owner = app_views.owner_id(str(tmp_path))
    svc = WorkbenchService(tmp_path, builtin_runner=_reply)
    # 保留真实路由、中间件与工作台生命周期，避免启动绑定到其他用例目录的进程级调度器。
    monkeypatch.setattr("src.web.runtime.runtime_lifespan", nullcontext)
    monkeypatch.setattr(app.state, "workbench_services", {str(tmp_path.resolve()): svc}, raising=False)
    desk = svc.create_desk(owner_subject=owner, title="Replay", kind="code", repo_root=str(_init_repo(tmp_path)))
    url = f"/api/workbench/desks/{desk.id}/fanout"
    payload = {"requestId": "http-1", "tasks": [{"toolId": "builtin", "prompt": "task"}]}

    async def pending(**kwargs):
        raise FanoutPending("pending")

    with TestClient(app) as client:
        with monkeypatch.context() as patch:
            patch.setattr(svc, "fanout_desk_workers", pending)
            assert client.post(url, json=payload).status_code == 425
        first = client.post(url, json=payload)
        assert first.status_code == 200
        replay = client.post(url, json=payload)
        assert replay.json()["spawned"][0]["turnId"] == first.json()["spawned"][0]["turnId"]
        assert len(svc.store.list_sessions(owner, desk.id)) == 1
        payload["tasks"][0]["prompt"] = "conflicting task"
        assert client.post(url, json=payload).status_code == 409


async def test_shutdown_waits_for_pending_preparation_without_dispatch(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path)
    svc = WorkbenchService(tmp_path, builtin_runner=_reply)
    desk = svc.create_desk(owner_subject="owner", kind="code", title="Closing", repo_root=str(repo))
    started, release = asyncio.Event(), asyncio.Event()
    create = svc.create_session

    async def prepare(**kwargs):
        started.set()
        await release.wait()
        return await create(**kwargs)

    monkeypatch.setattr(svc, "create_session", prepare)
    batch = asyncio.create_task(svc.fanout_desk_workers(
        owner_subject="owner", desk_id=desk.id, tasks=[{"toolId": "builtin", "prompt": "task"}],
    ))
    await asyncio.wait_for(started.wait(), timeout=5)
    stop = asyncio.create_task(svc.shutdown())
    await asyncio.sleep(0)
    release.set()
    await stop
    assert (await batch)["spawned"] == []
    assert not svc.store.list_sessions("owner", desk.id)
    assert not _git(repo, "branch", "--list", "vorto/wb-*")
