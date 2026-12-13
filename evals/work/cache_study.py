"""Offline summaries for L07's cache study. No native session access or model calls."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

from evals.work.cache_attribution import requests
from evals.work.lifecycle import summarize

MODES = ("full", "auto", "session")
STRATEGIES = ("continue", "rotate", "compact")


def schedule():
    """Reverse each strategy's three modes in the second block. No implicit live execution."""
    entries = []
    for n, (strategy, order) in enumerate((
        ("continue", "fas"), ("rotate", "asf"), ("compact", "sfa"),
        ("rotate", "fsa"), ("continue", "saf"), ("compact", "afs"),
    )):
        for code in order:
            mode = dict(zip("fas", MODES))[code]
            index = len(entries) + 1
            entries.append(dict(block=n // 3 + 1, strategy=strategy, mode=mode, index=index,
                                name=f"{index:02d}-{strategy}-{mode}"))
    return entries


def _require(ok):
    if not ok:
        raise ValueError("missing or inconsistent cache study evidence")


def _number(value):
    _require(type(value) is int and 0 <= value < 2**63)
    return value


def _audit_boundaries(turn):
    # Tool records may precede the usage event of the request that generated the
    # call. Sum over the whole turn, including duplicates, not per causal request.
    frames = turn.get("boundaries")
    if not isinstance(frames, list) or len(frames) != len(turn["total_token_usage"]):
        raise ValueError("unknown tool coverage")
    return {k: sum(_number(frame[k]) for frame in frames) for k in ("tool_bytes", "tool_results")}


def _context(turn, mode, strategy):
    c = turn["context"]
    n = turn["revision"]
    resumed = turn["resumed_session"]
    _require(resumed == (n != 1 and not (strategy == "rotate" and n == 4)))
    for key in ("vortoone_utf8_bytes", "system_utf8_bytes", "prompt_utf8_bytes", "team_bytes",
                "current_request_bytes", "project_utf8_bytes", "assignment_background_bytes", "reference_full",
                "reference_reused", "current_snapshot_count", "target_snapshot_count", "reference_excerpts"):
        _number(c[key])
    _require(c["team_bytes"] + c["assignment_background_bytes"] + c["current_request_bytes"]
             <= c["prompt_utf8_bytes"])
    if resumed:
        _require(type(c["system_unchanged"]) is bool and type(c["cwd_changed"]) is bool)
        _require(_number(c["prompt_prefix_bytes"]) <= c["prompt_utf8_bytes"])
    else:
        _require(all(c[k] is None for k in ("system_unchanged", "cwd_changed", "prompt_prefix_bytes")))
    _require(c["vortoone_utf8_bytes"] == c["prompt_utf8_bytes"] + c["system_utf8_bytes"])
    light = c["session_only"]
    _require(type(light) is bool and (not light or (resumed and mode == "session")))
    _require(c["team_bytes"] > 0 if not light else c["team_bytes"] == 0)
    _require(c["current_request_bytes"] > 0 and c["project_utf8_bytes"] <= 3072)
    _require(c["reference_full"] + c["reference_reused"] == int(not light))
    _require(c["current_snapshot_count"] == c["target_snapshot_count"] == c["reference_excerpts"] == int(not light))
    _require(c["project_utf8_bytes"] > 0 if not light else c["project_utf8_bytes"] == 0)
    _require(mode == "auto" or not c["reference_reused"])
    _require(not light or c["assignment_background_bytes"] == 0)
    history = c["assignment_background_bytes"] - c["project_utf8_bytes"]
    _require(history >= 0)
    return dict(light=light, reused=c["reference_reused"], system_bytes=c["system_utf8_bytes"],
                total_bytes=c["vortoone_utf8_bytes"], team_bytes=c["team_bytes"], project_bytes=c["project_utf8_bytes"],
                other_background_bytes=history, request_bytes=c["current_request_bytes"],
                system_same=c["system_unchanged"], cwd_changed=c["cwd_changed"],
                common_prompt_bytes=c["prompt_prefix_bytes"])


