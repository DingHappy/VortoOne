"""Synthetic files and CLI status replies only. No personal Codex directory or process."""
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from src.agents import codex_work_runtime as work


@pytest.fixture
def case(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    login, runtime, cwd = root / "personal", root / "runtime", root / "cwd"
    login.mkdir(mode=0o700)
    cwd.mkdir()
    auth = login / "auth.json"
    auth.write_bytes(b"synthetic")
    auth.chmod(0o600)
    binary = root / "codex"
    binary.write_bytes(b"synthetic CLI")
    state = SimpleNamespace(runtime=runtime, login=login, auth=auth, cwd=cwd, binary=binary,
                            version=b"codex-cli 0.172.0", chatgpt=True, keyring=False, thread=str(uuid4()))

    def probe(argv, location, env):
        assert argv[0] == str(binary) and location == Path("/") and env == {"CODEX_HOME": str(login)}
        if argv[1:] == ["--version"]:
            return SimpleNamespace(returncode=0, stdout=state.version)
        assert argv[1:3] == ["login", "-c"] and argv[-1] == "status"
        if argv[3] == 'cli_auth_credentials_store="keyring"' and not state.keyring:
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"Not logged in\n")
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"Logged in using ChatGPT" if state.chatgpt else b"API")

    monkeypatch.setattr(work, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(work.workers, "codex_home", lambda: login)
    monkeypatch.setattr(work.workers, "worker_home", lambda: None)
    monkeypatch.setattr(work.workers, "_personal_codex_exec_binary", lambda: str(binary))
    monkeypatch.setattr(work.workers, "_personal_codex_env", lambda home: {"CODEX_HOME": str(home)})
    monkeypatch.setattr(work.workers, "_personal_codex_check", probe)
    return state


@pytest.mark.parametrize("missing, signed_in, allowed", [
    (b"A default keychain could not be found.", True, True),
    (b"User interaction is not allowed.", True, False),
    (b"A default keychain could not be found.", False, False),
])
def test_isolated_home_needs_confirmed_file_login(case, monkeypatch, missing, signed_in, allowed):
    original = work.workers._personal_codex_check

    def probe(argv, *args):
        if 'cli_auth_credentials_store="keyring"' in argv:
            text = (b"Error checking login status: failed to load CLI auth from keyring: "
                    b"Platform secure storage failure: " + missing)
            return SimpleNamespace(returncode=1, stdout=b"", stderr=text)
        if 'cli_auth_credentials_store="file"' in argv and not signed_in:
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"Not logged in")
        return original(argv, *args)

    monkeypatch.setattr(work.workers, "_personal_codex_check", probe)
    if allowed:
        assert work.prepare_runtime(case.runtime, case.cwd)
    else:
        with pytest.raises(ValueError):
            work.prepare_runtime(case.runtime, case.cwd)
        assert not (case.runtime / "auth.json").is_symlink()


@pytest.mark.skipif(os.name != "posix", reason="POSIX Work runtime")
def test_work_lease_and_temporary_login_release(case):
    from src.workflow.staff.codex_work_continuity import WorkContinuity

    def holder():
        result = WorkContinuity("", None, SimpleNamespace(path=case.runtime / "receipts" / "item"),
                                {}, "a" * 64, "", "", "")
        result.directory.mkdir(parents=True, exist_ok=True)
        return result

    first, second = holder(), holder()
    first._reserve()
    try:
        with pytest.raises(ValueError, match="正被使用"):
            second._reserve()
        home = first.directory / str(uuid4())
        work.prepare_runtime(home, case.cwd)
        first._homes.add(home)
    finally:
        first.close()
    assert not (home / "auth.json").is_symlink() and case.auth.read_bytes() == b"synthetic"
    second._reserve()
    second.close()


def test_execution_usage_never_bills_the_previous_work_round_twice(case):
    from src.agents.backends.execution import ExecutionUsage
    from src.workflow.staff.codex_work_continuity import WorkContinuity

    session = WorkContinuity("", None, SimpleNamespace(path=case.runtime / "receipts" / "item"),
                             {}, "b" * 64, "", "", "")
    lifetime = ExecutionUsage(54132, 334)
    assert session.turn_usage(lifetime) == lifetime
    session.thread, session.identity = case.thread, "0.172.0:identity"
    assert session.turn_usage(lifetime) == ExecutionUsage()
    session.previous_usage = {"input_tokens": 25061, "output_tokens": 212}
    assert session.turn_usage(lifetime) == ExecutionUsage(29071, 122)
    assert session.turn_usage(ExecutionUsage(1, 1)) == ExecutionUsage()
    session.identity = "unverified"
    assert session.turn_usage(lifetime) == ExecutionUsage()


