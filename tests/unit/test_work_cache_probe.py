"""The cache study may change only the input to its verified synthetic L07 worker."""
from __future__ import annotations

import json

import pytest

from evals.work.cache_study import _audit_boundaries, schedule
from src.agents.channel_references import INSTRUCTION
from src.workflow.members.channel_request import DIRECT_INSTRUCTION
from src.workflow.members.team_context import render_context
from tests.unit.work_eval.cache_probe import MEMORY, CacheProbe, usage_boundaries
from tests.unit.work_eval.checkout_flow import REQUESTS


def _prompt(n, addition=""):
    team = render_context({"facts": {"memories": [MEMORY + addition]}})
    return (team + "checkout\n" + INSTRUCTION + "fixture history\n" + DIRECT_INSTRUCTION
            + "\n" + REQUESTS[n-1] + "\nacceptance rule")


@pytest.mark.parametrize("reason", ["same", "team", "system", "compression", "unknown", "rotate"])
def test_only_an_uninterrupted_fixture_resume_can_omit_identical_background(tmp_path, reason):
    probe = CacheProbe(str(tmp_path), "cache-session")
    turns = [dict(revision=1, resume_requested=False, compactions=0)]
    first, _ = probe.prepare(_prompt(1), "system", "path-1", turns, "continue")
    assert MEMORY in first
    if reason in ("compression", "unknown"):
        turns[0]["compactions"] = 1 if reason == "compression" else None
    turns.append(dict(revision=2, resume_requested=reason != "rotate"))
    body = _prompt(2, "updated" if reason == "team" else "")
    sent, counters = probe.prepare(body, "updated" if reason == "system" else "system", "path-2", turns, "continue")
    assert counters["session_only"] == (reason == "same")
    assert (MEMORY not in sent) == (reason == "same")
    assert sent == ("checkout\n" + INSTRUCTION + DIRECT_INSTRUCTION + "\n" + REQUESTS[1]
                    + "\nacceptance rule" if reason == "same" else body)
    assert "path-" not in json.dumps(counters) and MEMORY not in json.dumps(counters)


def test_non_fixture_instruction_is_rejected(tmp_path):
    probe = CacheProbe(str(tmp_path), "cache-session")
    with pytest.raises(ValueError, match="synthetic assignment"):
        probe.prepare(_prompt(1), "system", "path", [dict(revision=2, resume_requested=True)], "continue")


def test_duplicate_usage_events_do_not_discard_tool_volume():
    event = {"timestamp": "2026-12-13T02:01:00.000Z", "type": "event_msg",
             "payload": {"type": "token_count", "info": {}}}
    tool = {"type": "response_item", "payload": {"type": "custom_tool_call_output", "output": "private"}}
    frames = usage_boundaries(b"\n".join(json.dumps(e).encode() for e in [event, tool, event, tool, event]))
    assert "private" not in json.dumps(frames)
    assert _audit_boundaries(dict(boundaries=frames, total_token_usage=[[], [], []])) == dict(
        tool_results=2, tool_bytes=18)
    with pytest.raises(ValueError):
        _audit_boundaries(dict(boundaries=frames, total_token_usage=[[]]))


def test_modes_are_matched_in_reverse_order():
    cases = schedule()
    assert len(cases) == len({r["name"] for r in cases}) == 18
    for strategy in {"continue", "rotate", "compact"}:
        runs = [r["mode"] for r in cases if r["strategy"] == strategy]
        assert set(runs[:3]) == {"full", "auto", "session"}
        assert runs[:3] == runs[3:][::-1]


@pytest.mark.parametrize("key,bad", [
    ("vortoone_utf8_bytes", 80), ("current_request_bytes", -2), ("team_bytes", 4),
    ("system_unchanged", "true"), ("cwd_changed", 1), ("prompt_prefix_bytes", 81),
    ("target_snapshot_count", 1), ("assignment_background_bytes", 20), ("reference_reused", 1),
])
def test_reject_invalid_session_only_counters(key, bad):
    from evals.work.cache_study import _context

    context = dict(vortoone_utf8_bytes=90, prompt_utf8_bytes=80, system_utf8_bytes=10,
                   session_only=True, team_bytes=0, current_request_bytes=40, project_utf8_bytes=0,
                   assignment_background_bytes=0, system_unchanged=True, cwd_changed=True, prompt_prefix_bytes=5,
                   reference_full=0, reference_reused=0, current_snapshot_count=0, target_snapshot_count=0,
                   reference_excerpts=0)
    turn = dict(revision=2, resumed_session=True, context=context)
    assert _context(turn, "session", "continue")["light"]
    context[key] = bad
    with pytest.raises(ValueError):
        _context(turn, "session", "continue")
