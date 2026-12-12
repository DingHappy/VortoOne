"""Exercise the same detached copy, session receipt and Git branches used by a private Codex DM."""
from __future__ import annotations

import subprocess

import pytest

from src.agents import team_delivery
from src.agents.codex_project_sync import mainline
from src.workflow.staff.personal_codex_sessions import PersonalCodexSession


def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()


def commit(repo, value, name="app.txt"):
    (repo / name).write_text(value)
    git(repo, "add", "-f", "--", name)
    git(repo, "commit", "-qm", "fixture")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def case(tmp_path, isolated_personal_codex_git):
    repo = tmp_path / "project"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Fixture")
    git(repo, "config", "user.email", "fixture@example.invalid")
    commit(repo, "start")
    session = PersonalCodexSession(str(tmp_path / "workspace"), "developer", {"id": "owner"})
    with session.reserve():
        yield repo, session, prepare(repo, session)


def prepare(repo, session):
    return team_delivery.prepare(str(repo), "task-sync", 1, run_hooks=False, codex_session=session)


def deliver(repo, session, path):
    (path / "app.txt").write_text("by agent")
    diff, delivery = team_delivery.collect_round(str(repo), path, number=1, verify=False)
    team_delivery.land_round(str(repo), diff, delivery, child_id="task-sync", objective="private", personal=True)
    assert not delivery.get("error")
    session.remember_delivery(diff, delivery)
    return delivery


def test_mainline_does_not_follow_the_users_checkout_or_move_during_delivery(case):
    repo, session, path = case
    baseline = commit(repo, "new")
    git(repo, "switch", "-qc", "another-feature")
    feature = commit(repo, "unrelated")
    (repo / "draft.txt").write_text("unsaved")
    assert prepare(repo, session) == path
    assert git(path, "rev-parse", "HEAD") == baseline
    assert (path / "app.txt").read_text() == "new" and not (path / "draft.txt").exists()
    other = PersonalCodexSession(str(repo.parent / "workspace"), "second", {"id": "owner"})
    assert git(prepare(repo, other), "rev-parse", "HEAD") == baseline
    git(repo, "branch", "-f", "main", feature)
    saved = deliver(repo, session, path)
    assert saved["base"] == baseline == git(repo, "rev-parse", saved["head"] + "^")
    assert git(repo, "branch", "--show-current") == "another-feature"
    assert (repo / "draft.txt").read_text() == "unsaved" and (repo / "app.txt").read_text() == "unrelated"


def test_local_default_and_fallback_do_not_fetch(case):
    repo, _, _ = case
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "branch", "trunk", head)
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    assert mainline(repo) == ("trunk", head)
    git(repo, "branch", "-D", "trunk")
    assert mainline(repo) == ("HEAD", head)


@pytest.mark.parametrize("squash", [False, True])
def test_integrated_delivery_advances_without_replaying_previous_changes(case, squash):
    repo, session, path = case
    handoff = deliver(repo, session, path)
    if squash:
        (repo / "also.txt").write_text("combined")
        git(repo, "add", "also.txt")
        commit(repo, "by agent")
    else:
        git(repo, "merge", "--ff-only", handoff["branch"])
    main = commit(repo, "notes", "notes.md")
    git(repo, "switch", "-qc", "wip", "main~2")
    prepare(repo, session)
    assert git(path, "rev-parse", "HEAD") == main
    assert not git(path, "status", "--porcelain") and not session.delivery()
    assert git(repo, "rev-parse", handoff["branch"]) == handoff["head"]
    assert team_delivery.collect_round(str(repo), path, number=1, verify=False)[0] == ""


