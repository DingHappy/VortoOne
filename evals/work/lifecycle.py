"""Aggregate verified L06 deliveries without treating missing telemetry as zero."""

_BASES = {"cli_fresh", "verified_cumulative_delta"}


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _metrics(turn):
    verified = turn.get("usage_basis") in _BASES
    usage = (turn.get("usage") or {}) if verified else {}
    total, cached = (_count(usage.get(key)) for key in ("input_tokens", "cached_input_tokens"))
    if total is not None and cached is not None and cached > total:
        cached = None
    uncached = total - cached if total is not None and cached is not None else None
    return {"input_tokens": total, "cached_input_tokens": cached, "uncached_input_tokens": uncached,
            "output_tokens": _count(usage.get("output_tokens")),
            "commands": _count((turn.get("events") or {}).get("command")),
            "compactions": _count(turn.get("compactions")) if verified else None}


def _window(turns):
    rows = [_metrics(turn) for turn in turns]
    totals = {}
    for key in rows[0]:
        values = [row[key] for row in rows]
        totals[key] = sum(values) if None not in values else None
    total, cached = totals["input_tokens"], totals["cached_input_tokens"]
    end = turns[-1]
    requests = end.get("last_token_usage") if end.get("usage_basis") in _BASES else None
    last = requests[-1] if isinstance(requests, list) and requests else None
    size = _count(last[0]) if isinstance(last, list) and last else None
    limit = _count(end.get("context_window")) or None
    return {
        "rounds": len(rows), "totals": totals,
        "per_turn": {k: v / len(rows) if v is not None else None for k, v in totals.items()},
        "cache_ratio": cached / total if total and cached is not None else None,
        "last_request_input_tokens": size, "context_window": limit,
        "context_ratio": size / limit if limit and size is not None else None,
    }


def summarize(turns, rounds):
    """Report only complete checkpoints in the contiguous prefix of successful revisions."""
    verified = []
    for turn in turns:
        revision = turn.get("revision")
        if (len(verified) >= rounds or type(revision) is not int or revision != len(verified) + 1
                or turn.get("verified") is not True or turn.get("failure")):
            break
        verified.append(turn)
    cumulative, segments = {}, {}
    for start, end in ((1, 5), (6, 10), (11, 20)):
        if end > len(verified):
            break
        cumulative[str(end)] = _window(verified[:end])
        segments[f"{start}-{end}"] = _window(verified[start - 1:end])
    return {"rounds": rounds, "verified_rounds": len(verified), "cumulative": cumulative, "segments": segments}
