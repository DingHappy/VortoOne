"""Import hints follow the restored checkout, never the previous Codex session."""
from collections import Counter
import os
import subprocess
from uuid import uuid4

import pytest

from src.agents import channel_project_context as context
from tests.unit.test_channel_project_context import _data, _request, _track
from tests.unit.test_delivery_cards import git, project  # noqa: F401

pytestmark = pytest.mark.skipif(os.name != "posix", reason="personal Codex copies require POSIX descriptors")
TARGET = "pricing.py"
CALLER = "checkout.py"
SOURCE = "from pricing import amount as charge\n"
SITE = [CALLER, 1, "amount"]


@pytest.fixture
def scope(project):
    _track(project, TARGET, "def amount(): return 1\n")
    _track(project, CALLER, SOURCE)
    git(project, "commit", "-qm", "pricing")
    return uuid4().hex


@pytest.fixture
def calls(monkeypatch):
    counts = Counter()
    read, run = context._read, context.personal_git

    def observe_read(root, name):
        counts[name] += 1
        return read(root, name)

    def observe_git(root, *args, **kwargs):
        if "grep" in args:
            counts["grep"] += 1
        return run(root, *args, **kwargs)

    monkeypatch.setattr(context, "_read", observe_read)
    monkeypatch.setattr(context, "personal_git", observe_git)
    return counts


def _view(root, scope, target=TARGET):
    return _data(context.project_context(root, _request("请修改 " + target), scope=scope))


def test_target_changes_in_fresh_copy_reuse_only_callers(project, scope, calls, tmp_path):
    before = context.cache_info()
    assert _view(project, scope)["imports"] == [SITE]
    assert calls == {"grep": 1, TARGET: 1, CALLER: 1}
    assert context.cache_info().misses == before.misses + 1
    other = tmp_path / "copy"
    git(project, "clone", "--quiet", "--no-hardlinks", ".", str(other))
    updated = "def amount(): return 2\n"
    _track(other, TARGET, updated)
    git(other, "commit", "-qm", "new mainline")
    assert _view(other, scope) == {"path": TARGET, "fullText": updated, "imports": [SITE]}
    (other / TARGET).write_text("def amount(): return 3\n")
    assert _view(other, scope)["fullText"] == "def amount(): return 3\n"
    assert calls == {"grep": 1, TARGET: 3, CALLER: 1}
    assert context.cache_info().hits == before.hits + 2


def test_work_isolation_and_no_scope_never_borrows_an_entry(project, scope, calls):
    before = context.cache_info()
    for key in (scope, uuid4().hex, None, None):
        assert _view(project, key)["imports"] == [SITE]
    assert calls["grep"] == calls[CALLER] == 4
    assert context.cache_info().hits == before.hits


def test_unstaged_checkpoint_and_staged_versions_cannot_poison_each_other(project, scope, calls):
    assert _view(project, scope)["imports"] == [SITE]
    before = context.cache_info()
    caller = project / CALLER
    caller.write_text("from pricing import restored\n")
    assert _view(project, scope)["imports"] == [[CALLER, 1, "restored"]]
    assert calls["grep"] == 2 and context.cache_info().hits == before.hits
    _track(project, CALLER, "# version 2\nfrom pricing import total\n")
    assert _view(project, scope)["imports"] == [[CALLER, 2, "total"]]
    caller.write_text("from other import total\n")
    assert "imports" not in _view(project, scope)
    git(project, "restore", "--worktree", "--", CALLER)
    assert _view(project, scope)["imports"] == [[CALLER, 2, "total"]]
    _track(project, CALLER, SOURCE)
    assert _view(project, scope)["imports"] == [SITE]


