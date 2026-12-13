"""Offline L07 channel deliveries across a checkout workflow and a session boundary."""
import asyncio
from collections import Counter
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

from tests.unit.test_work_lifecycle import (
    _append_record, _check_progress, _isolated_home, _offline_settings, _run_isolated,
)


@pytest.mark.skipif(os.name != "posix", reason="Work continuation requires POSIX private directories")
@pytest.mark.parametrize("strategy", ["continue", "rotate", "compact", "full", "cache-session", "cache-auto", "cache-full"])
def test_checkout_development(tmp_path, isolated_personal_codex_git, strategy):
    _run_isolated(tmp_path, isolated_personal_codex_git, "tests.unit.test_work_development_flow", strategy)


async def _exercise(root, monkeypatch, strategy):
    from src.agents import external_workers as workers
    from tests.unit.work_eval import checkout_flow as flow, live_codex as probe

    settings = _offline_settings(monkeypatch)
    calls, result, ages = [], {}, Counter()
    if strategy.startswith("cache-"):
        background = strategy
        strategy = {"cache-session": "compact", "cache-auto": "rotate", "cache-full": "continue"}[background]
    else:
        background = "full" if strategy == "full" else "auto"
        strategy = "continue" if strategy == "full" else strategy
    increment = {"input_tokens": 20000, "cached_input_tokens": 19890, "output_tokens": 15}

    async def process(worker, argv, env, **kwargs):
        # Observe the real intervention without running the CLI.
        return "model_auto_compact_token_limit=19000" in argv

    monkeypatch.setattr(workers, "_run_worker_process", process)

    async def run(prompt, cwd, *, execution_ref, on_snapshot, model, reasoning_effort,
                  resume_session_id=None, work_profile=None, **kwargs):
        receipt, publish = workers._worker_run("codex", execution_ref, on_snapshot)
        receipt.session_id = resume_session_id or str(uuid4())
        receipt.resolved_model, receipt.resolved_effort = model, reasoning_effort
        receipt.started = True
        receipt.observed_at += 0.001
        publish()
        revision = len(calls) + 1
        runtime = work_profile.runtime
        assert runtime.resolve().is_relative_to(root / ".vortoone" / "staff" / "channel-codex")
        before = {name: Path(cwd, name).read_text() for name in flow.FILES}
        assert before == flow.expected(revision - 1)
        after = flow.expected(revision)
        path, lines = flow.check(after, revision)[-1]
        assert path == flow.TARGETS[revision - 1] and path in prompt
        Path(cwd, path).write_text(after[path])
        calls.append(SimpleNamespace(thread=receipt.session_id, runtime=runtime, cwd=cwd))
        ages[receipt.session_id] += 1
        receipt.usage = {key: value * ages[receipt.session_id] for key, value in increment.items()}
        compact = await workers._run_worker_process(
            "codex", ["codex", "exec", "resume", resume_session_id, "-"],
            {"HOME": str(runtime), "CODEX_HOME": str(runtime)}, durable_codex_session=resume_session_id,
        ) if resume_session_id else False
        _append_record(runtime, receipt.session_id, cwd, receipt.usage, increment, compact=compact)
        receipt.exit_code, receipt.final_text = 0, f"已修改。\n【对应】0 {path}:{lines.start}"
        receipt.observed_at += 0.001
        publish()
        return receipt

    monkeypatch.setattr(workers, "run_personal_codex", run)
    repo = probe.project(root, "L07")
    await asyncio.wait_for(probe.scenario("L07", repo, settings, result, 120, "resume",
                                          strategy=strategy, background=background), 120)
    _check_progress(root, calls)
    turns = result["turns"]
    assert len(turns) == len({call.cwd for call in calls}) == len({turn["commit"] for turn in turns}) == 6
    assert result["rotation_applied"] == (strategy == "rotate")
    assert all(turn["stale_http"] == 409 for turn in turns[1:])
    for n, (turn, call) in enumerate(zip(turns, calls), 1):
        fresh = n == 1 or (n == 4 and strategy == "rotate")
        if n > 1:
            assert (call.thread != calls[n - 2].thread) == (call.runtime != calls[n - 2].runtime) == fresh
        assert turn["new_session"] == fresh and turn["resumed_session"] != fresh
        assert turn["turn_cwd_matches"] and turn["usage"] == dict(increment, uncached_input_tokens=110)
        assert turn["usage_basis"] == ("cli_fresh" if fresh else "verified_cumulative_delta")
        assert turn["content_matches"] and len(turn["matched_lines"]) == n
        context = turn["context"]
        if background.startswith("cache-"):
            assert len(turn["boundaries"]) == len(turn["total_token_usage"])
            minimal = background == "cache-session" and n in (2, 3, 6)
            assert context["session_only"] == minimal
            assert bool(context["team_bytes"]) != minimal
            if minimal:
                assert context["project_utf8_bytes"] == context["assignment_background_bytes"] == 0
                continue
        assert 0 < context["project_utf8_bytes"] <= 3072
        assert context["target_snapshot_count"] == context["current_snapshot_count"] == 1
        resend = fresh or background in ("full", "cache-full", "cache-session") or (strategy == "compact" and n in (4, 5))
        assert context["reference_excerpts"] == 1
        assert context["reference_full"] == int(resend)
        assert context["reference_reused"] == int(not resend)
        assert (context["project_utf8_bytes"] > 1500) == resend
    assert result["strategy_verified"]
    assert result["main_unchanged"] and result["accepted"] and result["review_http"] == 200


if __name__ == "__main__":
    home = _isolated_home()
    with pytest.MonkeyPatch.context() as patches:
        asyncio.run(_exercise(home, patches, sys.argv[1]))
