"""Offline checks for the optional personal-Codex evaluation. Never call a CLI or a model."""
import json
import os
import subprocess
import sys
from types import SimpleNamespace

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


@pytest.fixture
def isolated_git(tmp_path, monkeypatch):
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / ".gitconfig"))
    monkeypatch.setenv("VORTOONE_RESIDENT_PROJECTS", "")


@pytest.mark.parametrize("defect", ["", "content_mismatch", "evidence_mismatch", "unexpected_files"])
def test_code_evidence_uses_pinned_bytes_and_exact_location(tmp_path, isolated_git, defect):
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


def test_dependency_prompt_metrics_are_distinct_from_model_usage():
    assert probe.context_metrics("L04", "中", "é") == {
        "prompt_utf8_bytes": 3, "system_utf8_bytes": 2, "caller_path_count": 0, "imported_symbol_count": 0,
    }
    bare = probe.context_metrics("L04", probe.CLEANUP, "")
    assert bare["caller_path_count"] == bare["imported_symbol_count"] == 0
    name = probe.called_symbol(probe.CHECKOUT)
    full = probe.context_metrics("L04", f"checkout.py {name} unrelated_{name}", "")
    assert full["caller_path_count"] == full["imported_symbol_count"] == 1
    events = [SimpleNamespace(kind=k, text="private") for k in ("command", "command", "file", "private")]
    run = SimpleNamespace(usage={"input_tokens": 42, "cached_input_tokens": 17, "output_tokens": 5}, events=events)
    assert probe.execution_metrics(run) == {
        "usage": {**run.usage, "uncached_input_tokens": 25},
        "events": {"command": 2, "file": 1, "message": 0, "tool": 0, "error": 0,
                   "reading": None, "searching": None, "repeat_target_reads": None},
    }
    run.usage = {"input_tokens": 1, "cached_input_tokens": 2, "output_tokens": True}
    incomplete = probe.execution_metrics(run)["usage"]
    assert incomplete["uncached_input_tokens"] is None and incomplete["output_tokens"] is None
    run.events, run.usage = [], {}
    assert all(value is None for group in probe.execution_metrics(run).values() for value in group.values())


def test_l04_base_reproducible_and_caller_decides_the_answer(tmp_path, isolated_git, monkeypatch):
    def build(name):
        root = tmp_path / name
        root.mkdir()
        # Each project writes its synthetic identity under its own child HOME.
        monkeypatch.setenv("HOME", str(root))
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(root / ".gitconfig"))
        repo = probe.project(root, "L04")
        identity = probe.git(repo, "show", "-s", "--format=%ae %ce", "main").strip()
        assert identity == b"tester@example.invalid tester@example.invalid"
        return repo, probe.git(repo, "rev-parse", "main").decode().strip()

    assert build("a")[1] == build("b")[1]
    monkeypatch.setattr(probe, "CHECKOUT", probe.CHECKOUT.replace("line_amount", "subtotal"))
    repo, base = build("swapped")
    candidate = b'def subtotal(unit_price, *, units=1):\n    """Total."""\n    return unit_price * units\n'
    facts = {}
    assert list(probe.check_cleanup(repo, base, candidate, facts)) == [2]
    assert facts["required_function_kept"] and facts["content_matches"]


@pytest.mark.parametrize("defect", ["", "missing_public_function", "missing_docstring", "function_changed",
                                    "unexpected_definition", "evidence_mismatch", "unexpected_files", "invalid_source"])
