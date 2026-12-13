"""Offline checks for the optional personal-Codex evaluation. Never call a CLI or a model."""
import json
import os
import subprocess
import sys

import pytest

from evals.work import codex
from tests.unit.work_eval import live_codex as probe


def test_no_implicit_calls_even_with_environment_switches(monkeypatch, capsys):
    monkeypatch.setenv("VORTOONE_LIVE_TESTS", "1")
    monkeypatch.setattr(codex, "_run", lambda *_: pytest.fail("unexpected child"))
    assert codex.main(["--case", "all", "--model", "unused"]) == 0
    out = capsys.readouterr().out
    assert all(case in out for case in codex.CASES)


def test_catalog_required_and_explicit_choice_cannot_fall_back():
    other = {"id": "other", "efforts": ["medium"], "defaultEffort": "medium"}
    preferred = {"id": codex.PREFERRED, "efforts": ["high", "xhigh"], "defaultEffort": "high"}
    default = {"model": "other", "effort": "medium"}
    assert codex.selection([other, preferred], default, "", "") == {"model": codex.PREFERRED, "effort": "xhigh"}
    assert codex.selection([other], default, "", "") == default
    assert codex.selection([other, preferred], default, "other", "") == default
    assert codex.selection([other], default, codex.PREFERRED, "xhigh") is None
    assert codex.selection([other], default, "other", "xhigh") is None
    assert codex.selection([], default, "", "") is None


def test_child_environment_excludes_other_logins_secrets_and_projects(monkeypatch, tmp_path):
    for key in ("VORTOONE_API_TOKEN", "OPENAI_API_KEY", "VORTOONE_RESIDENT_PROJECTS", "VORTOONE_CODEX_BIN",
                "PYTHONPATH", "GIT_CONFIG_GLOBAL", "HTTPS_PROXY", "VORTOONE_SANDBOX"):
        monkeypatch.setenv(key, "never-inherit")
    home = str(tmp_path / "official")
    monkeypatch.setenv("CODEX_HOME", home)
    env = codex._environment(str(tmp_path))
    assert "never-inherit" not in env.values()
    assert env["CODEX_HOME"] == home and env["HOME"] == str(tmp_path)
    assert env["PYTHON_DOTENV_DISABLED"] == "1"


def test_preflight_does_not_dispatch(tmp_path, monkeypatch):
    if sys.platform == "win32":
        pytest.skip("Mac-only file lock")
    seen = []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.delenv("VORTOONE_WORKER_HOME", raising=False)
    monkeypatch.setattr(codex.tempfile, "gettempdir", lambda: str(tmp_path))

    def preflight(args, case):
        seen.append((case, args.live))
        return {"status": "ready"}

    monkeypatch.setattr(codex, "_run", preflight)
    assert codex.main(["--check", "--case", "all"]) == 0
    assert seen == [("check", False)]
    with pytest.raises(SystemExit):
        codex.main(["--check", "--live"])


def test_timeout_stops_batch_and_does_not_print_worker_output(tmp_path, monkeypatch, capsys):
    if sys.platform == "win32":
        pytest.skip("Mac-only file lock")
    seen = []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.delenv("VORTOONE_WORKER_HOME", raising=False)
    monkeypatch.setattr(codex.tempfile, "gettempdir", lambda: str(tmp_path))

    def timeout(cmd, **options):
        seen.append(cmd)
        assert options["stdout"] == options["stderr"] == subprocess.DEVNULL
        raise subprocess.TimeoutExpired(cmd, 60, output="sensitive CLI diagnostic")

    monkeypatch.setattr(subprocess, "run", timeout)
    out = tmp_path / "report.json"
    assert codex.main(["--live", "--case", "all", "--out", str(out)]) == 1
    report = json.loads(out.read_text())
    assert len(seen) == 1 and report["results"]["L01"]["stage"] == "process_timeout"
    assert "sensitive" not in out.read_text() + capsys.readouterr().out
    assert os.stat(out).st_mode & 0o077 == 0


@pytest.mark.parametrize("defect", ["", "content_mismatch", "evidence_mismatch", "unexpected_files"])
def test_code_evidence_uses_pinned_bytes_and_exact_location(tmp_path, monkeypatch, defect):
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / ".gitconfig"))
    monkeypatch.setenv("VORTOONE_RESIDENT_PROJECTS", "")
    repo = probe.project(tmp_path)
    base = probe.git(repo, "rev-parse", "main").decode().strip()
    probe.git(repo, "checkout", "-qb", "delivery")
    (repo / "total.py").write_text(probe.FIXED + ("# unrelated" if defect == "content_mismatch" else ""))
    if defect == "unexpected_files":
        (repo / "app.txt").write_text("changed")
    probe.git(repo, "commit", "-qam", "delivery")
    head = probe.git(repo, "rev-parse", "HEAD").decode().strip()
    (repo / "total.py").write_text("do not inspect this working copy")
    line = 1 if defect == "evidence_mismatch" else 2
    evidence = {"file": "total.py", "line": line}
    review = {"revision": 1, "items": [{"messageId": "request", "evidence": evidence}]}
    facts = {}
    if defect:
        with pytest.raises(probe.Rejected, match=defect):
            probe.verify(repo, base, head, "L02", ["request"], review, facts)
    else:
        probe.verify(repo, base, head, "L02", ["request"], review, facts)
        assert facts["matched_lines"] == [2] and facts["content_matches"]


def test_reply_diagnostics_record_only_presence_and_scope():
    prompt = f"{probe.CONTEXT}\n{probe.REPLY}\nprivate material"
    assert probe.prompt_facts("L02", prompt, True) == {
        "quote_present": True, "distractor_present": False, "read_only": False,
    }
    assert probe.prompt_facts("L02", probe.DISTRACTOR, False) == {
        "quote_present": False, "distractor_present": True, "read_only": True,
    }