def inspect_work(raw, spec, *, head):
    """Read one redacted file. A delivery pass never rescues a mismatched intervention."""
    from tests.unit.work_eval.checkout_flow import expected

    r = json.loads(raw)["results"]["L07"]
    strategy, mode = spec["strategy"], spec["mode"]
    _require(r["source_head"] == head and r["model"] == "gpt-6.2-sol" and r["effort"] == "xhigh")
    _require(r["strategy"] == strategy and r["background"] == "cache-" + mode)
    _require(r["accepted"] is True and r["review_http"] == 200 and r["main_unchanged"] is True)
    _require(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", r["base"]) is not None)
    _require(r["rounds"] == 6 and r["expect_session"] == "resume")
    _require(r["rotation_applied"] is (strategy == "rotate"))
    turns = r["turns"]
    _require(len(turns) == len({t["commit"] for t in turns}) == 6)
    observed = requests(turns)
    _require(r["lifecycle"] == summarize(turns, 6))
    valid = all(t["compactions"] == int(strategy == "compact" and t["revision"] == 4) for t in turns)
    _require(r["strategy_verified"] is valid)
    _require(r["status"] == "pass" if valid else
             r["status"] == "fail" and r["reason"] == "unverified_intervention")
    for n, turn in enumerate(turns, 1):
        if strategy == "compact" and n == 4:
            _require(turns[2]["last_request_input_tokens"] >= 18000)
            _require(_number(turn["compact_limit"]) == turns[2]["last_request_input_tokens"] * 95 // 100)
        else:
            _require("compact_limit" not in turn)
    rows = []
    for n, turn in enumerate(turns, 1):
        if n > 1:
            _require(turn["stale_http"] == 409)
        digest = hashlib.sha256(json.dumps(expected(n), sort_keys=True).encode()).hexdigest()
        _require(turn["content_matches"] and turn["sha256"] == digest)
        _require(turn["matched_lines"] == [2, 6, 9, 5, 9, 13][:n])
        ctx = _context(turn, mode, strategy)
        planned = strategy == "compact" and n == 4
        can_reuse = bool(turn["resumed_session"] and not planned and not turns[n - 2]["compactions"])
        # Fixed team memory, static system and tracked test file throughout this fixture.
        _require(not turn["resumed_session"] or ctx["system_same"])
        _require(ctx["light"] == (mode == "session" and can_reuse))
        _require(ctx["reused"] == int(mode == "auto" and can_reuse))
        reads = turn["reference_reads"]
        tools = _audit_boundaries(turn)
        _require(isinstance(reads, dict) and _number(reads["tool_outputs"]) == tools["tool_results"])
        for key in ("tests", "failures"):
            _require(_number(reads[key + "_repeated"]) <= _number(reads[key]))
        rows.append(dict(n=n, compacted=turn["compactions"], commands=_number(turn["events"]["command"]),
                         tests=int(_number(reads["tests"]) > 0), failures=int(_number(reads["failures"]) > 0),
                         repeated=sum(int(_number(reads[k]) > 0) for k in ("tests_repeated", "failures_repeated")),
                         **ctx, **tools))
    return dict(**spec, sha256=hashlib.sha256(raw).hexdigest(), base=r["base"], strategy_verified=valid,
                requests=observed, turns=rows, limit=turns[3].get("compact_limit"))


def summarize_plan(folder):
    manifest = json.loads((folder / "schedule.json").read_text())
    _require(manifest["plan"] == schedule() and manifest["model"] == "gpt-6.2-sol" and manifest["effort"] == "xhigh")
    reports = [inspect_work((folder / (spec["name"] + ".json")).read_bytes(), spec, head=manifest["commit"])
               for spec in schedule()]
    _require(len({r["base"] for r in reports}) == 1)
    _require(len({t["team_bytes"] for r in reports for t in r["turns"] if not t["light"]}) == 1)
    return reports


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--plan", action="store_true", help="print a counterbalanced schedule, no live calls")
    group.add_argument("--reports", type=Path, help="read an existing schedule.json and 18 redacted L07 reports")
    args = parser.parse_args(argv)
    if args.plan:
        import subprocess
        head = subprocess.check_output(["git", "rev-parse", "--verify", "HEAD"], text=True,
                                       cwd=Path(__file__).resolve().parents[2]).strip()
        data = dict(commit=head, model="gpt-6.2-sol", effort="xhigh", plan=schedule())
    else:
        data = summarize_plan(args.reports)
    print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
