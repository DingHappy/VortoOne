"""Phase 8 bootstrap inputs, actual checkout files and the IDE process boundary."""

import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from src.agents.worktree import personal_git
from src.workflow.workbench_space import bootstrap, create_managed_worktree


@pytest.fixture
def repo(tmp_path, isolated_personal_codex_git):
    root = tmp_path / "repo"
    root.mkdir()
    personal_git(root, "init", "-b", "main")
    personal_git(root, "config", "user.name", "Tester")
    personal_git(root, "config", "user.email", "test@example.org")
    (root / ".gitignore").write_text("*.local\n")
    personal_git(root, "add", ".gitignore")
    personal_git(root, "commit", "-m", "init")
    return root


def _config(repo, **settings):
    (repo / "vorto.yaml").write_text(json.dumps(settings), encoding="utf-8")


def test_script_hash_and_preview_cover_exact_text(repo):
    setup = "echo " + "x" * 7994 + "\n"
    _config(repo, scripts={"setup": setup, "archive": "echo archive\n"})
    spec = bootstrap.inspect_repo_bootstrap(repo)
    assert spec.setup_script == spec.to_dict()["setupScript"] == setup
    assert spec.script_hash and not spec.invalid_scripts
    assert spec.script_hash != bootstrap.compute_script_hash(setup.rstrip(), spec.archive_script)
    assert spec.script_hash != bootstrap.compute_script_hash(setup, spec.archive_script.rstrip())


@pytest.mark.parametrize("key", ["archive", "setup"])
@pytest.mark.parametrize("invalid", ["echo " + "x" * 7996, "echo\0unsafe", ["echo", "ok"]])
def test_invalid_script_disables_whole_pair_instead_of_trusting_a_prefix(repo, key, invalid):
    scripts = {"setup": "echo setup", "archive": "echo archive"}
    scripts[key] = invalid
    _config(repo, scripts=scripts)
    spec = bootstrap.inspect_repo_bootstrap(repo)
    assert spec.invalid_scripts and spec.warnings
    assert spec.script_hash == spec.setup_script == spec.archive_script == ""
    assert not spec.to_dict()["hasSetupScript"]


def test_oversize_config_never_falls_back_to_another_script(repo):
    (repo / "vorto.yaml").write_text("scripts:\n  setup: echo " + "x" * 65536)
    (repo / "orca.yaml").write_text("scripts:\n  setup: echo other\n")
    spec = bootstrap.inspect_repo_bootstrap(repo)
    assert spec.invalid_scripts and spec.warnings
    assert not spec.setup_script and not spec.script_hash


def test_only_relative_non_metadata_shared_directories_are_linked(repo, tmp_path):
    wt = tmp_path / "checkout"
    wt.mkdir()
    (repo / "cache").mkdir()
    (repo / "nested" / "safe").mkdir(parents=True)
    invalid = [
        "/cache",
        r"\cache",
        r"C:\cache",
        "C:cache",
        r"\\host\share",
        "../cache",
        "other/../cache",
        "app/.git/objects",
        ".GIT",
        ".vortocode/private",
        ".vortoone/private",
        None,
    ]
    _config(repo, worktree={"sharedDirectories": [*invalid, "nested/safe/", "nested/safe"]})
    spec = bootstrap.inspect_repo_bootstrap(repo)
    assert spec.shared_directories == ("nested/safe",)
    assert len(spec.warnings) == len(invalid)
    report = bootstrap.apply_safe_worktree_bootstrap(repo, wt)
    assert report["linkedSharedDirs"] == ["nested/safe"]
    assert (wt / "nested" / "safe").resolve() == repo / "nested" / "safe"
    assert not (wt / "cache").exists()


def test_shared_dirs_do_not_follow_source_or_target_links_even_inside_checkout(repo, tmp_path):
    wt = tmp_path / "checkout"
    (wt / "real").mkdir(parents=True)
    (repo / "source" / "cache").mkdir(parents=True)
    (repo / "target" / "new").mkdir(parents=True)
    (repo / "alias").symlink_to(repo / "source", target_is_directory=True)
    (wt / "target").symlink_to(wt / "real", target_is_directory=True)
    (wt / "source").mkdir()
    (wt / "source" / "cache").symlink_to(wt / "real" / "missing", target_is_directory=True)
    shared = ["alias", "alias/cache", "target/new", "source/cache"]
    _config(repo, worktree={"sharedDirectories": shared})
    report = bootstrap.apply_safe_worktree_bootstrap(repo, wt)
    assert report["linkedSharedDirs"] == []
    assert report["skippedSharedDirs"] == shared
    assert not list((wt / "real").iterdir())


