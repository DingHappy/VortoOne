"""GitOps 文件范围和确认快照。仅使用本地临时工作树、裸仓及模拟 gh。"""

from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

from src.workflow.workbench_space import gitops
from src.workflow.workbench_space.models import WorkbenchConflict, WorkbenchSecurityError


def _git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args], capture_output=True, check=True, text=True
    ).stdout.strip()


@pytest.fixture
def trees(tmp_path, isolated_personal_codex_git):
    repo = tmp_path / "project"
    repo.mkdir()
    _git(repo, "init", "-b", "feature")
    _git(repo, "config", "user.email", "dev@example.test")
    _git(repo, "config", "user.name", "Demo")
    (repo / "a.txt").write_text("original")
    (repo / "b.txt").write_text("original")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    wt = repo / ".vortoone" / "worktrees" / "wb-abc"
    _git(repo, "worktree", "add", "-b", "vorto/wb-abc", str(wt))
    return repo, wt


def _changes(wt):
    return set(_git(wt, "diff", "--name-only", "--no-renames", "HEAD~", "HEAD").splitlines())


def test_no_writes_to_parent_repo_when_linked_tree_metadata_is_missing(trees):
    repo, _ = trees
    stale = repo / ".vortoone" / "worktrees" / "wb-stale"
    stale.mkdir()
    head = _git(repo, "rev-parse", "HEAD")
    (repo / "a.txt").write_text("private")
    for target in (repo, stale):
        with pytest.raises(WorkbenchSecurityError):
            gitops.commit_worktree_changes(target, message="stop")
        with pytest.raises(WorkbenchSecurityError):
            gitops.push_worktree_branch(target)
        with pytest.raises(WorkbenchSecurityError):
            gitops.create_worktree_pr(target, title="stop")
    assert _git(repo, "rev-parse", "HEAD") == head
    assert not _git(repo, "diff", "--cached")


def test_bootstrap_material_excluded_from_preview_commit_and_existing_index_preserved(trees):
    repo, wt = trees
    shared = repo / "node_modules"
    shared.mkdir()
    (wt / "node_modules").symlink_to(shared, target_is_directory=True)
    (wt / ".env.local").write_text("LOCAL=staged")
    _git(wt, "add", ".env.local")
    (wt / ".env.local").write_text("LOCAL=unstaged")
    excluded = [".env.local", "node_modules"]
    status = gitops.inspect_worktree_git(wt, excluded_paths=excluded, include_pr=False)
    assert status["excludedPaths"] == excluded and not status["dirty"]
    (wt / "a.txt").write_text("change")
    result = gitops.commit_worktree_changes(
        wt, message="ship", expected_paths=["a.txt"], excluded_paths=excluded,
    )
    assert result["committedFiles"] == ["a.txt"]
    assert _changes(wt) == {"a.txt"}
    assert _git(wt, "show", ":.env.local") == "LOCAL=staged"
    assert (wt / ".env.local").read_text() == "LOCAL=unstaged"
    assert _git(wt, "diff", "--cached", "--name-only") == ".env.local"


@pytest.mark.parametrize("filename", ["*.txt", ":(glob)*.txt", "带空格 的文件.txt"])
def test_explicit_paths_are_literal_and_do_not_include_other_staged_files(trees, filename):
    _, wt = trees
    (wt / filename).write_text("literal")
    (wt / "a.txt").write_text("staged")
    _git(wt, "add", "a.txt")
    (wt / "a.txt").write_text("unstaged")
    (wt / "b.txt").write_text("unrelated")
    result = gitops.commit_worktree_changes(
        wt, message="only selected", paths=[filename], stage_all=False, expected_paths=[filename],
    )
    assert result["committedFiles"] == [filename]
    assert _git(wt, "show", f"HEAD:{filename}") == "literal"
    assert _git(wt, "show", "HEAD:a.txt") == _git(wt, "show", "HEAD:b.txt") == "original"
    assert _git(wt, "show", ":a.txt") == "staged"
    assert (wt / "a.txt").read_text() == "unstaged"


