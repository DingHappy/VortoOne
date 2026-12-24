"""ADR-043 Phase 8（Orca P0 三件套）测试：
1. Worktree 仓库引导（vorto.yaml / orca.yaml + .worktreeinclude + 精确 SHA-256 脚本信任门）
2. 白名单外部 IDE 安全启动器（含 server_hosted 阻断）
3. Worktree GitOps（Status / Commit / 确认门 Push / Create PR 回填 StagingBundle）
4. Fleet 舰队总览看板聚合与 HTTP 权限边界（非所有者 403 与 server_hosted 隔离）
"""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
import os
from pathlib import Path
import time
import stat
import subprocess
import sys
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import pytest

from src.sandbox import policy as sandbox_policy
from src.gateway.app_protocol import make_workbench_frame
from src.web import app_views
from src.web.server import app
from src.workflow.members.accounts import MemberAccounts
from src.workflow.members.registry import MemberRegistry
from src.workflow.workbench_space import (
    WorkbenchConflict,
    WorkbenchSecurityError,
    WorkbenchService,
)
from src.workflow.workbench_space.bootstrap import inspect_repo_bootstrap, launch_external_ide
from src.workflow.workbench_space.gitops import _sanitize_remote_url


pytestmark = pytest.mark.usefixtures("isolated_personal_codex_git")


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return res.stdout.strip()


def _init_repo_with_remote(tmp_path: Path) -> tuple[Path, Path]:
    bare = tmp_path / "remote.git"
    bare.mkdir()
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev")
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    (repo / ".gitignore").write_text(".env.local\n.cache/\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial commit")
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "push", "-u", "origin", "main")
    return repo, bare


