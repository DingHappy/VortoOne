"""受管 Worktree 池隔离、路径穿越防护与安全清理测试。"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess

import pytest

from src.workflow.workbench_space import (
    BRANCH_PREFIX,
    WorkbenchConflict,
    WorkbenchError,
    WorkbenchSecurityError,
    WorkbenchService,
    create_managed_worktree,
    list_managed_worktrees,
    remove_managed_worktree,
    resolve_git_repo_root,
    resolve_within_worktree,
    worktree_status,
)


pytestmark = pytest.mark.usefixtures("isolated_personal_codex_git")


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main", str(path)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "dev@example.test"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Dev"], check=True)
    (path / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "app.py"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-m", "init"], check=True, capture_output=True)
    return path


def test_parallel_managed_worktrees_stay_isolated_and_leave_main_untouched(tmp_path):
    repo = _init_repo(tmp_path / "repo")

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(create_managed_worktree, repo, session_hint="claude")
        f2 = pool.submit(create_managed_worktree, repo, session_hint="codex")
        wt1, wt2 = f1.result(), f2.result()

    assert wt1.worktree_path != wt2.worktree_path
    assert wt1.branch_name.startswith(BRANCH_PREFIX)
    assert wt2.branch_name.startswith(BRANCH_PREFIX)
    assert wt1.branch_name != wt2.branch_name

    # 两个工作树各自改同一文件，互不踩踏，主工作区保持干净
    (Path(wt1.worktree_path) / "app.py").write_text("def add(a, b):\n    return a + b + 1\n", encoding="utf-8")
    (Path(wt2.worktree_path) / "app.py").write_text("def add(a, b):\n    return a + b + 2\n", encoding="utf-8")
    (Path(wt2.worktree_path) / "notes.txt").write_text("draft\n", encoding="utf-8")

    assert "return a + b\n" in (repo / "app.py").read_text(encoding="utf-8")
    assert worktree_status(repo)["dirty"] is False
    st2 = worktree_status(wt2.worktree_path)
    assert st2["dirty"] is True and st2["unstaged"] == 1 and st2["untracked"] == 1

    listed = list_managed_worktrees(repo)
    assert {item["worktree_id"] for item in listed} == {wt1.worktree_id, wt2.worktree_id}

    with pytest.raises(WorkbenchConflict):
        remove_managed_worktree(repo, wt1.worktree_path, delete_branch=True)
    assert (Path(wt1.worktree_path) / "app.py").exists()
    remove_managed_worktree(repo, wt1.worktree_path, delete_branch=True, discard_changes=True)
    assert not Path(wt1.worktree_path).exists()
    branches = subprocess.run(
        ["git", "-C", str(repo), "branch", "--list", wt1.branch_name],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert branches == ""


def test_resolve_within_worktree_blocks_traversal_metadata_and_symlink_escape(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    wt = create_managed_worktree(repo, session_hint="sec")
    wt_dir = Path(wt.worktree_path)

    ok_path = resolve_within_worktree(wt_dir, "app.py")
    assert ok_path == (wt_dir / "app.py").resolve()

    for bad in ("", " ", "../outside.txt", "/etc/passwd", ".git/config", ".vortoone/x", "a\x00b"):
        with pytest.raises(WorkbenchSecurityError):
            resolve_within_worktree(wt_dir, bad)

    outside = tmp_path / "secret.txt"
    outside.write_text("top-secret", encoding="utf-8")
    escape_link = wt_dir / "leak.txt"
    escape_link.symlink_to(outside)
    with pytest.raises(WorkbenchSecurityError):
        resolve_within_worktree(wt_dir, "leak.txt")


def test_remove_refuses_main_repo_and_external_helpers_rejected(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    with pytest.raises(WorkbenchSecurityError):
        remove_managed_worktree(repo, repo)
    other = tmp_path / "unrelated"
    other.mkdir()
    with pytest.raises(WorkbenchSecurityError):
        remove_managed_worktree(repo, other)

    wt = create_managed_worktree(repo, session_hint="branchcheck")
    with pytest.raises(WorkbenchSecurityError):
        remove_managed_worktree(repo, wt.worktree_path, delete_branch=True, branch_name="main")

    # 配置恶意外部 diff 助手时拒绝接入仓库
    subprocess.run(["git", "-C", str(repo), "config", "diff.external", "/bin/echo"], check=True)
    with pytest.raises(ValueError, match="外部 Git 助手"):
        resolve_git_repo_root(repo)

    with pytest.raises(WorkbenchError):
        resolve_git_repo_root(tmp_path / "not-a-repo")


def test_delete_desk_preflights_all_worktrees_before_removing_any(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    svc = WorkbenchService(tmp_path)
    desk = svc.create_desk(owner_subject="owner", title="Code", kind="code", repo_root=str(repo))
    sessions = [
        asyncio.run(svc.create_session(owner_subject="owner", desk_id=desk.id, tool_id="builtin"))
        for _ in range(2)
    ]
    paths = [Path(session.worktree_path) for session in sessions]
    draft = paths[1] / "notes.txt"
    draft.write_text("draft")
    with pytest.raises(WorkbenchConflict, match="未跟踪"):
        asyncio.run(svc.delete_desk("owner", desk.id, force=True))
    assert len(svc.store.list_sessions("owner", desk.id)) == 2
    assert all(path.is_dir() for path in paths)
    assert draft.read_text() == "draft"
    asyncio.run(svc.delete_desk("owner", desk.id, cleanup_worktrees=False))
    assert not svc.list_desks("owner")
    assert all(path.is_dir() for path in paths)


async def test_prune_only_owns_released_directories_across_restarts(tmp_path):
    repo = _init_repo(tmp_path / "repo")
    a = WorkbenchService(tmp_path / "a")
    b = WorkbenchService(tmp_path / "b")

    async def create(svc, owner):
        desk = svc.create_desk(owner_subject=owner, title="Code", kind="code", repo_root=str(repo))
        return await svc.create_session(owner_subject=owner, desk_id=desk.id, tool_id="builtin")

    own = await create(a, "owner")
    foreign = await create(b, "owner")
    other = await create(a, "other")
    unknown = create_managed_worktree(repo, session_hint="unknown")
    await a.delete_session("other", other.id)
    successor = await a.handover_session(owner_subject="owner", session_id=own.id, target_tool_id="builtin")
    await a.delete_session("owner", own.id)
    listed = await a.list_desk_worktrees("owner", own.desk_id)
    assert [item["worktree_path"] for item in listed] == [own.worktree_path]
    assert not listed[0]["orphaned"]

    await a.delete_session("owner", successor.id, cleanup_worktree=False)
    await a.shutdown()
    a = WorkbenchService(tmp_path / "a")
    result = await a.prune_orphan_worktrees("owner", own.desk_id, delete_branches=True)
    assert result["removed"] == [Path(own.worktree_path).name]
    assert not Path(own.worktree_path).exists()
    assert all(Path(w.worktree_path).is_dir() for w in (other, foreign, unknown))
    assert not await a.list_desk_worktrees("owner", own.desk_id)


async def test_prune_rechecks_references_and_branch_after_listing(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path / "repo")
    svc = WorkbenchService(tmp_path)
    desk = svc.create_desk(owner_subject="owner", title="Code", kind="code", repo_root=str(repo))
    session = await svc.create_session(owner_subject="owner", desk_id=desk.id, tool_id="builtin")
    path = Path(session.worktree_path)
    await svc.delete_session("owner", session.id)
    stale = await svc.list_desk_worktrees("owner", desk.id)
    assert stale[0]["orphaned"]

    async def stale_list(*args):
        return stale

    monkeypatch.setattr(svc, "list_desk_worktrees", stale_list)
    attached = svc.store.create_session(
        owner_subject="owner", desk_id=desk.id, tool_id="builtin", tool_kind="agent_cli",
        title="restored", worktree_path=str(path), worktree_branch=session.worktree_branch,
    )
    assert not (await svc.prune_orphan_worktrees("owner", desk.id, force=True))["removed"]
    assert path.is_dir()
    await svc.delete_session("owner", attached.id)
    subprocess.run(["git", "-C", str(path), "switch", "-c", "vorto/wb-different"], check=True)
    assert not (await svc.prune_orphan_worktrees("owner", desk.id, force=True))["removed"]
    assert path.is_dir()