def test_staged_only_uses_index_version_and_preserves_excluded_staged_files(trees):
    _, wt = trees
    (wt / "a.txt").write_text("selected")
    (wt / "b.txt").write_text("excluded")
    _git(wt, "add", "a.txt", "b.txt")
    (wt / "a.txt").write_text("later")
    gitops.commit_worktree_changes(
        wt, message="staged", stage_all=False, expected_paths=["a.txt"], excluded_paths=["b.txt"],
    )
    assert _changes(wt) == {"a.txt"}
    assert _git(wt, "show", "HEAD:a.txt") == "selected"
    assert _git(wt, "diff", "--cached", "--name-only") == "b.txt"
    assert (wt / "a.txt").read_text() == "later"


def test_changed_preview_or_failed_commit_does_not_change_staging(trees, monkeypatch):
    _, wt = trees
    (wt / "a.txt").write_text("staged")
    _git(wt, "add", "a.txt")
    (wt / "a.txt").write_text("unstaged")
    before = _git(wt, "rev-parse", "HEAD")
    (wt / "b.txt").write_text("unexpected")
    with pytest.raises(WorkbenchConflict):
        gitops.commit_worktree_changes(wt, message="drift", expected_paths=["a.txt"])
    original = gitops._isolated_git

    def reject_commit(worktree, *args, **kwargs):
        if args[0] == "commit":
            return subprocess.CompletedProcess(args, 1)
        return original(worktree, *args, **kwargs)

    monkeypatch.setattr(gitops, "_isolated_git", reject_commit)
    with pytest.raises(gitops.WorkbenchError):
        gitops.commit_worktree_changes(wt, message="fail", expected_paths=["a.txt", "b.txt"])
    assert _git(wt, "rev-parse", "HEAD") == before
    assert _git(wt, "diff", "--cached", "--name-only") == "a.txt"
    assert _git(wt, "show", ":a.txt") == "staged"
    assert not Path(_git(wt, "rev-parse", "--absolute-git-dir"), "index.lock").exists()


def test_rename_preview_and_staged_deletions_cover_both_sides(trees):
    _, wt = trees
    _git(wt, "mv", "a.txt", "renamed.txt")
    preview = gitops.inspect_worktree_git(wt, include_pr=False)
    assert set(preview["stagedFiles"]) == {"a.txt", "renamed.txt"}
    gitops.commit_worktree_changes(wt, message="rename", expected_paths=preview["stagedFiles"])
    assert _changes(wt) == {"a.txt", "renamed.txt"}


@pytest.fixture
def destination(trees, tmp_path):
    repo, wt = trees
    bare = tmp_path / "remote.git"
    _git(tmp_path, "init", "--bare", str(bare))
    _git(repo, "remote", "add", "origin", str(tmp_path / "fetch.git"))
    _git(repo, "remote", "set-url", "--push", "origin", str(bare))
    view = gitops.inspect_worktree_git(wt, include_pr=False)
    assert view["remoteUrl"] == str(bare)
    expected = dict(
        expected_branch=view["branch"], expected_head=view["headCommit"],
        expected_remote_url=view["remoteUrl"],
    )
    return wt, bare, expected


@pytest.mark.parametrize("field", ["expected_branch", "expected_head", "expected_remote_url"])
def test_confirmed_target_must_match_for_both_push_and_pr(destination, field):
    wt, bare, expected = destination
    expected[field] = "stale"
    with pytest.raises(WorkbenchConflict):
        gitops.push_worktree_branch(wt, **expected)
    with pytest.raises(WorkbenchConflict):
        gitops.create_worktree_pr(wt, title="not sent", **expected)
    assert not _git(bare, "branch", "--list")


