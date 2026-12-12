"""Git delivery and cleanup for project agents, including personal Codex."""
import asyncio
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.agents import team_delivery, team_members, worktree


def _git(project, *args):
    return subprocess.check_output(['git', '-C', str(project), *args], text=True).strip()


@pytest.fixture
def project(tmp_path, isolated_personal_codex_git):
    _git(tmp_path, 'init', '-q')
    _git(tmp_path, 'config', 'user.name', 'Fixture')
    _git(tmp_path, 'config', 'user.email', 'fixture@example.invalid')
    (tmp_path / 'app.txt').write_text('fixture\n')
    _git(tmp_path, 'add', 'app.txt')
    _git(tmp_path, '-c', 'commit.gpgSign=false', 'commit', '-qm', 'Fixture')
    return tmp_path


@pytest.mark.parametrize('helper', ['filter.fixture.clean', 'filter.fixture.smudge', 'filter.fixture.process',
                                    'diff.fixture.textconv', 'diff.external', 'merge.fixture.driver'])
def test_personal_checkout_refuses_a_configured_helper_before_creating_worktree(project, helper):
    _git(project, 'config', helper, '/bin/cat')
    initial = _git(project, 'worktree', 'list', '--porcelain')
    with pytest.raises(ValueError, match='外部 Git 助手'):
        team_delivery.prepare(str(project), 'task-codex', 1, run_hooks=False)
    assert _git(project, 'worktree', 'list', '--porcelain') == initial
    assert _git(project, 'config', '--get', helper) == '/bin/cat'


def test_personal_checkout_refuses_globally_configured_lfs(project, isolated_personal_codex_git):
    isolated_personal_codex_git.write_text('[filter "lfs"]\n\tprocess = git-lfs filter-process\n')
    initial = _git(project, 'worktree', 'list', '--porcelain')
    with pytest.raises(ValueError, match='外部 Git 助手'):
        team_delivery.prepare(str(project), 'task-codex', 1, run_hooks=False)
    assert _git(project, 'worktree', 'list', '--porcelain') == initial


def test_personal_delivery_rechecks_helper_config_before_staging(project):
    path = team_delivery.prepare(str(project), 'task-codex', 1, run_hooks=False)
    try:
        initial = _git(path, 'ls-files', '--stage')
        (path / 'app.txt').write_text('changed\n')
        _git(project, 'config', 'filter.fixture.clean', '/bin/cat')
        with pytest.raises(ValueError, match='外部 Git 助手'):
            worktree.collect_diff(path, personal=True)
        assert _git(path, 'ls-files', '--stage') == initial
    finally:
        team_delivery.cleanup(str(project), path, personal=True)


def test_personal_delivery_overrides_hooks_fsmonitor_and_signing(project):
    _git(project, 'config', 'core.fsmonitor', '/usr/bin/false')
    _git(project, 'config', 'commit.gpgSign', 'true')
    _git(project, 'config', 'gpg.program', '/usr/bin/false')
    assert worktree.personal_git(project, 'config', '--get', 'core.hooksPath').stdout.strip() == '/dev/null'
    path = team_delivery.prepare(str(project), 'task-codex', 1, run_hooks=False)
    try:
        (path / 'app.txt').write_text('changed\n')
        saved = team_delivery.finish_round(str(project), path, child_id='task-codex', number=1,
                                           objective='fixture update', verify=False)
        assert not saved.get('error'), saved
        assert _git(project, 'show', f"{saved['branch']}:app.txt") == 'changed'
        assert (project / 'app.txt').read_text() == 'fixture\n'
    finally:
        team_delivery.cleanup(str(project), path, personal=True)


def test_personal_delivery_commit_excludes_private_chat(project):
    child_id = "task-codex"
    number = 1
    path = team_delivery.prepare(str(project), child_id, number, run_hooks=False)
    try:
        (path / "app.txt").write_text("changed\n")
        saved = team_delivery.finish_round(
            str(project), path, child_id=child_id, number=number,
            objective="私聊标题：内部事项\n私聊正文：保密细节", verify=False,
        )
        assert not saved.get("error"), saved
        message = _git(project, "show", "-s", "--format=%B", saved["head"])
        assert message == "个人 Codex 本地交付\n\nVortoOne 开发交付：team(task-codex): 第 1 轮"
    finally:
        team_delivery.cleanup(str(project), path, personal=True)


@pytest.mark.parametrize("personal", [False, True])
def test_binary_addition_and_update_are_preserved_in_the_delivery(project, personal):
    original = b"\0before\xff"
    updated = b"\0after\xfe"
    new = b"\0new\x80"
    (project / "tracked.bin").write_bytes(original)
    _git(project, "add", "tracked.bin")
    _git(project, "commit", "-qm", "Add binary fixture")

    path = team_delivery.prepare(str(project), "task-binary", 1, run_hooks=not personal)
    try:
        (path / "tracked.bin").write_bytes(updated)
        (path / "new.bin").write_bytes(new)
        saved = team_delivery.finish_round(
            str(project), path, child_id="task-binary", number=1, objective="Update assets", verify=not personal
        )
        assert not saved.get("error"), saved
        assert set(saved["files"]) == {"tracked.bin", "new.bin"}
        for name, content in (("tracked.bin", updated), ("new.bin", new)):
            assert subprocess.check_output(
                ["git", "-C", str(project), "show", f"{saved['branch']}:{name}"]
            ) == content
        assert (project / "tracked.bin").read_bytes() == original
        assert not (project / "new.bin").exists()
    finally:
        team_delivery.cleanup(str(project), path, personal=personal)


@pytest.mark.parametrize("stage", ["prepare", "collect_round", "land_round"])
async def test_cancel_drains_git_before_finishing(project, stage, monkeypatch):
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    operation = getattr(team_delivery, stage)

    def held_operation(*args, **kwargs):
        # On preparation, pause after Git has made the worktree but before the caller sees it.
        if stage == "prepare":
            prepared = operation(*args, **kwargs)
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        return prepared if stage == "prepare" else operation(*args, **kwargs)

    monkeypatch.setattr(team_delivery, stage, held_operation)
    finished = []
    deliveries = []

    def finish(task_id, number, result, **outcome):
        finished.append(outcome)

    async def edit(prompt, *, workdir, **kwargs):
        (Path(workdir) / "app.txt").write_text("changed\n")
        return SimpleNamespace(text="updated", error="", networked=False)

    child = SimpleNamespace(id="task-cancel", prompt="Edit fixture", collaboration={"round": 1, "dispatch": {}})
    task = asyncio.create_task(team_members.execute_development(
        SimpleNamespace(finish=finish), child, {"timeout_seconds": 60}, "codex",
        {"repo_root": str(project)}, False, record_delivery=deliveries.append, execute_backend=edit,
    ))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        assert not finished
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)

    assert len(finished) == 1 and finished[0]["cancelled"] is True
    assert "team-task-cancel-r1" not in _git(project, "worktree", "list", "--porcelain")
    branch = team_delivery.branch_name(child.id, 1)
    if stage == "land_round":
        assert len(deliveries) == 1 and deliveries[0]["branch"] == branch
        assert branch in finished[0]["error"]
        assert _git(project, "show", f"{branch}:app.txt") == "changed"
    else:
        assert not deliveries
        assert not _git(project, "branch", "--list", branch)