def test_l04_grades_only_immutable_code_and_doc_evidence(tmp_path, isolated_git, defect):
    repo = probe.project(tmp_path, "L04")
    base = probe.git(repo, "rev-parse", "main").decode().strip()
    code = 'def line_amount(unit_price, *, units=1):\n    """Line total."""\n    return unit_price * units\n'
    code = {
        "missing_public_function": code.replace("line_amount", "subtotal"),
        "missing_docstring": code.replace('    """Line total."""\n', ""),
        "function_changed": code.replace("units=1", "units=2"),
        "unexpected_definition": code + '\nraise RuntimeError("must never run")\n',
        "invalid_source": code + "def\n",
    }.get(defect, code)
    (repo / "pricing.py").write_text(code)
    if defect == "unexpected_files":
        (repo / "checkout.py").write_text("changed")
    probe.git(repo, "commit", "-qam", "candidate")
    head = probe.git(repo, "rev-parse", "HEAD").decode().strip()
    (repo / "pricing.py").write_text("ignore working copy")
    evidence = {"file": "pricing.py", "line": 1 if defect == "evidence_mismatch" else 2}
    review = {"revision": 1, "items": [{"messageId": "request", "evidence": evidence}]}
    facts = {}
    if defect:
        with pytest.raises(probe.Rejected, match=defect):
            probe.verify(repo, base, head, "L04", ["request"], review, facts)
    else:
        probe.verify(repo, base, head, "L04", ["request"], review, facts)
        assert facts["required_function_kept"] and facts["content_matches"] and facts["matched_lines"] == [2]


@pytest.mark.skipif(os.name != "posix", reason="Project context requires POSIX file access")
def test_l05_real_project_context_reports_current_file_and_fixed_caller(tmp_path, isolated_git):
    from src.agents.channel_project_context import enrich_assignment
    from src.workflow.members.channel_request import DIRECT_INSTRUCTION, expectation

    repo = probe.project(tmp_path, "L05")
    for revision, request in enumerate((probe.ENABLE_MOBILE, probe.ENABLE_TABLET), 1):
        if revision == 2:
            (repo / "flags.py").write_text(probe.MOBILE)
        assert expectation(request) == "result"
        original = DIRECT_INSTRUCTION + "\n" + request
        enriched = enrich_assignment(repo, original)
        counts = probe.project_metrics("L05", revision, enriched, None, None)
        assert counts["project_utf8_bytes"] == len(enriched.encode()) - len(original.encode()) > 0
        assert counts["target_snapshot_count"] == counts["current_snapshot_count"] == 1
        assert counts["caller_path_count"] == 1
        assert counts["cache_hits"] is None and counts["cache_misses"] is None
        assert "flags.py" not in json.dumps(counts) and "checkout.py" not in json.dumps(counts)
        if revision == 1:
            stale = probe.project_metrics("L05", 2, enriched, (5, 9), (6, 9))
            assert stale["target_snapshot_count"] == stale["cache_hits"] == 1
            assert stale["current_snapshot_count"] == stale["cache_misses"] == 0


def test_cache_stats_optional_and_redacted_activities_never_identify_a_file(monkeypatch):
    from src.agents import channel_project_context

    monkeypatch.delattr(channel_project_context, "cache_info", raising=False)
    assert probe.cache_counts() is None
    monkeypatch.setattr(channel_project_context, "cache_info", lambda: SimpleNamespace(hits=3, misses=1), raising=False)
    assert probe.cache_counts() == (3, 1)
    reset = probe.project_metrics("L05", 1, "checkout.py", (8, 5), probe.cache_counts())
    assert reset["cache_hits"] is None and reset["project_utf8_bytes"] == reset["caller_path_count"] == 0
    commands = [SimpleNamespace(kind="command", activity=(activity, "completed"), text="private")
                for activity in ("reading", "reading", "searching", "testing")]
    events = probe.execution_metrics(SimpleNamespace(events=commands, usage={}))["events"]
    assert events["reading"] == 2 and events["searching"] == 1 and events["repeat_target_reads"] is None
    assert "private" not in json.dumps(events)


