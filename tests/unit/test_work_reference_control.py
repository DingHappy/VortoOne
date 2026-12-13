"""L07 reference interventions and adapter measurements without an external worker."""
import json
from types import SimpleNamespace

import pytest

from evals.work import codex
from tests.unit.work_eval import live_codex as probe
from tests.unit.work_eval.checkout_flow import FILES


def test_full_background_is_an_explicit_l07_control(monkeypatch):
    monkeypatch.setattr(codex, "_run", lambda *_: pytest.fail("unexpected child"))
    assert codex.main(["--case", "L07", "--strategy", "rotate", "--background", "full"]) == 0
    for args in (["--check"], ["--live", "--case", "all"], ["--live", "--case", "L06", "--rounds", "10"]):
        with pytest.raises(SystemExit):
            codex.main([*args, "--background", "full"])


def test_full_and_planned_compaction_only_remove_reuse_for_the_intended_turns(monkeypatch):
    from src.workflow.staff.codex_work_continuity import WorkContinuity

    sessions = SimpleNamespace(completed=0)
    chain = object.__new__(WorkContinuity)
    monkeypatch.setattr(WorkContinuity, "reusable_references", lambda self: ("previous",))
    for background, strategy, suppressed in (
        ("full", "continue", {1, 2, 3, 4, 5, 6}),
        ("full", "compact", {1, 2, 3, 4, 5, 6}),
        ("auto", "compact", {4}),
        ("auto", "rotate", set()),
    ):
        with probe.reference_control(background, strategy, sessions):
            for number in range(1, 7):
                sessions.completed = number - 1
                assert chain.reusable_references() == (() if number in suppressed else ("previous",))
        assert chain.reusable_references() == ("previous",)


def test_adapter_counts_exact_test_marker_separately_from_full_text_and_diagnostics():
    from src.agents.channel_project_context import _REUSE_GUIDE

    marker = {"path": "test_checkout.py", "unchanged": True}
    refs = [marker, dict(marker, unchanged=1), dict(marker, path="failures.txt"),
            dict(marker, fullText="stale"), dict(marker, unchanged=False),
            {"path": "failures.txt", "excerpt": [[2, FILES["failures.txt"].splitlines()[1]]]}]
    body = json.dumps({"path": "pricing.py", "fullText": FILES["pricing.py"], "references": refs})
    block = f"{_REUSE_GUIDE}<vortocode_untrusted_memory>\n{body}\n</vortocode_untrusted_memory>\n"
    counts = probe.project_metrics("L07", 1, "prefix\n" + block + "suffix", None, None)
    assert counts["project_utf8_bytes"] == len(block.encode())
    assert counts["current_snapshot_count"] == counts["reference_reused"] == counts["reference_excerpts"] == 1
    assert counts["reference_full"] == 0
    assert "test_checkout.py" not in json.dumps(counts)