def test_orca_yaml_and_worktreeinclude_bootstrap_with_hash_trust_gate(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(sandbox_policy, "shell_enabled", lambda: True)
    monkeypatch.setenv("VORTOONE_SANDBOX", "off")
    repo, _ = _init_repo_with_remote(tmp_path)

    # 准备被 gitignore 的本地文件（.worktreeinclude）与共享目录（.cache）
    (repo / ".env.local").write_text("LOCAL_FLAG=1\n", encoding="utf-8")
    (repo / ".worktreeinclude").write_text(".env.local\n", encoding="utf-8")
    (repo / ".cache").mkdir()
    (repo / ".cache" / "pkg.txt").write_text("cached\n", encoding="utf-8")

    # 写入 Orca 兼容的 orca.yaml（故意混入危险路径测试过滤）
    (repo / "orca.yaml").write_text(
        """
scripts:
  setup: |
    echo BOOTSTRAP_OK > .bootstrap_ran.txt
  archive: |
    echo ARCHIVE_DONE
setupAgentStartupPolicy: wait-for-setup
worktree:
  sharedDirectories:
    - .cache
    - ../escape-outside
    - .git
defaultTabs:
  - title: Agent
  - title: Dev Server
    command: npm run dev
""".strip()
        + "\n",
        encoding="utf-8",
    )

    spec = inspect_repo_bootstrap(repo)
    assert spec.config_file == "orca.yaml"
    assert spec.shared_directories == (".cache",)
    assert ".env.local" in spec.included_files
    assert spec.startup_policy == "wait-for-setup"
    assert len(spec.default_tabs) == 2
    assert len(spec.warnings) >= 2
    assert spec.script_hash

    svc = WorkbenchService(tmp_path / "state")

    async def _run():
        try:
            desk = svc.create_desk(owner_subject="owner", title="Orca Repo", kind="code", repo_root=str(repo))
            sess = await svc.create_session(
                owner_subject="owner", desk_id=desk.id, tool_id="builtin", create_worktree=True
            )
            assert sess.worktree_path is not None
            wt = Path(sess.worktree_path)

            # 1. 非执行安全引导自动生效：.env.local 拷贝 + .cache 软链指向主仓
            assert (wt / ".env.local").read_text(encoding="utf-8").strip() == "LOCAL_FLAG=1"
            assert (wt / ".cache").is_symlink()
            assert (wt / ".cache").resolve() == (repo / ".cache").resolve()
            assert (wt / ".cache" / "pkg.txt").read_text(encoding="utf-8").strip() == "cached"

            # 2. 未信任脚本时 fail-closed 拦截
            boot = await svc.get_desk_bootstrap("owner", desk.id)
            assert boot["trusted"] is False
            with pytest.raises(WorkbenchSecurityError):
                await svc.run_session_bootstrap("owner", sess.id)

            # 3. 传错哈希拒绝授权（防 TOCTOU）
            with pytest.raises(WorkbenchConflict):
                await svc.set_desk_bootstrap_trust(
                    owner_subject="owner",
                    desk_id=desk.id,
                    script_hash="0" * 64,
                    trusted=True,
                    actor_id="owner",
                )

            # 4. 精确哈希授权后可执行 setup 脚本
            trusted_boot = await svc.set_desk_bootstrap_trust(
                owner_subject="owner",
                desk_id=desk.id,
                script_hash=boot["scriptHash"],
                trusted=True,
                actor_id="owner",
            )
            assert trusted_boot["trusted"] is True

            unisolated = await svc.create_session(
                owner_subject="owner", desk_id=desk.id, tool_id="builtin", create_worktree=False
            )
            with pytest.raises(WorkbenchSecurityError):
                await svc.run_session_bootstrap("owner", unisolated.id)
            assert not (repo / ".bootstrap_ran.txt").exists()
            async with svc.subscribe(desk.id) as updates:
                ran = await svc.run_session_bootstrap("owner", sess.id)
                assert make_workbench_frame(**updates.get_nowait()) == {
                    "event": "diff.dirty", "sessionId": sess.id, "deskId": desk.id,
                }
            assert ran["ranScript"] is True
            assert ran["exitCode"] == 0
            assert (wt / ".bootstrap_ran.txt").read_text(encoding="utf-8").strip() == "BOOTSTRAP_OK"

            # 5. 仓库脚本被篡改后，旧信任立即自动失效！
            (repo / "orca.yaml").write_text("scripts:\n  setup: echo TAMPERED\n", encoding="utf-8")
            boot_after = await svc.get_desk_bootstrap("owner", desk.id)
            assert boot_after["trusted"] is False
            with pytest.raises(WorkbenchSecurityError):
                await svc.run_session_bootstrap("owner", sess.id)
        finally:
            await svc.shutdown()

    asyncio.run(_run())


def test_external_ide_launcher_allowlist_and_hosted_fence(tmp_path: Path, monkeypatch):
    with pytest.raises(WorkbenchSecurityError):
        launch_external_ide("evil-shell;rm -rf /", tmp_path)

    fake_popen = MagicMock()
    monkeypatch.setattr("src.workflow.workbench_space.bootstrap._resolve_ide_argv", lambda spec, d: ["/usr/bin/code", d])
    monkeypatch.setattr("src.workflow.workbench_space.bootstrap.subprocess.Popen", fake_popen)

    res = launch_external_ide("vscode", tmp_path)
    assert res["launched"] is True and res["ideId"] == "vscode"
    assert fake_popen.call_count == 1
    assert fake_popen.call_args[0][0] == ["/usr/bin/code", str(tmp_path.resolve())]

    svc = WorkbenchService(tmp_path / "state")

    async def _check_hosted():
        try:
            hosted_desk = svc.create_desk(
                owner_subject="owner", title="Hosted", kind="general", execution_host="server_hosted"
            )
            hosted_sess = await svc.create_session(
                owner_subject="owner", desk_id=hosted_desk.id, tool_id="builtin", create_worktree=False
            )
            with pytest.raises(WorkbenchSecurityError):
                await svc.open_session_in_ide("owner", hosted_sess.id, ide_id="vscode")
        finally:
            await svc.shutdown()

    asyncio.run(_check_hosted())


def test_worktree_gitops_commit_confirmed_push_and_pr_backfill(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(sandbox_policy, "shell_enabled", lambda: True)
    monkeypatch.setenv("VORTOONE_SANDBOX", "off")
    repo, bare = _init_repo_with_remote(tmp_path)

    assert _sanitize_remote_url("https://alice:ghp_secret123@github.com/org/repo.git") == "https://github.com/org/repo.git"
    # 拒绝不安全的 ext:: 与明文 http:// 远端推送协议
    from src.workflow.workbench_space.gitops import push_worktree_branch

    _git(repo, "checkout", "-b", "feat/check-proto")
    _git(repo, "remote", "add", "evil", "ext::sh -c id")
    _git(repo, "remote", "add", "plain", "http://example.com/repo.git")
    with pytest.raises(WorkbenchSecurityError):
        push_worktree_branch(repo, remote="evil")
    with pytest.raises(WorkbenchSecurityError):
        push_worktree_branch(repo, remote="plain")
    _git(repo, "checkout", "main")
    _git(repo, "branch", "-D", "feat/check-proto")
    _git(repo, "remote", "remove", "evil")
    _git(repo, "remote", "remove", "plain")

    # 造一个假 `gh` CLI 测试开 PR 并回填 StagingBundle
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_gh = fake_bin / "gh"
    fake_gh.write_text(
        f"""#!{sys.executable}
import sys
if len(sys.argv) >= 3 and sys.argv[1] == "pr" and sys.argv[2] == "create":
    print("https://github.com/acme/demo/pull/88")
    sys.exit(0)
sys.exit(1)
""",
        encoding="utf-8",
    )
    fake_gh.chmod(fake_gh.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(fake_bin), prepend=os.pathsep)

    svc = WorkbenchService(tmp_path / "state")

    async def _run():
        try:
            desk = svc.create_desk(owner_subject="owner", title="GitOps Desk", kind="code", repo_root=str(repo))
            sess = await svc.create_session(
                owner_subject="owner", desk_id=desk.id, tool_id="builtin", create_worktree=True
            )
            assert sess.worktree_path is not None
            wt = Path(sess.worktree_path)

            # 1. 空改动提交报 409
            with pytest.raises(WorkbenchConflict):
                await svc.git_commit_session("owner", sess.id, message="empty")

            # 2. 修改文件并提交；路径穿越一律拦截
            (wt / "feature.py").write_text("def hello():\n    return 'orca'\n", encoding="utf-8")
            with pytest.raises(WorkbenchSecurityError):
                await svc.git_commit_session("owner", sess.id, message="bad", paths=["../escape.py"])

            st_before = await svc.git_status_session("owner", sess.id, include_pr=False)
            assert st_before["dirty"] is True
            assert "feature.py" in st_before["untrackedFiles"]
            assert st_before["protectedBranch"] is False

            async with svc.subscribe(desk.id) as updates:
                committed = await svc.git_commit_session(
                    "owner", sess.id, message="feat: add orca hello", expected_paths=["feature.py"]
                )
                assert make_workbench_frame(**updates.get_nowait())["deskId"] == desk.id
            assert committed["committedCount"] == 1
            assert committed["branch"] == sess.worktree_branch
            # 主工作区绝不被污染
            assert not (repo / "feature.py").exists()

            # 3. 未显式 confirmed=True 时 git_push 确认门必须拦截（409）
            with pytest.raises(WorkbenchConflict):
                await svc.git_push_session("owner", sess.id, confirmed=False)

            approval = dict(expected_branch=committed["branch"], expected_head=committed["headCommit"],
                            expected_remote_url=st_before["remoteUrl"])
            with pytest.raises(WorkbenchConflict):
                await svc.git_push_session("owner", sess.id, confirmed=True)
            pushed = await svc.git_push_session("owner", sess.id, confirmed=True, **approval)
            assert pushed["remote"] == "origin"
            # 核实裸仓库确实收到了新分支
            remote_refs = subprocess.run(
                ["git", "--git-dir", str(bare), "branch", "--list"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            assert sess.worktree_branch in remote_refs

            # 4. 创建 StagingBundle，再经由确认门开 PR 并自动回填 pushed_pr + PR URL
            bundle = await svc.create_staging_bundle(
                owner_subject="owner",
                desk_id=desk.id,
                source_session_id=sess.id,
                summary="Ready for review",
            )
            with pytest.raises(WorkbenchConflict):
                await svc.git_create_pr_session("owner", sess.id, title="feat: orca hello", confirmed=False)

            other_desk = svc.create_desk(owner_subject="owner", title="Other", kind="general")
            unrelated = svc.store.create_staging_bundle(owner_subject="owner", desk_id=other_desk.id)
            with pytest.raises(WorkbenchConflict, match="交付包"):
                await svc.git_create_pr_session(
                    "owner", sess.id, title="wrong bundle", staging_bundle_id=unrelated.id, confirmed=True, **approval
                )
            assert svc.store.get_staging_bundle("owner", unrelated.id).push_state == "draft"
            pr = await svc.git_create_pr_session(
                owner_subject="owner",
                session_id=sess.id,
                title="feat: orca hello",
                body="Includes unit tests",
                staging_bundle_id=bundle.id,
                confirmed=True,
                **approval,
            )
            assert pr["url"] == "https://github.com/acme/demo/pull/88"
            assert pr["number"] == 88
            assert pr["bundle"]["push_state"] == "pushed_pr"
            assert pr["bundle"]["pushed_ref"] == "https://github.com/acme/demo/pull/88"
        finally:
            await svc.shutdown()

    asyncio.run(_run())


def test_fleet_overview_sorting_and_http_member_isolation(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sandbox_policy, "shell_enabled", lambda: True)
    monkeypatch.setenv("VORTOONE_SANDBOX", "off")
    if hasattr(app.state, "workbench_services"):
        app.state.workbench_services.clear()

    repo, _ = _init_repo_with_remote(tmp_path)
    svc = WorkbenchService(tmp_path)

    async def _seed():
        try:
            desk = svc.create_desk(owner_subject="owner", title="Fleet Repo", kind="code", repo_root=str(repo))
            s_idle = await svc.create_session(owner_subject="owner", desk_id=desk.id, tool_id="builtin", create_worktree=False)
            s_att = await svc.create_session(owner_subject="owner", desk_id=desk.id, tool_id="builtin", create_worktree=False)
            s_rev = await svc.create_session(owner_subject="owner", desk_id=desk.id, tool_id="builtin", create_worktree=True)

            svc.store.update_session("owner", s_att.id, execution_state="quota_limited", usage={"input_tokens": 500, "output_tokens": 120, "cost_usd": 0.02})
            svc.store.append_event(
                owner_subject="owner",
                session_id=s_att.id,
                event_type="quota",
                payload={"message": "Rate limit reached sk-proj-1234567890abcdef123456"},
            )
            svc.store.update_session("owner", s_rev.id, execution_state="finished", native_session_id="nat-1", usage={"input_tokens": 300, "output_tokens": 80, "cost_usd": 0.01})
            svc.store.create_annotation(
                owner_subject="owner",
                session_id=s_rev.id,
                file_path="app.py",
                side="new",
                start_line=1,
                end_line=2,
                line_snippet="pass",
                comment="Fix edge case",
            )

            fleet = await svc.get_fleet_overview("owner")
            assert fleet["summary"]["attentionCount"] == 1
            assert fleet["summary"]["reviewCount"] == 1
            assert fleet["summary"]["idleCount"] == 1
            assert fleet["summary"]["totalInputTokens"] == 800
            assert fleet["summary"]["totalOutputTokens"] == 200
            assert fleet["summary"]["totalCostUsd"] == pytest.approx(0.03)
            # 按优先级排序：attention -> review -> idle
            assert [c["sessionId"] for c in fleet["sessions"]] == [s_att.id, s_rev.id, s_idle.id]
            # 摘要经 DLP 脱敏
            assert "sk-proj-" not in fleet["sessions"][0]["latestSnippet"]
            assert "[REDACTED_API_KEY]" in fleet["sessions"][0]["latestSnippet"]
        finally:
            await svc.shutdown()

    asyncio.run(_seed())

    # HTTP 层测试：所有者可访问 Fleet + IDEs；非所有者成员只能看到 server_hosted 且本机操作一律 403
    from src.web import member_auth

    monkeypatch.setenv("VORTOONE_API_TOKEN", "owner-token-phase8")
    owner_headers = {"Authorization": "Bearer owner-token-phase8"}
    client = TestClient(app)
    r_fleet = client.get("/api/workbench/fleet", headers=owner_headers)
    assert r_fleet.status_code == 200
    assert "summary" in r_fleet.json()

    r_ides = client.get("/api/workbench/ides", headers=owner_headers)
    assert r_ides.status_code == 200
    assert any(item["id"] == "antigravity" for item in r_ides.json()["ides"])

    # 注册一名普通成员并签发真实成员会话 Cookie
    accs = MemberAccounts(str(tmp_path))
    reg = MemberRegistry(str(tmp_path))
    aid = accs.create_external_only("bob@corp.example", "Bob", "https://sso.corp.example", "sub-bob")
    mid = reg.provision_external_member(
        name="Bob", email="bob@corp.example", account=aid, issuer="https://sso.corp.example"
    )
    accs.bind_member(aid, mid)
    tok = accs.open_external_session(aid, "https://sso.corp.example", "sub-bob")

    m_client = TestClient(app)
    m_client.cookies.set(member_auth.MEMBER_COOKIE, tok)
    same_origin = {"Origin": "http://testserver"}
    assert m_client.get("/api/workbench/ides", headers=same_origin).json()["ides"] == []
    assert m_client.get("/api/workbench/fleet", headers=same_origin).status_code == 200
    assert m_client.post("/api/workbench/sessions/ts_deadbeefdeadbeefdeadbeef/open-ide", headers=same_origin, json={"ideId": "vscode"}).status_code == 403
    assert m_client.post("/api/workbench/sessions/ts_deadbeefdeadbeefdeadbeef/git/commit", headers=same_origin, json={"message": "x"}).status_code == 403
    assert m_client.post("/api/workbench/sessions/ts_deadbeefdeadbeefdeadbeef/git/push", headers=same_origin, json={"confirmed": True}).status_code == 403
    assert m_client.post("/api/workbench/sessions/ts_deadbeefdeadbeefdeadbeef/git/pr", headers=same_origin, json={"title": "x", "confirmed": True}).status_code == 403
    assert m_client.post("/api/workbench/desks/dk_deadbeefdeadbeefdeadbeef/bootstrap/trust", headers=same_origin, json={"scriptHash": "a", "trusted": True}).status_code == 403


async def test_git_preserves_bootstrap_exclusions_after_handover_and_restart(tmp_path):
    repo, _ = _init_repo_with_remote(tmp_path)
    (repo / ".gitignore").write_text("node_modules/\n")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-m", "ignore dependencies")
    (repo / ".gitignore").write_text("node_modules/\n.env.local\n")
    (repo / ".env.local").write_text("LOCAL_ONLY=1\n")
    (repo / ".worktreeinclude").write_text(".env.local\n")
    (repo / "node_modules").mkdir()
    (repo / "vorto.yaml").write_text("worktree:\n  sharedDirectories: [node_modules]\n")
    svc = WorkbenchService(tmp_path / "state")
    desk = svc.create_desk(owner_subject="owner", title="Local", kind="code", repo_root=str(repo))
    session = await svc.create_session(owner_subject="owner", desk_id=desk.id, tool_id="builtin")
    successor = await svc.handover_session(owner_subject="owner", session_id=session.id, target_tool_id="builtin")
    await svc.delete_session("owner", session.id)
    await svc.shutdown()
    svc = WorkbenchService(tmp_path / "state")
    wt = Path(successor.worktree_path)
    assert (wt / "node_modules").is_symlink() and (wt / ".env.local").is_file()
    (repo / "vorto.yaml").write_text("{}\n")
    (repo / ".worktreeinclude").write_text("")
    (wt / "draft.txt").write_text("tracked change")
    status = await svc.git_status_session("owner", successor.id, include_pr=False)
    assert set(status["excludedPaths"]) == {".env.local", "node_modules"}
    assert status["untrackedFiles"] == ["draft.txt"]
    result = await svc.git_commit_session("owner", successor.id, message="only code", expected_paths=["draft.txt"])
    assert result["committedFiles"] == ["draft.txt"]
    assert _git(wt, "diff", "--name-only", "HEAD~1", "HEAD") == "draft.txt"
    assert (wt / ".env.local").read_text() == "LOCAL_ONLY=1\n"
    assert (wt / "node_modules").is_symlink()
    await svc.shutdown()


async def test_git_rejects_missing_or_moved_managed_worktree(tmp_path):
    repo, _ = _init_repo_with_remote(tmp_path)
    _git(repo, "switch", "-c", "feature")
    original = _git(repo, "rev-parse", "HEAD")
    svc = WorkbenchService(tmp_path / "state")
    desk = svc.create_desk(owner_subject="owner", title="Code", kind="code", repo_root=str(repo))
    session = await svc.create_session(owner_subject="owner", desk_id=desk.id, tool_id="builtin")
    wt = Path(session.worktree_path)
    _git(wt, "switch", "-c", "unrelated")
    with pytest.raises(WorkbenchConflict):
        await svc.git_commit_session("owner", session.id, message="wrong branch")
    _git(repo, "worktree", "remove", str(wt))
    wt.mkdir()
    (repo / "main-draft").write_text("leave me alone")
    with pytest.raises(WorkbenchConflict):
        await svc.git_commit_session("owner", session.id, message="wrong repo")
    assert _git(repo, "rev-parse", "HEAD") == original
    assert _git(repo, "diff", "--cached", "--name-only") == ""
    await svc.shutdown()


def test_worktree_updates_and_next_turn_share_one_socket(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("VORTOONE_API_TOKEN", raising=False)
    monkeypatch.setattr(sandbox_policy, "shell_enabled", lambda: True)
    monkeypatch.setenv("VORTOONE_SANDBOX", "off")
    owner = app_views.owner_id(str(tmp_path))
    repo, _ = _init_repo_with_remote(tmp_path)

    async def reply(ctx):
        return {"text": "done"}

    svc = WorkbenchService(tmp_path, builtin_runner=reply)
    # 保留真实路由、中间件与工作台生命周期，避免启动绑定到其他用例目录的进程级调度器。
    monkeypatch.setattr("src.web.runtime.runtime_lifespan", nullcontext)
    monkeypatch.setattr(app.state, "workbench_services", {str(tmp_path.resolve()): svc}, raising=False)
    desk = svc.create_desk(owner_subject=owner, title="Stream", kind="code", repo_root=str(repo))
    session = asyncio.run(svc.create_session(owner_subject=owner, desk_id=desk.id, tool_id="builtin"))
    base = f"/api/workbench/sessions/{session.id}"
    subscribe = {"op": "subscribe", "deskId": desk.id}
    try:
        with TestClient(app) as client, client.websocket_connect("/ws/workbench") as ws:
            ws.send_json(subscribe)
            assert ws.receive_json()["event"] == "subscribed"
            assert client.post(f"{base}/bootstrap/run").status_code == 200
            assert client.put(
                f"{base}/files/content", json={"path": "test.txt", "content": "draft"}
            ).status_code == 200
            payload = {"message": "update"}
            assert client.post(f"{base}/git/commit", json=payload).status_code == 409
            payload["expectedPaths"] = ["test.txt"]
            assert client.post(f"{base}/git/commit", json=payload).status_code == 200
            ws.send_json({"op": "session.prompt", "sessionId": session.id, "text": "hello"})
            frames = []
            deadline = time.monotonic() + 5
            while not any(frame.get("state") == "finished" for frame in frames):
                assert time.monotonic() < deadline, frames
                ws.send_json(subscribe)
                while True:
                    frame = ws.receive_json()
                    if frame["event"] == "subscribed":
                        break
                    assert frame["event"] != "error", frame
                    frames.append(frame)
                time.sleep(0.005)
            updates = [f for f in frames if f["event"] == "diff.dirty" and "changedFiles" not in f]
            assert updates == [{"event": "diff.dirty", "deskId": desk.id, "sessionId": session.id}] * 3
    finally:
        asyncio.run(svc.shutdown())
