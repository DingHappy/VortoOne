"""Pure numerical replay. No worker, account or native conversation required."""
import pytest

from evals.work.cache_attribution import requests


def _usage(size, cached, output):
    return dict(input_tokens=size, cached_input_tokens=cached, output_tokens=output,
                uncached_input_tokens=size - cached)


def _turns():
    first = dict(revision=1, verified=True, started=True, turn_cwd_matches=True,
                 new_session=True, resume_requested=False, resumed_session=False, usage_basis="cli_fresh",
                 total_token_usage=[[100, 40, 2], [100, 40, 2], [220, 150, 5]],
                 last_token_usage=[[100, 40, 2], [999, 0, 5], [120, 110, 3]],
                 usage=_usage(220, 150, 5), last_request_input_tokens=120, compactions=0)
    second = dict(first, revision=2, new_session=False, resume_requested=True, resumed_session=True,
                  prior_prefix_matches=True, usage_basis="verified_cumulative_delta",
                  total_token_usage=[[220, 150, 5], [320, 150, 6], [320, 150, 6], [460, 240, 8]],
                  last_token_usage=[[0, 0, 0], [100, 0, 1], [100, 0, 1], [140, 90, 2]],
                  usage=_usage(240, 90, 3), cli_usage=_usage(460, 240, 8), last_request_input_tokens=140)
    return [first, second]


def test_position_and_length_partition_handles_shrinkage_and_cached_above_previous():
    turns = _turns()
    turns[1]["private"] = "/private/not-for-export"
    rows = requests(turns)
    assert [(r["revision"], r["index"], r["raw_index"], r["kind"]) for r in rows] == [
        (1, 1, 0, "fresh"), (1, 2, 2, "followup"), (2, 1, 1, "resume"), (2, 2, 3, "followup")]
    assert [(r["growth"], r["gap"], r["reset"]) for r in rows] == [
        (0, 0, 60), (10, 0, 0), (0, 100, 0), (40, 10, 0)]
    assert rows[-1] == dict(revision=2, index=2, raw_index=3, kind="followup", input=140,
                            cached=90, uncached=50, output=2, growth=40, gap=10, reset=0)
    for r in rows:
        assert r["growth"] + r["gap"] + r["reset"] == r["uncached"] == r["input"] - r["cached"]


def test_compaction_precedes_duplicate_snapshots_and_survives_end_of_turn():
    turns = _turns()
    turns[0].update(compactions=2, compaction_offsets=[0, 3])
    turns[1].update(compactions=2, compaction_offsets=[2, 2])
    rows = requests(turns)
    assert [r["kind"] for r in rows] == ["compact", "followup", "compact", "compact"]
    assert [r["reset"] for r in rows] == [60, 0, 100, 50]


def test_new_thread_resets_counters_and_discards_previous_thread_markers():
    first, second = _turns()
    second.update(compactions=1, compaction_offsets=[4])
    assert requests([first, second, dict(first, revision=3)])[-2]["kind"] == "fresh"


@pytest.mark.parametrize("changes", [
    {"revision": 3}, {"verified": False}, {"failure": "private"}, {"turn_cwd_matches": False},
    {"prior_prefix_matches": 1}, {"new_session": True}, {"resume_requested": False}, {"started": False},
    {"usage_basis": "resume_unverified"}, {"cli_usage": None}, {"cli_usage": _usage(240, 90, 3)},
    {"usage": _usage(240, 91, 3)}, {"usage": dict(_usage(240, 90, 3), uncached_input_tokens=0)},
    {"total_token_usage": []}, {"last_request_input_tokens": 1},
    {"compactions": 1}, {"compactions": 1, "compaction_offsets": [True]},
    {"compactions": 1, "compaction_offsets": [5]}, {"compactions": 2, "compaction_offsets": [2, 0]},
])
def test_reject_inconsistent_evidence_without_exposing_report_data(changes):
    turns = _turns()
    turns[-1].update(changes)
    with pytest.raises(ValueError, match="^unverified Work cache telemetry$"):
        requests(turns)


@pytest.mark.parametrize("bad", [[100, 0, True], [100, 101, 1], [99, 0, 1], [-1, 0, 1], None])
def test_reject_invalid_distinct_usage_and_missing_predecessor(bad):
    turns = _turns()
    turns[1]["last_token_usage"][1] = bad
    with pytest.raises(ValueError):
        requests(turns)
    with pytest.raises(ValueError):
        requests([dict(_turns()[1], revision=1)])