def test_config_and_include_rules_must_be_regular_files(repo, tmp_path):
    wt = tmp_path / "checkout"
    wt.mkdir()
    (repo / "setup.yaml").write_text("scripts:\n  setup: echo ignored\n")
    (repo / "vorto.yaml").symlink_to(repo / "setup.yaml")
    (repo / "rules").write_text("*.local\n")
    (repo / ".worktreeinclude").symlink_to(repo / "rules")
    (repo / "a.local").write_text("local")
    spec = bootstrap.inspect_repo_bootstrap(repo)
    assert not spec.script_hash and not spec.included_files
    assert bootstrap.copy_worktree_includes(repo, wt) == []
    assert not list(wt.iterdir())


def test_include_does_not_overwrite_or_follow_target_links(repo, tmp_path):
    wt = tmp_path / "checkout"
    wt.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (repo / ".worktreeinclude").write_text("*.local\nnot-ignored\n")
    (repo / "nested").mkdir()
    for name in ["keep.local", "dangling.local", "nested/skip.local", "copy.local", "not-ignored"]:
        (repo / name).write_text("from repo")
    (repo / "alias.local").symlink_to(repo / "copy.local")
    (wt / "keep.local").write_text("keep this")
    (wt / "dangling.local").symlink_to(elsewhere / "new")
    (wt / "nested").symlink_to(elsewhere, target_is_directory=True)
    assert bootstrap.copy_worktree_includes(repo, wt) == ["copy.local"]
    assert (wt / "keep.local").read_text() == "keep this"
    assert (wt / "copy.local").read_text() == "from repo"
    assert not (wt / "not-ignored").exists() and not (wt / "alias.local").exists()
    assert not list(elsewhere.iterdir())


def test_bootstrap_reports_checkout_snapshot_not_current_include_matches(repo):
    (repo / "a.local").write_text("a")
    (repo / "b.local").write_text("b")
    rules = repo / ".worktreeinclude"
    rules.write_text("a.local\n")
    managed = create_managed_worktree(repo)
    assert managed.included_files == ("a.local",)
    rules.write_text("b.local\n")
    wt = Path(managed.worktree_path)
    report = bootstrap.apply_safe_worktree_bootstrap(
        repo, wt, included_files=managed.included_files
    )
    assert report["includedFiles"] == ["a.local"]
    assert (wt / "a.local").read_text() == "a" and not (wt / "b.local").exists()
    assert bootstrap.apply_safe_worktree_bootstrap(repo, wt)["includedFiles"] == []


def test_ide_receives_desktop_environment_without_sidecar_or_delivery_credentials(
    tmp_path, monkeypatch
):
    launch = Mock()
    monkeypatch.setattr(bootstrap.subprocess, "Popen", launch)
    monkeypatch.setattr(
        bootstrap, "_resolve_ide_argv", lambda spec, directory: ["/fake/code", directory]
    )
    private = [
        "VORTOONE_API_TOKEN",
        "VORTOONE_BRIDGE_MCP_TOKEN",
        "VORTOONE_BRIDGE_MCP_URL",
        "VORTOONE_PROVIDER_CUSTOM_KEY",
        "OPENAI_API_KEY",
        "GITHUB_TOKEN",
        "GH_TOKEN",
    ]
    for key in private:
        monkeypatch.setenv(key, "synthetic")
    monkeypatch.setenv("DISPLAY", ":1")
    monkeypatch.setenv("VORTOONE_ENV_PASSTHROUGH", "OPENAI_API_KEY")
    bootstrap.launch_external_ide("vscode", tmp_path)
    args, options = launch.call_args
    assert args[0] == ["/fake/code", str(tmp_path.resolve())]
    assert options["shell"] is False and options["close_fds"] is True
    env = options["env"]
    assert env["PATH"] == os.environ["PATH"] and env["DISPLAY"] == ":1"
    assert not set(private).intersection(env)
    assert all(os.environ[key] == "synthetic" for key in private)
