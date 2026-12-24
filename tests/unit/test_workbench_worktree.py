"""受管 Worktree 池隔离、路径穿越防护与安全清理测试。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess

import pytest

from src.workflow.workbench_space import (
    BRANCH_PREFIX,
    WorkbenchError,
    WorkbenchSecurityError,
    create_managed_worktree,
    list_managed_worktrees,
    remove_managed_worktree,
    resolve_git_repo_root,
    resolve_within_worktree,
    worktree_status,
)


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

    remove_managed_worktree(repo, wt1.worktree_path, delete_branch=True)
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
