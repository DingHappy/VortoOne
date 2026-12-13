"""Offline L06 report checks. These fixtures contain no native thread data."""
import json

import pytest

from evals.work.lifecycle import summarize


def _turns(n=20):
    return [{"revision": i, "verified": True,
             "usage_basis": "cli_fresh" if i == 1 else "verified_cumulative_delta",
             "usage": {"input_tokens": 100 * i, "cached_input_tokens": 20, "output_tokens": i,
                       "uncached_input_tokens": 100 * i - 20},
             "cli_usage": {"input_tokens": 123456789},
             "events": {"command": i}, "compactions": int(i in (6, 20)),
             "last_token_usage": [[50, 10, 2, 1, 52], [10 * i, 10, i, None, None]],
             "last_request_input_tokens": 10 * i, "context_window": 1000, "private": "do not export"}
            for i in range(1, n + 1)]


def test_checkpoints_have_separate_totals_and_weighted_ratios():
    report = summarize(_turns(), 20)
    assert "do not export" not in json.dumps(report, allow_nan=False)
    assert report["verified_rounds"] == report["rounds"] == 20
    assert list(report["cumulative"]) == ["5", "10", "20"]
    assert list(report["segments"]) == ["1-5", "6-10", "11-20"]
    assert report["segments"]["1-5"] == report["cumulative"]["5"]
    assert report["cumulative"]["10"]["totals"]["input_tokens"] == 5500
    assert report["cumulative"]["20"]["totals"]["compactions"] == 2
    second = report["segments"]["6-10"]
    assert second["rounds"] == 5
    assert second["totals"] == {"input_tokens": 4000, "cached_input_tokens": 100, "uncached_input_tokens": 3900,
                                "output_tokens": 40, "commands": 40, "compactions": 1}
    assert second["per_turn"] == {k: v / 5 for k, v in second["totals"].items()}
    assert second["cache_ratio"] == 100 / 4000
    assert second["last_request_input_tokens"] == 100 and second["context_ratio"] == 0.1
    assert report["segments"]["11-20"]["per_turn"]["commands"] == 15.5


@pytest.mark.parametrize("bad", [{"verified": False}, {"failure": "timeout"}, {"revision": 6}, {"revision": 8}])
def test_partial_failed_or_truncated_scenario_stops_before_next_window(bad):
    turns = _turns()
    turns[6].update(bad)
    report = summarize(turns, 20)
    assert report["verified_rounds"] == 6 and list(report["cumulative"]) == ["5"]
    assert list(report["segments"]) == ["1-5"]
    assert summarize(turns[:4], 5)["segments"] == {}
    assert summarize(turns, 5)["verified_rounds"] == 5


def test_missing_or_unverified_measurements_do_not_borrow_cli_totals_or_mask_later_windows():
    turns = _turns(10)
    turns[1]["usage_basis"] = "resume_unverified"
    turns[2]["events"] = {}
    del turns[3]["compactions"]
    report = summarize(turns, 10)
    for point in ("5", "10"):
        window = report["cumulative"][point]
        assert window["cache_ratio"] is None
        assert all(v is None for v in window["totals"].values())
        assert all(v is None for v in window["per_turn"].values())
    assert report["segments"]["6-10"]["totals"]["input_tokens"] == 4000


def test_unavailable_metrics_stay_independent_and_no_fallback_to_previous_request():
    turns = _turns(5)
    turns[0]["usage"]["cached_input_tokens"] = 101
    turns[1]["events"]["command"] = True
    turns[-1]["last_token_usage"][-1][0] = None
    del turns[-1]["context_window"], turns[-1]["last_request_input_tokens"]
    window = summarize(turns, 5)["cumulative"]["5"]
    assert window["totals"]["input_tokens"] == 1500 and window["totals"]["output_tokens"] == 15
    assert window["totals"]["commands"] is window["totals"]["uncached_input_tokens"] is None
    assert window["totals"]["compactions"] == 0
    assert window["cache_ratio"] is window["context_ratio"] is window["last_request_input_tokens"] is None