@pytest.mark.parametrize("defect", ["", "content_mismatch", "evidence_mismatch", "unexpected_files"])
def test_l05_both_revisions_preserve_callers_edits_and_evidence(tmp_path, isolated_git, defect):
    repo = probe.project(tmp_path, "L05")
    base = probe.git(repo, "rev-parse", "main").decode().strip()
    items = []
    for revision, expected in enumerate((probe.MOBILE, probe.BOTH), 1):
        probe.git(repo, "checkout", "-qb", f"delivery-{revision}", "main")
        evidence = {"file": "flags.py", "line": revision + 1}
        items.append({"messageId": str(revision), "evidence": evidence})
        if revision == 2:
            if defect == "content_mismatch":
                expected = expected.replace("MOBILE_ENABLED = True", "MOBILE_ENABLED = False")
            elif defect == "evidence_mismatch":
                items[0].pop("evidence")
            elif defect == "unexpected_files":
                (repo / "checkout.py").write_text("changed")
        (repo / "flags.py").write_text(expected)
        probe.git(repo, "commit", "-qam", "candidate")
        head = probe.git(repo, "rev-parse", "HEAD").decode().strip()
        review = {"revision": revision, "items": items}
        messages, facts = [item["messageId"] for item in items], {}
        if revision == 2 and defect:
            with pytest.raises(probe.Rejected, match=defect):
                probe.verify(repo, base, head, "L05", messages, review, facts)
        else:
            probe.verify(repo, base, head, "L05", messages, review, facts)
            assert facts["content_matches"] and facts["matched_lines"] == [2, 3][:revision]


@pytest.mark.parametrize("case", ["L03", "L05"])
@pytest.mark.parametrize("resumed", [True, False])
def test_native_session_observation_separates_actual_identity_from_expected_mode(case, resumed):
    from uuid import uuid4

    trace = probe.SessionTrace(case)
    first, second = str(uuid4()), str(uuid4())
    turns = [{"revision": number} for number in (1, 2)]
    trace.begin(turns[0], None)
    trace.finish(turns[0], first)
    trace.begin(turns[1], first if resumed else None)
    trace.finish(turns[1], first if resumed else second)
    assert turns[0]["new_session"] and not turns[0]["resumed_session"] and not turns[0]["resume_requested"]
    assert turns[1]["resume_requested"] == turns[1]["resumed_session"] == resumed
    assert turns[1]["new_session"] == (not resumed)
    trace.verify(turns, "auto")
    trace.verify(turns, "resume" if resumed else "fresh")
    with pytest.raises(probe.Rejected, match="session_mode_mismatch"):
        trace.verify(turns, "fresh" if resumed else "resume")
    assert first not in json.dumps(turns) and second not in json.dumps(turns)


@pytest.mark.parametrize("case", sorted(codex.CASES))
def test_rejects_preexisting_session_and_cross_case_resumes_before_invocation(case):
    from uuid import uuid4

    request = {"revision": 1}
    other = str(uuid4())
    with pytest.raises(probe.Rejected, match="unexpected_invocation"):
        probe.SessionTrace(case).begin(request, other)
    assert "started" not in request and other not in json.dumps(request)
    trace = probe.SessionTrace(case)
    first, second = {"revision": 1}, {"revision": 2}
    trace.begin(first, None)
    created = str(uuid4())
    trace.finish(first, created)
    with pytest.raises(probe.Rejected, match="unexpected_invocation"):
        trace.begin(second, other if case in codex.TWO_TURNS else created)
    assert "started" not in second and created not in json.dumps([first, second])


@pytest.mark.parametrize("request_resume", [True, False])
def test_mismatched_native_session_response_cannot_be_retried(request_resume):
    from uuid import uuid4

    trace = probe.SessionTrace("L05")
    first, second = {"revision": 1}, {"revision": 2}
    created, unexpected = str(uuid4()), str(uuid4())
    trace.begin(first, None)
    trace.finish(first, created)
    trace.begin(second, created if request_resume else None)
    with pytest.raises(probe.Rejected, match="session_mismatch"):
        trace.finish(second, unexpected if request_resume else created)
    assert second["new_session"] is None and second["resumed_session"] is None
    assert unexpected not in json.dumps(second) and created not in json.dumps(second)
    with pytest.raises(probe.Rejected, match="unexpected_invocation"):
        trace.begin({"revision": 2}, None)


