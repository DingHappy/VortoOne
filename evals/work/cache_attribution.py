"""Reconcile a single Work's redacted CLI counters and decompose uncached input by request."""

_KEYS = ("input_tokens", "cached_input_tokens", "output_tokens")


def _require(valid):
    if not valid:
        raise ValueError("unverified Work cache telemetry")


def _count(n):
    _require(type(n) is int and 0 <= n < 2**63)
    return n


def _triple(values):
    _require(isinstance(values, list) and len(values) >= 3)
    numbers = [_count(n) for n in values[:3]]
    _require(numbers[1] <= numbers[0])
    return numbers


def _usage(report):
    _require(isinstance(report, dict))
    numbers = _triple([report.get(key) for key in _KEYS])
    _require(_count(report.get("uncached_input_tokens")) == numbers[0] - numbers[1])
    return numbers


def _resumed(turn, revision):
    _require(isinstance(turn, dict) and _count(turn.get("revision")) == revision
             and turn.get("verified") is True and turn.get("started") is True
             and not turn.get("failure") and turn.get("turn_cwd_matches") is True)
    resumed = turn.get("resumed_session")
    _require(type(resumed) is bool and turn.get("resume_requested") is resumed
             and turn.get("new_session") is (not resumed))
    if resumed:
        _require(revision > 1 and turn.get("prior_prefix_matches") is True
                 and turn.get("usage_basis") == "verified_cumulative_delta")
    else:
        _require(turn.get("usage_basis") == "cli_fresh")
    return resumed


def requests(turns: list[dict]) -> list[dict]:
    """Return one row per positive cumulative change, never a row for a repeated snapshot.

    Growth and gap partition uncached input above and within the preceding request's
    input length. Length alone cannot prove a common prompt prefix or a cache eviction.
    The first request of a thread or after compaction has no comparable predecessor.
    """
    _require(isinstance(turns, list) and turns)
    result = []
    total = [0, 0, 0]
    prior_size = 0
    compacted = False
    for revision, turn in enumerate(turns, 1):
        resumed = _resumed(turn, revision)
        if not resumed:
            total = [0, 0, 0]
            compacted = False
        start = total
        totals, latest = turn.get("total_token_usage"), turn.get("last_token_usage")
        _require(isinstance(totals, list) and isinstance(latest, list) and len(totals) == len(latest))
        offsets = turn.get("compaction_offsets", [])
        _require(isinstance(offsets, list) and _count(turn.get("compactions")) == len(offsets)
                 and all(_count(i) <= len(totals) for i in offsets) and offsets == sorted(offsets))
        # Offsets count raw snapshots, including duplicates. Keep an end marker across resumes.
        boundaries = set(offsets)
        index = 0
        for raw_index, (cumulative, last) in enumerate(zip(totals, latest)):
            compacted |= raw_index in boundaries
            updated = _triple(cumulative)
            if updated == total:
                continue
            step = _triple(last)
            _require(updated == [a + b for a, b in zip(total, step)])
            total = updated
            size, cached, output = step
            kind = "followup" if index else ("resume" if resumed else "fresh")
            if compacted:
                kind = "compact"
            uncached = size - cached
            reset = uncached if kind in ("fresh", "compact") else 0
            gap = 0 if kind in ("fresh", "compact") else max(0, min(prior_size, size) - cached)
            index += 1
            result.append(dict(revision=revision, index=index, raw_index=raw_index, kind=kind,
                               input=size, cached=cached, uncached=uncached, output=output,
                               growth=uncached - reset - gap, gap=gap, reset=reset))
            prior_size, compacted = size, False
        compacted |= len(totals) in boundaries
        _require(index and _count(turn.get("last_request_input_tokens")) == prior_size)
        _require(_usage(turn.get("usage")) == [a - b for a, b in zip(total, start)])
        if resumed or "cli_usage" in turn:
            _require(_usage(turn.get("cli_usage")) == total)
    return result