def test_tracked_add_delete_rename_and_previous_nonmatching_files(project, scope):
    _track(project, "tax.py", "from other import amount\n")
    assert _view(project, scope)["imports"] == [SITE]
    (project / "new.py").write_text(SOURCE)
    assert _view(project, scope)["imports"] == [SITE]
    git(project, "add", "new.py")
    assert _view(project, scope)["imports"] == [SITE, ["new.py", 1, "amount"]]
    git(project, "mv", CALLER, "order.py")
    _track(project, "tax.py", "from pricing import tax\n")
    git(project, "commit", "-qm", "mainline updates callers")
    assert _view(project, scope)["imports"] == [
        ["new.py", 1, "amount"], ["order.py", 1, "amount"], ["tax.py", 1, "tax"]]
    (project / "order.py").unlink()
    assert _view(project, scope)["imports"] == [["new.py", 1, "amount"], ["tax.py", 1, "tax"]]
    git(project, "add", "-u")
    assert _view(project, scope)["imports"] == [["new.py", 1, "amount"], ["tax.py", 1, "tax"]]


def test_refresh_only_parses_changed_callers(project, scope, calls):
    _track(project, "order.py", "from pricing import total\n")
    assert len(_view(project, scope)["imports"]) == 2
    _track(project, "order.py", "from pricing import discount\n")
    assert _view(project, scope)["imports"] == [SITE, ["order.py", 1, "discount"]]
    assert calls["order.py"] == 2 and calls[CALLER] == 1


def test_assume_unchanged_bit_cannot_hide_local_edits(project, scope, calls):
    assert _view(project, scope)["imports"] == [SITE]
    before = context.cache_info()
    git(project, "update-index", "--assume-unchanged", "--", CALLER)
    (project / CALLER).write_text("from pricing import price\n")
    assert _view(project, scope)["imports"] == [[CALLER, 1, "price"]]
    assert calls["grep"] == 2 and context.cache_info().hits == before.hits


def test_same_basename_requires_exact_target_and_caller_paths(project, scope):
    for package in ("retail", "business"):
        _track(project, f"{package}/pricing.py", "cost = 7\n")
        _track(project, f"{package}/checkout.py", "from .pricing import cost\n")
    for package in ("retail", "business", "retail"):
        assert _view(project, scope, f"{package}/pricing.py")["imports"] == [
            [f"{package}/checkout.py", 1, "cost"]]
    assert context.project_context(project, _request("修改 pricing.py"), scope=scope) == ""


@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
def test_same_bytes_link_replacement_never_returns_old_location(project, scope, tmp_path, kind):
    assert _view(project, scope)["imports"] == [SITE]
    peer = tmp_path / "other.py"
    peer.write_text(SOURCE)
    caller = project / CALLER
    caller.unlink()
    if kind == "symlink":
        caller.symlink_to(peer)
    else:
        os.link(peer, caller)
        git(project, "add", CALLER)  # Same indexed blob, apparently clean.
    assert "imports" not in _view(project, scope)


def test_hit_limit_does_not_hide_newly_reachable_candidate(project, scope):
    for i in range(24):
        (project / f"a{i:02}.py").write_text("# pricing\n")
    git(project, "add", ".")
    assert "imports" not in _view(project, scope)
    (project / "a00.py").unlink()
    git(project, "add", "-u")
    assert _view(project, scope)["imports"] == [SITE]


def test_target_is_not_the_twenty_fourth_caller(project, scope, calls):
    # Without excluding the target, it takes slot 24 and hides the only real import.
    git(project, "mv", CALLER, "z.py")
    for i in range(23):
        (project / f"a{i:02}.py").write_text("# pricing\n")
    (project / TARGET).write_text("# pricing\namount = 1\n")
    git(project, "add", ".")
    assert _view(project, scope)["imports"] == [["z.py", 1, "amount"]]
    _track(project, TARGET, "amount = 2\n")
    warm = _view(project, scope)
    assert calls["grep"] == calls["z.py"] == 1
    assert warm == _view(project, None)