def test_missing_or_malformed_receipt_and_duplicate_calls_are_rejected():
    from uuid import uuid4

    for value in (None, "", "not-a-native-id"):
        trace = probe.SessionTrace("L03")
        first = {"revision": 1}
        trace.begin(first, None)
        with pytest.raises(probe.Rejected, match="session_mismatch"):
            trace.finish(first, value)
    trace = probe.SessionTrace("L03")
    first, second = {"revision": 1}, {"revision": 2}
    trace.begin(first, None)
    with pytest.raises(probe.Rejected, match="unexpected_invocation"):
        trace.begin({"revision": 1}, None)
    trace.finish(first, str(uuid4()))
    trace.begin(second, None)
    trace.finish(second, str(uuid4()))
    for revision in (2, 3):
        with pytest.raises(probe.Rejected, match="unexpected_invocation"):
            trace.begin({"revision": revision}, None)


def test_session_cli_never_accepts_a_native_id_or_implicitly_launches(monkeypatch):
    monkeypatch.setattr(codex, "_run", lambda *_: pytest.fail("unexpected child"))
    assert codex.main(["--case", "L03", "--expect-session", "resume"]) == 0
    with pytest.raises(SystemExit):
        codex.main(["--live", "--case", "L04", "--expect-session", "resume"])
    with pytest.raises(SystemExit):
        codex.main(["--live", "--case", "L05", "--expect-session", "arbitrary-id"])


def test_lifecycle_requires_explicit_budget_and_is_excluded_from_all(monkeypatch):
    assert codex.LIFECYCLE not in codex.CASES
    monkeypatch.setattr(codex, "_run", lambda *_: pytest.fail("unexpected paid call"))
    for options in ("--case all --rounds 20", "--case L06", "--case L06 --rounds 21",
                    "--case L06 --rounds 5 --rotate-after 5", "--case L06 --rounds 10 --expect-session fresh"):
        with pytest.raises(SystemExit):
            codex.main(["--live", *options.split()])
    for n in (0, 1, 21):
        with pytest.raises(probe.Rejected, match="invalid_schedule"):
            probe.SessionTrace("L06", n)


def test_lifecycle_rotation_only_allows_the_immediate_predecessor():
    from uuid import uuid4

    old, new = str(uuid4()), str(uuid4())
    trace = probe.SessionTrace("L06", 10, 5)
    turns = [{"revision": n} for n in range(1, 11)]
    for n, turn in enumerate(turns, 1):
        if n in (6, 7):
            with pytest.raises(probe.Rejected, match="unexpected_invocation"):
                trace.begin(turn.copy(), old)
        current = old if n <= 5 else new
        trace.begin(turn, None if n in (1, 6) else current)
        trace.finish(turn, current)
    trace.verify(turns, "resume")
    assert old not in json.dumps(turns) and new not in json.dumps(turns)
    turns[-1]["resumed_session"] = False
    with pytest.raises(probe.Rejected, match="session_mode_mismatch"):
        trace.verify(turns, "resume")


def test_lifecycle_keeps_checkpoints_on_timeout(tmp_path, monkeypatch):
    if sys.platform == "win32":
        pytest.skip("Mac-only file lock")
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.delenv("VORTOONE_WORKER_HOME", raising=False)
    monkeypatch.setattr(codex.tempfile, "gettempdir", lambda: str(tmp_path))

    def timeout(cmd, **options):
        assert cmd[-3:] == ["resume", "10", "5"]
        turns = [{"revision": n, "verified": True} for n in range(1, 7)]
        (codex.Path(cmd[5]) / "progress.json").write_text(json.dumps({"turns": turns}))
        raise subprocess.TimeoutExpired(cmd, 60, output="sensitive CLI diagnostic")

    monkeypatch.setattr(subprocess, "run", timeout)
    out = tmp_path / "report.json"
    assert codex.main(["--live", "--case", "L06", "--expect-session", "resume", "--rounds", "10",
                       "--rotate-after", "5", "--out", str(out)]) == 1
    case = json.loads(out.read_text())["results"]["L06"]
    assert case["stage"] == "process_timeout" and not case["accepted"] and "sensitive" not in out.read_text()
    assert case["lifecycle"]["verified_rounds"] == 6 and list(case["lifecycle"]["cumulative"]) == ["5"]


