"""Quick editor concurrency tests using only local, disposable Git worktrees."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import threading

import pytest

from src.workflow.workbench_space import worktree_files as files
from src.workflow.workbench_space.gitops import commit_worktree_changes, inspect_worktree_git
from src.workflow.workbench_space.models import WorkbenchConflict, WorkbenchError, WorkbenchSecurityError


def _git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def wt(tmp_path, isolated_personal_codex_git):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.test")
    (repo / "src").mkdir()
    (repo / "src" / "run").write_text("original")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    worktree = tmp_path / "wt"
    _git(repo, "worktree", "add", "-b", "vorto/wb-demo", str(worktree))
    return worktree


def _version(wt):
    return files.read_worktree_file(wt, "src/run")["sha256"]


@pytest.mark.parametrize("create", [True, False])
def test_same_version_concurrent_saves_have_one_winner(wt, create):
    path = "src/new" if create else "src/run"
    expected = None if create else _version(wt)
    ready = threading.Barrier(4)

    def attempt(i):
        ready.wait(timeout=5)
        try:
            files.write_worktree_file(wt, path, content=str(i), expected_sha256=expected)
            return str(i)
        except WorkbenchConflict:
            return None

    with ThreadPoolExecutor(max_workers=4) as workers:
        results = list(workers.map(attempt, range(4)))
    assert [s for s in results if s is not None] == [(wt / path).read_text()]
    assert not list(wt.rglob(".vortoone-save-*"))


def test_existing_requires_version_and_deleted_file_is_not_recreated(wt):
    for sha in (None, "", "stale"):
        with pytest.raises(WorkbenchConflict):
            files.write_worktree_file(wt, "src/run", content="mine", expected_sha256=sha)
    assert (wt / "src/run").read_text() == "original"
    before = _version(wt)
    (wt / "src/run").unlink()
    with pytest.raises(WorkbenchConflict):
        files.write_worktree_file(wt, "src/run", content="mine", expected_sha256=before)
    assert not (wt / "src/run").exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
@pytest.mark.parametrize("mode", [0o600, 0o751])
def test_saved_file_keeps_permissions_and_uses_unique_sibling_files(wt, mode, monkeypatch):
    target = wt / "src/run"
    target.chmod(mode)
    seen = []
    sync = os.fsync

    def capture(fd):
        seen.extend(target.parent.glob(".vortoone-save-*.tmp"))
        sync(fd)

    monkeypatch.setattr(os, "fsync", capture)
    for text in ("first", "second"):
        result = files.write_worktree_file(wt, "src/run", content=text, expected_sha256=_version(wt))
        assert result["sha256"] == hashlib.sha256(text.encode()).hexdigest()
        assert stat.S_IMODE(target.stat().st_mode) == mode
    assert len(set(seen)) == 2
    assert not any(path.exists() for path in seen)


@pytest.mark.parametrize("payload", [
    pytest.param(b"\xff\xfe\xfd", id="invalid-utf8"),
    pytest.param(b"x" * 9000 + b"\0", id="late-nul"),
    pytest.param(b"x" * (files.MAX_EDITABLE_BYTES + 1), id="oversize"),
])
def test_uneditable_file_cannot_be_overwritten_even_with_correct_hash(wt, payload):
    target = wt / "src/run"
    target.write_bytes(payload)
    with pytest.raises(WorkbenchError):
        files.read_worktree_file(wt, "src/run")
    with pytest.raises(WorkbenchError):
        files.write_worktree_file(wt, "src/run", content="mine", expected_sha256=hashlib.sha256(payload).hexdigest())
    assert target.read_bytes() == payload


def test_hidden_metadata_and_internal_links_are_not_editor_paths(wt):
    (wt / "alias").symlink_to(wt / "src")
    for path in ("alias/run", "src/.git/config", "src/.vortoone/token", "src/.vortoone-save-pending.tmp"):
        with pytest.raises(WorkbenchSecurityError):
            files.write_worktree_file(wt, path, content="mine", expected_sha256=_version(wt))
        with pytest.raises(WorkbenchSecurityError):
            files.read_worktree_file(wt, path)
    with pytest.raises(WorkbenchSecurityError):
        files.list_worktree_files(wt, subdir="/src")
    assert (wt / "src/run").read_text() == "original"


@pytest.mark.parametrize("create", [True, False])
def test_external_change_during_write_is_not_overwritten(wt, create, monkeypatch):
    rel = "src/new" if create else "src/run"
    target = wt / rel
    sync = os.fsync

    def edit(fd):
        sync(fd)
        target.write_text("external")

    monkeypatch.setattr(os, "fsync", edit)
    with pytest.raises(WorkbenchConflict):
        files.write_worktree_file(wt, rel, content="mine", expected_sha256="" if create else _version(wt))
    assert target.read_text() == "external"
    assert not list(wt.rglob(".vortoone-save-*"))


def test_atomic_exchange_restores_external_replacement_at_last_instant(wt, monkeypatch):
    exchange = files._exchange
    calls = []

    def replace_before_publish(parent, first, second):
        if not calls:
            replacement = wt / "src/replacement"
            replacement.write_text("external")
            os.replace(replacement, wt / "src/run")
        calls.append(True)
        if not exchange(parent, first, second):
            pytest.skip("filesystem lacks atomic exchange")
        return True

    monkeypatch.setattr(files, "_exchange", replace_before_publish)
    with pytest.raises(WorkbenchConflict):
        files.write_worktree_file(wt, "src/run", content="mine", expected_sha256=_version(wt))
    assert (wt / "src/run").read_text() == "external"
    assert not list(wt.rglob(".vortoone-save-*"))


def test_fallback_retains_late_in_place_edit_outside_worktree(wt, monkeypatch):
    target = wt / "src/run"
    replace = os.replace

    def edit_then_replace(*args, **kwargs):
        target.write_text("external")
        return replace(*args, **kwargs)

    monkeypatch.setattr(files, "_exchange", lambda *_: False)
    monkeypatch.setattr(os, "replace", edit_then_replace)
    with pytest.raises(WorkbenchConflict, match="vortoone-recovery-"):
        files.write_worktree_file(wt, "src/run", content="mine", expected_sha256=_version(wt))
    git_dir = Path(_git(wt, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    backups = list(git_dir.glob("vortoone-recovery-*/displaced"))
    assert len(backups) == 1 and backups[0].read_text() == "external"
    assert not list(wt.rglob(".vortoone-save-*"))


def test_gitops_and_tree_exclude_crash_leftovers_even_in_subdirectories(wt):
    for directory in (wt, wt / "src"):
        (directory / ".vortoone-save-interrupted.tmp").write_text("private")
    _git(wt, "add", "src/.vortoone-save-interrupted.tmp")
    assert not files.list_worktree_files(wt, query="interrupted")["entries"]
    assert not inspect_worktree_git(wt, include_pr=False)["dirty"]
    (wt / "src/run").write_text("edited")
    result = commit_worktree_changes(wt, message="ship", expected_paths=["src/run"])
    assert result["committedFiles"] == ["src/run"]
    assert _git(wt, "diff", "--name-only", "HEAD~", "HEAD") == "src/run"