def test_push_uses_confirmed_sha_even_if_head_advances_before_command(destination, monkeypatch):
    wt, bare, expected = destination
    original = gitops._isolated_git

    def move_head(worktree, *args, **kwargs):
        if args[0] == "push":
            _git(wt, "commit", "--allow-empty", "-m", "not reviewed")
        return original(worktree, *args, **kwargs)

    monkeypatch.setattr(gitops, "_isolated_git", move_head)
    gitops.push_worktree_branch(wt, **expected)
    assert _git(bare, "rev-parse", expected["expected_branch"]) == expected["expected_head"]
    assert _git(wt, "rev-parse", "HEAD") != expected["expected_head"]
    assert _git(wt, "rev-parse", "@{u}") == expected["expected_head"]


def test_push_uses_confirmed_destination_even_if_remote_alias_changes(destination, monkeypatch):
    wt, bare, expected = destination
    other = bare.parent / "other.git"
    _git(bare.parent, "init", "--bare", str(other))
    original = gitops._isolated_git

    def move_alias(worktree, *args, **kwargs):
        if args[0] == "push":
            _git(wt, "remote", "set-url", "--push", "origin", str(other))
        return original(worktree, *args, **kwargs)

    monkeypatch.setattr(gitops, "_isolated_git", move_alias)
    gitops.push_worktree_branch(wt, **expected)
    assert _git(bare, "rev-parse", expected["expected_branch"]) == expected["expected_head"]
    assert not _git(other, "branch", "--list")


def test_pr_requires_matching_remote_commit(destination, monkeypatch):
    wt, _, expected = destination
    monkeypatch.setattr(gitops.shutil, "which", lambda _: "/mock/gh")
    with pytest.raises(WorkbenchConflict, match="远端分支"):
        gitops.create_worktree_pr(wt, title="not pushed", **expected)
    gitops.push_worktree_branch(wt, **expected)
    _git(wt, "commit", "--allow-empty", "-m", "local only")
    expected["expected_head"] = _git(wt, "rev-parse", "HEAD")
    with pytest.raises(WorkbenchConflict, match="远端分支"):
        gitops.create_worktree_pr(wt, title="not pushed", **expected)


def test_multiple_destinations_fail_closed(destination):
    wt, bare, expected = destination
    _git(wt, "remote", "set-url", "--add", "--push", "origin", str(bare.parent / "extra.git"))
    with pytest.raises(WorkbenchConflict):
        gitops.push_worktree_branch(wt, **expected)
    assert not _git(bare, "branch", "--list")


def test_credentials_not_returned_and_gh_repo_matches_push_target(destination, monkeypatch):
    wt, _, expected = destination
    private_url = "https://user:secret@github.example.test/team/project.git?auth=private"
    _git(wt, "remote", "set-url", "--push", "origin", private_url)
    expected["expected_remote_url"] = "https://github.example.test/team/project.git"
    assert gitops.inspect_worktree_git(wt, include_pr=False)["remoteUrl"] == expected["expected_remote_url"]
    original = subprocess.run
    monkeypatch.setenv("GH_REPO", "other/project")
    monkeypatch.setenv("VORTOONE_API_TOKEN", "private")
    monkeypatch.setattr(gitops.shutil, "which", lambda _: "/mock/gh")

    def fake_gh(cmd, **kwargs):
        if "ls-remote" in cmd:
            assert "secret" not in repr(cmd)
            assert private_url in kwargs["env"].values()
            ref = f"{expected['expected_head']}\trefs/heads/{expected['expected_branch']}\n"
            return subprocess.CompletedProcess(cmd, 0, stdout=ref.encode())
        if cmd[0] == "/mock/gh":
            assert cmd[cmd.index("--repo") + 1] == "github.example.test/team/project"
            assert "secret" not in repr(cmd)
            assert "GH_REPO" not in kwargs["env"]
            assert "VORTOONE_API_TOKEN" not in kwargs["env"]
            return subprocess.CompletedProcess(cmd, 0, stdout="https://github.example.test/team/project/pull/4")
        assert "push" not in cmd
        return original(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_gh)
    out = gitops.create_worktree_pr(wt, title="review", **expected)
    assert out["number"] == 4
