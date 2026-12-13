"""L07 CLI and one-turn intervention. No calls leave the test process."""
import json
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

from evals.work import codex
from tests.unit.work_eval import live_codex as probe


def test_only_native_compaction_markers_are_counted():
    lines = [{"type": "event_msg", "payload": {"type": "token_count", "info": {}}},
             {"type": "response_item", "payload": {"type": "compacted", "message": "private"}},
             {"type": "compacted", "payload": {"message": "private"}},
             {"type": "event_msg", "payload": {"type": "token_count", "info": {}}}]
    events = probe._token_events("\n".join(map(json.dumps, lines)).encode(), ".", "fixture")
    assert events["compaction_offsets"] == [1] and "private" not in json.dumps(events)


def test_l07_requires_an_explicit_strategy_and_never_changes_all(monkeypatch):
    monkeypatch.setattr(codex, "_run", lambda *_: pytest.fail("unexpected child"))
    assert codex.DEVELOPMENT not in codex.CASES
    assert codex.main(["--case", "L07", "--strategy", "compact"]) == 0
    for args in ("--case L07", "--case all --strategy rotate", "--case L07 --strategy rotate --rounds 5",
                 "--case L07 --strategy rotate --expect-session fresh", "--case L07 --strategy compact --rotate-after 5"):
        with pytest.raises(SystemExit):
            codex.main(["--live", *args.split()])


@pytest.mark.skipif(sys.platform == "win32", reason="Locked personal Codex runner requires POSIX")
@pytest.mark.parametrize("strategy", codex.STRATEGIES)
def test_strategy_summarizes_equal_stages_without_partial_completion(tmp_path, monkeypatch, strategy):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.delenv("VORTOONE_WORKER_HOME", raising=False)
    monkeypatch.setattr(codex.tempfile, "gettempdir", lambda: str(tmp_path))
    out = tmp_path / "report.json"

    def run(args, case):
        assert args.expect_session == "resume" and args.strategy == strategy and case == "L07"
        return {"status": "fail", "turns": [{"revision": n, "verified": True} for n in range(1, 5)]}

    monkeypatch.setattr(codex, "_run", run)
    assert codex.main(["--live", "--case", "L07", "--strategy", strategy, "--out", str(out)]) == 1
    summary = json.loads(out.read_text())["results"]["L07"]["lifecycle"]
    assert summary["rounds"] == 6 and summary["verified_rounds"] == 4
    assert list(summary["segments"]) == ["1-3"] and list(summary["cumulative"]) == ["3"]


@pytest.mark.asyncio
async def test_native_compaction_is_bound_to_one_verified_resume(tmp_path):
    calls = []

    async def original(_, argv, env, **kwargs):
        calls.append(argv)

    thread = str(uuid4())
    workers = SimpleNamespace(_run_worker_process=original)
    home = str(tmp_path)
    env = {"HOME": home, "CODEX_HOME": home}
    command = ["codex", "exec", "--strict-config", "resume", thread, "-"]
    context = {"last_request_input_tokens": 25_000}
    turn = {}
    with probe.compact_once(workers, turn, context, tmp_path, thread):
        await workers._run_worker_process(None, command, env, durable_codex_session=thread)
        with pytest.raises(probe.Rejected, match="invalid_compact_boundary"):
            await workers._run_worker_process(None, command, env, durable_codex_session=thread)
    assert calls == [command[:-3] + ["-c", "model_auto_compact_token_limit=23750",
                                    "-c", 'model_auto_compact_token_limit_scope="total"'] + command[-3:]]
    assert thread not in json.dumps(turn) and turn["compact_limit"] == 23750
    assert workers._run_worker_process is original


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["home", "codex_home", "missing", "small", "argument", "session"])
async def test_intervention_errors_never_reach_a_worker(tmp_path, bad):
    workers = SimpleNamespace(_run_worker_process=lambda *_: pytest.fail("unexpected invocation"))
    thread = str(uuid4())
    turn = {}
    prior = {"last_request_input_tokens": {"missing": None, "small": 10}.get(bad, 25_000)}
    env = {"HOME": str(tmp_path), "CODEX_HOME": str(tmp_path)}
    if bad in ("home", "codex_home"):
        env[bad.upper()] = "unrelated"
    argv = ["codex", "exec", "resume", "other" if bad == "argument" else thread, "-"]
    with probe.compact_once(workers, turn, prior, tmp_path, thread):
        with pytest.raises(probe.Rejected, match="invalid_compact_boundary"):
            await workers._run_worker_process(None, argv, env, durable_codex_session=None if bad == "session" else thread)
    assert turn == {"failure": "invalid_compact_boundary"}