@pytest.mark.parametrize("command", ["ls-files", "grep"])
def test_truncated_git_output_is_not_cached(project, scope, calls, monkeypatch, command):
    run = context.personal_git

    def truncate(root, *args, **kwargs):
        result = run(root, *args, **kwargs)
        if command in args and (command == "grep" or "-v" in args):
            assert result.stdout.endswith(b"\0")
            result.stdout = result.stdout[:-1]
        return result

    with monkeypatch.context() as patch:
        patch.setattr(context, "personal_git", truncate)
        item = _view(project, scope)
        if command == "grep":
            assert "imports" not in item
        else:
            assert item["imports"] == [SITE]  # Inventory unavailable, fresh grep still works.
    assert _view(project, scope)["imports"] == [SITE]
    assert calls["grep"] == 2


def test_git_warning_keeps_verified_hints_without_reusing_uncertain_results(project, scope, calls, monkeypatch):
    run = context.personal_git

    def warned(root, *args, **kwargs):
        result = run(root, *args, **kwargs)
        if "grep" in args:
            result.stderr = b"warning: using /tmp instead"
        return result

    with monkeypatch.context() as patch:
        patch.setattr(context, "personal_git", warned)
        assert _view(project, scope)["imports"] == [SITE]
    assert _view(project, scope)["imports"] == [SITE]
    assert calls["grep"] == 2


def test_oversized_index_cannot_reuse_cached_sites(project, scope, calls, monkeypatch):
    assert _view(project, scope)["imports"] == [SITE]
    before = context.cache_info()
    _track(project, CALLER, "from pricing import revised\n")
    run = context.personal_git

    def oversized(root, *args, **kwargs):
        result = run(root, *args, **kwargs)
        if "ls-files" in args and "-v" in args:
            result.stdout += b"\0" * (4 * 1024 * 1024)
        return result

    monkeypatch.setattr(context, "personal_git", oversized)
    for _ in range(2):
        assert _view(project, scope)["imports"] == [[CALLER, 1, "revised"]]
    assert calls["grep"] == 3 and context.cache_info().hits == before.hits


def test_incomplete_caller_read_does_not_persist_a_negative_result(project, scope, monkeypatch):
    read = context._read

    def fail_caller(root, name):
        if name == CALLER:
            raise OSError("transient read failure")
        return read(root, name)

    with monkeypatch.context() as patch:
        patch.setattr(context, "_read", fail_caller)
        assert "imports" not in _view(project, scope)
    assert _view(project, scope)["imports"] == [SITE]


def test_attribute_changes_force_a_fresh_scan_and_parse(project, scope, calls):
    assert _view(project, scope)["imports"] == [SITE]
    _track(project, ".gitattributes", "checkout.py binary\n")
    assert "imports" not in _view(project, scope)
    _track(project, ".gitattributes", "checkout.py text\n")
    assert _view(project, scope)["imports"] == [SITE]
    assert calls["grep"] == 3 and calls[CALLER] == 2


def test_conflicted_target_with_only_one_index_stage_is_omitted(project, scope):
    oid = git(project, "rev-parse", "HEAD:" + TARGET)
    git(project, "update-index", "--force-remove", "--", TARGET)
    subprocess.run(["git", "-C", str(project), "update-index", "--index-info"],
                   input=f"100644 {oid} 2\t{TARGET}\n", text=True, check=True)
    assert not context.project_context(project, _request("请修改 " + TARGET), scope=scope)


@pytest.mark.parametrize("failure", ["grep", "--modified"])
def test_timeout_is_optional_and_never_caches_a_false_negative(project, scope, monkeypatch, failure):
    run = context.personal_git
    attempted = []

    def timeout(root, *args, **kwargs):
        if failure in args:
            attempted.append(failure)
            raise subprocess.TimeoutExpired("git", 1)
        return run(root, *args, **kwargs)

    before = context.cache_info()
    with monkeypatch.context() as patch:
        patch.setattr(context, "personal_git", timeout)
        item = _view(project, scope)
        assert attempted and item["fullText"] == "def amount(): return 1\n"
        if failure == "--modified":
            assert item["imports"] == [SITE]
        else:
            assert "imports" not in item
    assert context.cache_info().hits == before.hits
    assert _view(project, scope)["imports"] == [SITE]
