"""Offline real channel, Work, Git and review flow. Only the Codex CLI is synthetic."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest


@pytest.mark.skipif(os.name != "posix", reason="Work continuation requires POSIX private directories")
@pytest.mark.parametrize("rounds,rotate_after", [(20, 0), (10, 5)], ids=["continuous", "rotate-after-5"])
def test_work_session_lifecycle(tmp_path, isolated_personal_codex_git, rounds, rotate_after):
    _run_isolated(tmp_path, isolated_personal_codex_git, "tests.unit.test_work_lifecycle", rounds, rotate_after)


def _run_isolated(tmp_path, isolated_personal_codex_git, module, *args):
    # Use the same isolation as the live runner, but never inherit a login directory or API key.
    root = tmp_path.resolve() / "work-codex-offline"
    root.mkdir(mode=0o700)
    isolated_personal_codex_git.write_text("[user]\n name = Tester\n email = tester@example.invalid\n")
    env = {"PATH": os.environ["PATH"], "HOME": str(root), "CODEX_HOME": str(root / "unused"),
           "TMPDIR": str(root), "XDG_CONFIG_HOME": str(root), "PYTHON_DOTENV_DISABLED": "1",
           "PYTHONNOUSERSITE": "1", "VORTOONE_API_TOKEN": uuid4().hex, "VORTOONE_STATE_DIR_MIGRATION": "off"}
    command = [sys.executable, "-B", "-m", module, *map(str, args)]
    subprocess.run(command, env=env, check=True, cwd=Path(__file__).resolve().parents[2], timeout=150)


def _append_record(runtime, session, cwd, total, last, *, compact=False):
    # Exercise production sealing and the eval's cumulative-usage checks on a real temporary file.
    sessions = runtime / "sessions"
    sessions.mkdir(mode=0o700, exist_ok=True)
    path = sessions / f"rollout-offline-{session}.jsonl"
    info = {"total_token_usage": total, "last_token_usage": last}
    rows = []
    ordinal = path.read_bytes().count(b"\n") if path.exists() else 0
    if not ordinal:
        rows.append(("session_meta", {"id": session}))
    rows.extend([("event_msg", {"type": "task_started"}), ("turn_context", {"cwd": str(cwd)})])
    if compact:
        rows.append(("compacted", {}))
    rows.extend([("event_msg", {"type": "token_count", "info": info}), ("event_msg", {"type": "task_complete"})])
    with path.open("a", encoding="utf-8") as stream:
        for i, (kind, body) in enumerate(rows, ordinal):
            frame = {"timestamp": "2026-12-13T11:02:03.000Z", "ordinal": i, "type": kind, "payload": body}
            print(json.dumps(frame, separators=(",", ":")), file=stream)
    path.chmod(0o600)


def _check_progress(root, calls):
    # A process timeout may leave only this checkpoint. It must describe completed turns only.
    raw = (root / "progress.json").read_text(encoding="utf-8")
    assert str(root) not in raw and all(call.thread not in raw for call in calls)
    turns = json.loads(raw)["turns"]
    assert len(turns) == len(calls)
    assert all(turn["verified"] and "diagnostics" not in turn for turn in turns)


def _offline_settings(monkeypatch):
    from src.agents import codex_work_runtime, external_workers as workers

    settings = {"model": "gpt-6.3-astra", "effort": "high"}
    monkeypatch.setattr(workers, "personal_codex_status", lambda: "ready")
    monkeypatch.setattr(workers, "personal_codex_models", lambda: [
        {"id": settings["model"], "label": "Offline", "efforts": ["high"], "defaultEffort": "high"}])
    monkeypatch.setattr(workers, "personal_codex_default", lambda models=None: settings.copy())
    monkeypatch.setattr(workers, "_personal_codex_exec_binary", lambda: pytest.fail("No real CLI in offline test"))
    monkeypatch.setattr(codex_work_runtime, "prepare_runtime", lambda runtime, cwd: "0.172.0:fixture")
    return settings


async def _exercise(root, monkeypatch, rounds, rotate_after):
    from src.agents import external_workers as workers
    from src.workflow.staff.codex_channel_sessions import session_for_task
    from src.workflow.tasks.tasks import TaskLedger
    from tests.unit.work_eval import live_codex as probe

    settings = _offline_settings(monkeypatch)
    calls, result = [], {}
    increment = {"input_tokens": 100, "cached_input_tokens": 40, "output_tokens": 10}

    async def run(prompt, cwd, *, execution_ref, on_snapshot, model, reasoning_effort,
                  resume_session_id=None, work_profile=None, **kwargs):
        receipt, publish = workers._worker_run("codex", execution_ref, on_snapshot)
        receipt.session_id = resume_session_id or str(uuid4())
        receipt.resolved_model, receipt.resolved_effort = model, reasoning_effort
        receipt.started = True
        receipt.observed_at += 0.001
        publish()
        runtime = work_profile.runtime
        assert runtime.resolve().is_relative_to(root / ".vortoone" / "staff" / "channel-codex")
        source = Path(cwd, "flags.py")
        if calls:
            _check_progress(root, calls)
        calls.append(SimpleNamespace(task=execution_ref.task_id, thread=receipt.session_id, runtime=runtime,
                                     cwd=cwd, initial=source.read_text(), resumed=resume_session_id,
                                     rotated=result.get("rotation_applied")))
        number = len(calls)
        assert f"FEATURE_{number:02d} 从 False 改为 True" in prompt
        source.write_text(probe.lifecycle_flags(number))
        # Like the CLI, count per actual native thread without consulting the expected schedule.
        age = sum(call.thread == receipt.session_id for call in calls)
        receipt.usage = {key: value * age for key, value in increment.items()}
        _append_record(runtime, receipt.session_id, cwd, receipt.usage, increment)
        receipt.exit_code, receipt.final_text = 0, f"已修改。\n【对应】0 flags.py:{number + 1}"
        receipt.observed_at += 0.001
        publish()
        return receipt

    monkeypatch.setattr(workers, "run_personal_codex", run)
    repo = probe.project(root, "L06")
    try:
        scenario = probe.scenario("L06", repo, settings, result, 120, "resume", rounds=rounds, rotate_after=rotate_after)
        await asyncio.wait_for(scenario, 120)
    except (probe.Rejected, asyncio.TimeoutError) as error:
        turns = result.get("turns", [])
        raise AssertionError((result.get("stage"), len(turns), turns[-1] if turns else None)) from error
    turns = result["turns"]
    assert len(turns) == len(calls) == rounds
    _check_progress(root, calls)
    assert len({call.task for call in calls}) == len({call.cwd for call in calls}) == rounds
    assert len({t["commit"] for t in turns}) == rounds
    if rotate_after:
        assert result["rotation_applied"] is True and calls[rotate_after].rotated is True
        assert not any(call.rotated for call in calls[:rotate_after])
        assert calls[rotate_after].thread != calls[0].thread
        assert calls[rotate_after].runtime != calls[0].runtime
    assert all(t["stale_http"] == 409 for t in turns[1:])
    ledger = TaskLedger(str(root))
    for number, (call, turn) in enumerate(zip(calls, turns), 1):
        start = rotate_after if number > rotate_after else 0
        age = number - start
        assert (call.thread, call.runtime) == (calls[start].thread, calls[start].runtime)
        assert call.resumed == (None if age == 1 else calls[number - 2].thread)
        assert turn["new_session"] == (age == 1) and turn["resumed_session"] == (age > 1)
        assert call.initial == probe.lifecycle_flags(number - 1)
        assert session_for_task(str(root), call.task)["threadId"] == call.thread
        state = ledger.load(call.task).collaboration
        assert call.thread not in json.dumps(state)
        usage = state["execution"]["snapshot"]["result"]["usage"]
        assert (usage["input_tokens"], usage["output_tokens"]) == (100, 10)
        assert turn["content_matches"] and turn["matched_lines"] == list(range(2, number + 2))
        assert turn["turn_cwd_matches"] and turn["usage"] == dict(increment, uncached_input_tokens=60)
        assert turn["usage_basis"] == ("cli_fresh" if age == 1 else "verified_cumulative_delta")
        assert turn["total_token_usage"] == [[100 * age, 40 * age, 10 * age, None, None]]
        assert turn["last_token_usage"] == [[100, 40, 10, None, None]]
    assert result["main_unchanged"] and result["accepted"] and result["review_http"] == 200


def _isolated_home():
    home = Path.home().resolve()
    if home.name != "work-codex-offline" or os.environ.get("CODEX_HOME") != str(home / "unused") or any(home.iterdir()):
        raise SystemExit("Run this test through pytest in an empty disposable home")
    os.chdir(home)
    return home


if __name__ == "__main__":
    home = _isolated_home()
    with pytest.MonkeyPatch.context() as patches:
        asyncio.run(_exercise(home, patches, int(sys.argv[1]), int(sys.argv[2])))