@pytest.fixture
def synthetic_runtime(tmp_path, monkeypatch):
    """Nothing here resolves to a user's CODEX_HOME, including the decoy files."""
    from uuid import uuid4

    if os.name != "posix":
        pytest.skip("Work runtime checks require POSIX file access")
    root = tmp_path.resolve() / "work-codex-offline"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "unused"))
    runtime = root / ".vortoone" / "staff" / "channel-codex" / ("work-" + "b" * 64) / str(uuid4())
    runtime.mkdir(parents=True, mode=0o700)
    session = str(uuid4())
    path = runtime / "sessions" / "2026" / "12" / "13" / f"rollout-2026-12-13T00-01-02-{session}.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"type": "session_meta", "payload": {"id": session}}) + "\n")
    return SimpleNamespace(root=root, home=runtime, session=session, path=path)


def _record(case, event, **payload):
    with case.path.open("a") as stream:
        print(json.dumps({"type": event, "payload": payload}), file=stream)


def _count(case, total, last):
    keys = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens", "total_tokens")
    _record(case, "event_msg", type="token_count", info={"total_token_usage": dict(zip(keys, total)),
                                                         "last_token_usage": dict(zip(keys, last))})


def _observe(case, tokens, *, resumed=False, prior=None):
    run = SimpleNamespace(usage=dict(zip(("input_tokens", "cached_input_tokens", "output_tokens"), tokens)), events=[])
    turn = dict(resume_requested=resumed, resumed_session=resumed)
    probe.record_metrics(turn, run)
    proof = probe.account_usage(turn, case.root, case.home, case.session, case.root / "current", prior)
    assert not any(s in json.dumps(turn) for s in (str(case.root), case.session, "private"))
    return turn, proof


def test_verified_increment_ignores_repeated_counts_and_previous_checkout(synthetic_runtime):
    case = synthetic_runtime
    _record(case, "turn_context", cwd=str(case.root / "old"))
    _record(case, "response_item", content="private", type="token_count")
    _count(case, [100, 30, 15, 2, 115], [100, 30, 15, 2, 115])
    first, proof = _observe(case, (100, 30, 15))
    assert first["usage_basis"] == "cli_fresh" and "cli_usage" not in first
    assert first["turn_cwd_matches"] is False
    assert first["usage"]["uncached_input_tokens"] == 70
    assert first["total_token_usage"] == [[100, 30, 15, 2, 115]]
    _record(case, "turn_context", cwd=str(case.root / "current"))
    _count(case, [100, 30, 15], [100, 30, 15])
    _count(case, [170, 75, 21], [70, 45, 6])
    _count(case, [170, 75, 21], [70, 45, 6])
    _count(case, [200, 85, 30], [30, 10, 9])
    second, next_proof = _observe(case, (200, 85, 30), resumed=True, prior=proof)
    assert second["prior_prefix_matches"] and second["turn_cwd_matches"]
    assert second["usage_basis"] == "verified_cumulative_delta"
    assert second["cli_usage"]["input_tokens"] == 200
    assert second["usage"] == {"input_tokens": 100, "cached_input_tokens": 55, "output_tokens": 15,
                               "uncached_input_tokens": 45}
    assert len(second["total_token_usage"]) == len(second["last_token_usage"]) == 4
    assert second["last_token_usage"][-1] == [30, 10, 9, None, None]
    _record(case, "turn_context", cwd=str(case.root / "current"))
    _record(case, "compacted", message="private")
    keys = ("input_tokens", "cached_input_tokens", "output_tokens")
    _record(case, "event_msg", type="token_count", info={"total_token_usage": dict(zip(keys, (250, 120, 40))),
                                                         "last_token_usage": dict(zip(keys, (50, 35, 10))),
                                                         "model_context_window": 1000})
    _count(case, [250, 120, 40], [1000, 0, 0])  # Repeated snapshot is not a new request.
    third, continuation = _observe(case, (250, 120, 40), resumed=True, prior=next_proof)
    assert third["usage"]["uncached_input_tokens"] == 15 and third["context_window"] == 1000
    assert third["compactions"] == 1 and third["prior_prefix_matches"] and continuation
    assert third["last_request_input_tokens"] == 50 and "compactions" not in first
    _record(case, "turn_context", cwd=str(case.root / "current"))
    _count(case, [300, 160, 50], [50, 40, 10])
    fourth, _ = _observe(case, (300, 160, 50), resumed=True, prior=continuation)
    assert fourth["compactions"] == 0 and fourth["context_window"] is None
    assert fourth["usage"]["uncached_input_tokens"] == 10