def test_legacy_handoff_landed_on_another_checkout_recovers_by_exact_snapshot(case):
    repo, session, path = case
    original = git(repo, "rev-parse", "HEAD")
    base = commit(repo, "other", "added-on-main")
    prepare(repo, session)
    git(repo, "switch", "-qc", "dev", original)
    (path / "app.txt").write_text("by agent")
    diff, saved = team_delivery.collect_round(str(repo), path, number=1, verify=False)
    saved["base"] = original  # Simulate the old build's delivery on the unrelated checkout.
    team_delivery.land_round(str(repo), diff, saved, child_id="task-sync", objective="", personal=True)
    session.remember_delivery(diff, saved)
    git(repo, "switch", "-q", "main")
    assert git(repo, "rev-parse", "HEAD") == base
    commit(repo, "by agent")
    target = commit(repo, "later edit")
    prepare(repo, session)
    assert git(path, "rev-parse", "HEAD") == target and not session.delivery()
    assert not git(path, "status", "--porcelain")


def test_pending_delivery_is_preserved_and_a_rewritten_branch_is_refused(case):
    repo, session, path = case
    old = git(path, "rev-parse", "HEAD")
    handoff = deliver(repo, session, path)
    commit(repo, "unrelated", "other")
    prepare(repo, session)
    assert git(path, "rev-parse", "HEAD") == old
    assert (path / "app.txt").read_text() == "by agent"
    assert session.delivery()["head"] == handoff["head"]
    git(repo, "branch", "-f", handoff["branch"], "main")
    with pytest.raises(ValueError, match="交付分支已更新"):
        prepare(repo, session)


@pytest.mark.parametrize("kind", ["staged", "unstaged", "untracked", "ignored", "attached"])
def test_sync_never_overwrites_unaccounted_files_or_a_branch(case, kind):
    repo, session, path = case
    old = git(path, "rev-parse", "HEAD")
    if kind == "attached":
        git(path, "switch", "-qc", "manual")
    filename = "app.txt" if kind in {"staged", "unstaged", "attached"} else "draft"
    if kind == "ignored":
        (repo / ".git/info/exclude").write_text("draft\n")
    (path / filename).write_text("mine")
    if kind == "staged":
        git(path, "add", filename)
        (path / filename).write_text("second version")
    index = git(path, "ls-files", "--stage")
    commit(repo, "upstream", filename)
    with pytest.raises(ValueError, match="副本"):
        prepare(repo, session)
    assert git(path, "ls-files", "--stage") == index and git(path, "rev-parse", "HEAD") == old
    assert (path / filename).read_text() == ("second version" if kind == "staged" else "mine")


def test_private_review_and_pr_use_main_without_including_unrelated_history(case, monkeypatch):
    from src.agents import harness_review as review

    repo, session, path = case
    original = git(repo, "rev-parse", "HEAD")
    commit(repo, "on main", "another.txt")
    git(repo, "switch", "-qc", "unrelated", original)
    prepare(repo, session)
    (path / "app.txt").write_text("by agent")
    diff, saved = team_delivery.collect_round(str(repo), path, number=1, verify=False)
    team_delivery.land_round(str(repo), diff, saved, child_id="task-private", objective="private message",
                             personal=True, private_copy=True)
    branch = saved["branch"]
    assert "private message" not in git(repo, "show", "-s", "--format=%B", saved["head"])
    preview = review.inspect_branch_diff(str(repo), branch)
    assert preview["base"] == "main" and preview["filesCount"] == 1
    assert preview["files"][0]["path"] == "app.txt"
    with pytest.raises(ValueError, match="主线不同"):
        review.deliver_branch(str(repo), branch)
    remote = repo.parent / "origin.git"
    git(repo, "init", "--bare", "-q", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    monkeypatch.setattr(review, "_open_pull_request", lambda root, ref, base: (base, "fixture"))
    result = review.deliver_branch(str(repo), branch)
    assert result["prUrl"] == result["base"] == "main"
    assert git(repo, "branch", "--show-current") == "unrelated"
    git(repo, "branch", "-f", "main", original)
    with pytest.raises(ValueError, match="已偏离"):
        review.deliver_branch(str(repo), branch)