def _record(c):
    work.prepare_runtime(c.runtime, c.cwd)
    folder = c.runtime / "sessions" / "2026" / "12" / "13"
    folder.mkdir(mode=0o700, parents=True)
    path = folder / f"rollout-2026-12-13T08-09-10-{c.thread}.jsonl"
    path.write_bytes(b"synthetic, deliberately not JSON")
    return path


def test_login_identity_is_independent_of_checkout_and_changes_on_refresh_or_update(case, monkeypatch):
    c = case
    other = c.cwd.with_name("next")
    other.mkdir()
    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", lambda *_a, **_k: pytest.fail("read a private file"))
        first = work.prepare_runtime(c.runtime, c.cwd)
        assert first == work.prepare_runtime(c.runtime, other)
        assert c.runtime.stat().st_mode & 0o077 == 0 and (c.runtime / "auth.json").readlink() == c.auth
    c.version = b"codex-cli 0.177.4"
    updated = work.prepare_runtime(c.runtime, other)
    c.binary.write_bytes(b"replacement")
    replaced = work.prepare_runtime(c.runtime, other)
    c.auth.write_bytes(b"rotated")
    assert len({first, updated, replaced, work.prepare_runtime(c.runtime, other)}) == 4


@pytest.mark.parametrize("reason", ["keyring", "old", "api", "auth_link", "config", "aliased", "inside", "parent"])
def test_ambiguous_or_overlapping_home_is_rejected_without_paths(case, reason):
    c = case
    if reason == "keyring":
        c.keyring = True
    elif reason == "old":
        c.version = b"codex-cli 0.171.0"
    elif reason == "api":
        c.chatgpt = False
    elif reason == "auth_link":
        c.auth.symlink_to(c.auth.rename(c.login / "alias"))
    elif reason == "config":
        c.runtime.mkdir(mode=0o700)
        (c.runtime / "config.toml").touch()
    elif reason == "aliased":
        c.runtime.symlink_to(c.login)
    elif reason == "inside":
        c.runtime = c.cwd / "runtime"
    else:
        c.cwd = c.runtime.parent
    with pytest.raises(ValueError) as exc:
        work.prepare_runtime(c.runtime, c.cwd)
    assert str(c.login.parent) not in str(exc.value)


def test_seal_never_reads_rollout_and_checks_cannot_refresh_skills_marker(case, monkeypatch):
    c = case
    path = _record(c)
    skills = c.runtime / "skills" / ".system"
    skills.mkdir(parents=True)
    skill = skills / "example"
    skill.write_bytes(b"generated")
    marker = c.runtime / work.server._BUNDLED_SKILLS_MARKER
    real_open = Path.open

    def only_skills(self, *args, **kwargs):
        assert self == skill or self == marker
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", only_skills)
    seal = work.seal_runtime(c.runtime, c.thread)
    assert seal == work.seal_runtime(c.runtime, c.thread)
    work.prepare_runtime(c.runtime, c.cwd)
    skill.write_bytes(b"changed")
    with pytest.raises(ValueError):
        work.prepare_runtime(c.runtime, c.cwd)
    monkeypatch.setattr(Path, "open", lambda *_a, **_k: pytest.fail("check must be metadata only"))
    assert work.check_runtime(c.runtime, c.thread, seal)
    marker.unlink()
    assert not work.check_runtime(c.runtime, c.thread, seal)
    assert not marker.exists() and path.exists()


@pytest.mark.parametrize("change", ["edit", "replace", "symlink", "hardlink", "folder", "extra", "archive", "moved"])
def test_only_one_exact_unchanged_rollout_is_reusable(case, change):
    c = case
    path = _record(c)
    seal = work.seal_runtime(c.runtime, c.thread)
    assert work.check_runtime(c.runtime, c.thread, seal)
    assert not work.check_runtime(c.runtime, str(uuid4()), seal)
    assert not work.check_runtime(c.runtime, c.thread, "bad")
    if change == "edit":
        old = path.stat()
        path.write_bytes(b"x" * old.st_size)
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
    elif change == "replace":
        path.rename(c.cwd / "old")
        path.write_bytes(b"replacement")
    elif change == "symlink":
        path.symlink_to(path.rename(c.cwd / "link"))
    elif change == "hardlink":
        os.link(path, c.cwd / "copy")
    elif change == "folder":
        path.parent.symlink_to(path.parent.rename(c.cwd / "elsewhere"))
    elif change == "extra":
        path.with_name(f"rollout-other-{uuid4()}.jsonl").write_bytes(b"other")
    elif change == "archive":
        (c.runtime / "archived_sessions").symlink_to(c.cwd)
    else:
        path.rename(path.with_name(f"rollout-moved-{c.thread}.jsonl"))
    assert not work.check_runtime(c.runtime, c.thread, seal)