@pytest.mark.parametrize("defect", ["first_cli", "missing", "rewritten", "reset", "last", "cli", "bad_cache", "bad_type"])
def test_incomplete_or_rebuilt_usage_never_counts_raw_resume(synthetic_runtime, defect):
    case = synthetic_runtime
    _count(case, [100, 30, 15], [100, 30, 15])
    _, proof = _observe(case, (99 if defect == "first_cli" else 100, 30, 15))
    if defect == "rewritten":
        case.path.write_text("\n" + case.path.read_text())
    if defect == "reset":
        _count(case, [80, 20, 10], [80, 20, 10])
    total, last = [200, 85, 30], [100, 55, 15]
    if defect == "bad_cache":
        total[1], last[1] = 140, 110
    if defect == "bad_type":
        last = ["private", True, -3]
    if defect == "last":
        last[0] += 1
    if defect != "missing":
        _count(case, total, last)
    if defect == "cli":
        total[2] += 1
    second, _ = _observe(case, total, resumed=True, prior=proof)
    assert second["usage_basis"] == "resume_unverified"
    assert second["cli_usage"]["input_tokens"] == 200
    assert all(v is None for v in second["usage"].values())
    if defect == "bad_type":
        assert second["last_token_usage"][-1] == [None] * 5


@pytest.mark.parametrize("defect", ["missing", "other_root", "outside", "other_session", "metadata", "duplicate",
                                    "symlink", "parent_link", "hardlink"])
def test_usage_reads_only_one_real_file_under_disposable_runtime(synthetic_runtime, defect):
    case = synthetic_runtime
    _count(case, [100, 30, 15], [100, 30, 15])
    if defect == "missing":
        case.home = None
    elif defect == "other_root":
        case.root = case.root.parent
    elif defect == "outside":
        case.home = case.home.rename(case.root / case.home.name)
    elif defect == "other_session":
        case.session = "00000000-0000-0000-0000-000000000000"
    elif defect == "metadata":
        _record(case, "session_meta", id="private")
    elif defect == "duplicate":
        (case.path.parent / "another.jsonl").write_bytes(case.path.read_bytes())
    elif defect == "symlink":
        case.path.symlink_to(case.path.rename(case.root / "private"))
    elif defect == "parent_link":
        parent = case.home.parent
        parent.symlink_to(parent.rename(case.root / "private"), target_is_directory=True)
    elif defect == "hardlink":
        os.link(case.path, case.root / "private")
    first, proof = _observe(case, (100, 30, 15))
    assert first["usage_basis"] == "cli_fresh" and first["usage"]["input_tokens"] == 100
    assert proof is None and "total_token_usage" not in first


def test_failed_resume_cannot_be_counted_as_per_turn_usage():
    turn = {"resume_requested": True, "resumed_session": None}
    probe.record_metrics(turn, SimpleNamespace(usage={"input_tokens": 54_132}, events=[]))
    assert turn["cli_usage"]["input_tokens"] == 54_132
    assert turn["usage_basis"] == "resume_unverified" and all(value is None for value in turn["usage"].values())
