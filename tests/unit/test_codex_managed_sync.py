"""Offline Git fixtures for managed personal Codex. No CLI, account or model."""
from __future__ import annotations

import pytest

from src.agents.worktree import personal_git
from src.workflow.staff.codex_managed_project import ManagedProject
from src.workflow.staff.personal_codex_sessions import PersonalCodexSessions


def git(where, *args):
    return personal_git(where, *args).stdout.strip()


def commit(repo, name, text):
    (repo / name).write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "-qm", name)
    return git(repo, "rev-parse", "HEAD")


def finish(project, key):
    return project.collect({"status": "completed", "taskId": "task-" + key * 24})


@pytest.fixture
def project(tmp_path, monkeypatch, isolated_personal_codex_git):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Fixture")
    git(repo, "config", "user.email", "fixture@example.test")
    commit(repo, "app.txt", "original\n")
    binding = {"name": "fixture", "repo_root": str(repo), "port": 8013}
    monkeypatch.setattr("src.workflow.staff.projects.target", lambda name: binding)
    sessions = PersonalCodexSessions(str(tmp_path), "alex-fixture", {"owner": "fixture"})
    session = sessions.session(sessions.create("test")["id"])
    return ManagedProject(session, {"project": "fixture", "project_binding": binding})


def test_new_turn_uses_local_main_without_touching_the_checkout(project):
    repo = project.repo
    start = git(repo, "rev-parse", "main")
    git(repo, "checkout", "-qb", "user-topic")
    topic = commit(repo, "topic.txt", "unrelated\n")
    project.restore()
    assert project.record()["base"] == start and not (project.path / "topic.txt").exists()
    git(repo, "checkout", "-q", "main")
    latest = commit(repo, "added.txt", "new on main\n")
    git(repo, "checkout", "-q", "user-topic")
    (repo / "app.txt").write_text("pending user edits\n")
    assert set(finish(project, "a")) == {"checkpoint"}
    assert project.record()["base"] == start  # collecting the running turn did not sync
    project.restore()
    assert git(project.path, "rev-parse", "HEAD") == project.record()["base"] == latest
    assert (project.path / "added.txt").read_text() == "new on main\n"
    assert git(repo, "rev-parse", "HEAD") == topic and git(repo, "branch", "--show-current") == "user-topic"
    assert (repo / "app.txt").read_text() == "pending user edits\n"
    assert set(finish(project, "b")) == {"checkpoint"}


@pytest.mark.parametrize("merge", ["merge", "squash"])
def test_absorbed_delivery_remains_reviewable_and_does_not_replay(project, merge):
    repo = project.repo
    project.restore()
    (project.path / "app.txt").write_text("delivered\n")
    first = finish(project, "a")
    commit(repo, "one.txt", "meanwhile on main\n")
    project.restore()
    assert project.record()["base"] == first["base"]
    assert not (project.path / "one.txt").exists()
    assert set(finish(project, "b")) == {"checkpoint"}
    if merge == "merge":
        git(repo, "merge", "--no-edit", first["branch"])
    else:
        git(repo, "merge", "--squash", first["branch"])
        git(repo, "commit", "-m", "squashed")
    main = commit(repo, "two.txt", "also on main\n")
    saved_receipt = project.record()["delivery"]
    project.restore()
    assert project.record()["delivery"] == saved_receipt
    assert project.record()["base"] == main and project.record()["diff"] == ""
    assert git(project.path, "status", "--porcelain") == ""
    assert set(finish(project, "c")) == {"checkpoint"}
    main = commit(repo, "three.txt", "next main update\n")
    git(repo, "worktree", "remove", "--force", str(project.path))
    project.restore()
    assert project.record()["base"] == main
    (project.path / "next.txt").write_text("new work\n")
    second = finish(project, "d")
    assert second["base"] == main and second["files"] == ["next.txt"]
    assert git(repo, "rev-parse", second["head"] + "^") == main
    assert git(repo, "rev-parse", first["branch"]) == first["head"]
    assert git(repo, "show", second["head"] + ":app.txt") == "delivered"
    assert set(finish(project, "e")) == {"checkpoint"}
    (project.path / "follow.txt").write_text("follow-up\n")
    third = finish(project, "f")
    assert third["base"] == second["head"] and third["files"] == ["follow.txt"]


def test_reconciliation_and_interrupted_edits_stay_on_the_original_base(project):
    project.restore()
    (project.path / "app.txt").write_text("delivered\n")
    first = finish(project, "a")
    git(project.repo, "merge", "--ff-only", first["branch"])
    commit(project.repo, "extra.txt", "new main\n")
    # Reverting a previous edit can leave an empty cumulative patch while work is pending.
    (project.path / "app.txt").write_text("original\n")
    project.collect({"status": "failed", "reconciled": True, "nativeStatus": "completed"})
    assert project.record()["base"] == first["base"] and not project.record()["diff"]
    git(project.repo, "worktree", "remove", "--force", str(project.path))
    project.restore()
    assert (project.path / "app.txt").read_text() == "original\n"
    assert project.record()["base"] == first["base"] and not (project.path / "extra.txt").exists()
    revert = finish(project, "b")
    assert revert["base"] == first["head"] and revert["files"] == ["app.txt"]


def test_preflight_does_not_overwrite_a_users_staged_version(project):
    project.restore()
    saved = project.record()
    commit(project.repo, "extra.txt", "on main\n")
    copy = project.path / "app.txt"
    copy.write_text("manually staged\n")
    git(project.path, "add", "app.txt")
    copy.write_text("original\n")
    with pytest.raises(ValueError, match="未确认"):
        project.restore()
    assert git(project.path, "show", ":app.txt") == "manually staged"
    assert copy.read_text() == "original\n" and project.record() == saved


@pytest.mark.parametrize("unsafe", ["secret", "link", "untracked", "changed_branch"])
def test_sync_refuses_unsafe_target_or_copy(project, unsafe):
    project.restore()
    repo = project.repo
    if unsafe == "secret":
        commit(repo, ".env", "fixture\n")
    elif unsafe == "link":
        (repo / "link").symlink_to("app.txt")
        git(repo, "add", "link")
        git(repo, "commit", "-m", "link")
    elif unsafe == "untracked":
        (project.path / "extra.txt").write_text("local\n")
        commit(repo, "extra.txt", "on main\n")
    else:
        (project.path / "app.txt").write_text("delivered\n")
        first = finish(project, "a")
        git(repo, "merge", "--ff-only", first["branch"])
        commit(repo, "extra.txt", "on main\n")
        git(repo, "branch", "-f", first["branch"], "main")
    saved = project.record()
    with pytest.raises(ValueError):
        project.restore()
    assert project.record() == saved and git(project.path, "rev-parse", "HEAD") == saved["base"]
    if unsafe == "untracked":
        assert (project.path / "extra.txt").read_text() == "local\n"
        assert git(project.path, "status", "--porcelain") == "?? extra.txt"


def test_main_rewrite_never_rewinds_the_managed_copy(project):
    git(project.repo, "branch", "earlier")
    commit(project.repo, "new.txt", "retained\n")
    project.restore()
    before = project.record()
    git(project.repo, "checkout", "-q", "earlier")
    git(project.repo, "branch", "-f", "main", "earlier")
    project.restore()
    assert project.record() == before and git(project.path, "rev-parse", "HEAD") == before["base"]
    assert (project.path / "new.txt").read_text() == "retained\n"
