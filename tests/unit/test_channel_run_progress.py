"""A channel question has its own observed timing even when it never creates a Work."""

import asyncio
import time
from datetime import datetime, timedelta
from uuid import uuid4

from src.agents.external_workers import WorkerRun, _worker_run, fold_event, parse_codex_event
from src.web import app_channel_agents
from src.workflow.board.store import Board
from src.workflow.staff.channel_progress import reply_progress, run_progress
from tests.unit.test_channel_active_runs import _task
from tests.unit.test_channel_agents_answer import (  # noqa: F401
    _agent_replies, _client, _say, _tasks, _until, home, team,
)
from tests.unit.test_channel_codex_consult import dev  # noqa: F401
from tests.unit.test_codex_in_channels import _local_owner
from tests.unit.test_delivery_cards import project  # noqa: F401


def _utc(text):
    stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    assert stamp.utcoffset() == timedelta(0)
    return stamp


async def test_consult_progress_is_bounded_by_dispatch_and_recorded_on_the_reply(team, dev, monkeypatch):
    preparing, proceed = asyncio.Event(), asyncio.Event()
    waiting, answer = asyncio.Event(), asyncio.Event()
    execute = team.service.execute
    native = str(uuid4())

    async def hold_preparation(*args):
        preparing.set()
        await proceed.wait()
        return await execute(*args)

    async def consult(prompt, cwd, **kwargs):
        # No engine callbacks. The dispatcher knows we are waiting, but cannot infer an output time.
        waiting.set()
        await answer.wait()
        return WorkerRun("codex", session_id=native, final_text="登录说明在 app.txt", exit_code=0)

    monkeypatch.setattr(team.service, "execute", hold_preparation)
    monkeypatch.setattr("src.agents.external_workers.run_personal_codex", consult)
    endpoint = f"{team.channel}/active-runs"
    async with _local_owner(team) as owner, _client(team, team.member) as reader:
        slots = [await team.service.runner.reserve_direct_slot() for _ in range(3)]
        try:
            sent = await _say(owner, team, "@alex 登录说明在哪里？", clientId="question")
            [queued] = (await reader.get(endpoint)).json()["runs"]
            slots.pop()()
            await asyncio.wait_for(preparing.wait(), 20)
            [dispatched] = (await reader.get(endpoint)).json()["runs"]
            proceed.set()
            await asyncio.wait_for(waiting.wait(), 20)
            [pending] = (await reader.get(endpoint)).json()["runs"]
        finally:
            for release in slots:
                release()
            proceed.set()
            answer.set()
        [reply] = await _until(lambda: _agent_replies(team, team.member, sent["id"]), timeout=30)
        assert (await reader.get(endpoint)).json()["runs"] == []
        assert (await _say(owner, team, "@alex 登录说明在哪里？", clientId="question"))["id"] == sent["id"]
        app_channel_agents.sweep(team.root)
        [reread] = _agent_replies(team, team.owner, sent["id"])

    assert not Board(team.root).issues() and len(_tasks(team)) == 1
    for row in queued, dispatched, pending:
        assert row["triggerMessageId"] == sent["id"] and row["agentId"] == dev
        assert "projectWork" not in row and "登录说明" not in str(row) and team.root not in str(row)
    assert queued["startedAt"] is None and queued["status"] == "queued"
    queued_at = queued["runProgress"]["queuedAt"]
    assert queued["runProgress"] == {"phase": "queued", "queuedAt": queued_at}
    dispatched_at = dispatched["startedAt"]
    assert _utc(queued_at) < _utc(dispatched_at)
    for row, phase in ((dispatched, "preparing"), (pending, "waiting")):
        assert row["status"] == "running" and row["startedAt"] == dispatched_at
        assert row["runProgress"] == {"phase": phase, "queuedAt": queued_at, "dispatchedAt": dispatched_at}
    assert native not in str(reply) and team.root not in str(reply)
    result = reply["meta"]["runProgress"]
    assert reply["id"] == reread["id"] and result == reread["meta"]["runProgress"]
    assert result == {"phase": "replied", "queuedAt": queued_at, "dispatchedAt": dispatched_at,
                      "finishedAt": result["finishedAt"], "repliedAt": result["repliedAt"]}
    assert _utc(dispatched_at) <= _utc(result["finishedAt"]) <= _utc(result["repliedAt"]) == _utc(reply["createdAt"])


async def test_cancel_before_dispatch_has_no_invented_worker_or_start_time(team):
    team.seen.release = asyncio.Event()
    async with _client(team) as owner:
        first = await _say(owner, team, "@helper 帮我总结")
        await _until(lambda: team.seen.prompts)
        try:
            second = await _say(owner, team, "@helper 分析另一件事")
            [waiting] = await _until(lambda: [t for t in _tasks(team) if t.status == "queued"])
            assert (await owner.post(f"{team.base}/runs/{waiting.id}/cancel", json={})).status_code == 204
            [stopped] = await _until(lambda: _agent_replies(team, team.member, second["id"]))
        finally:
            team.seen.release.set()
        await _until(lambda: _agent_replies(team, team.member, first["id"]))

    assert len(team.seen.prompts) == 1
    assert stopped["meta"]["replyTo"] == second["id"]
    result = stopped["meta"]["runProgress"]
    assert result["phase"] == "cancelled"
    assert set(result) == {"phase", "queuedAt", "finishedAt", "repliedAt"}
    assert _utc(result["queuedAt"]) <= _utc(result["finishedAt"]) <= _utc(result["repliedAt"])
    assert result["repliedAt"] == stopped["createdAt"]


async def test_channel_observes_live_engine_boundaries_but_never_private_execution_details(team, dev, monkeypatch):
    native, snapshots = str(uuid4()), []

    async def consult(prompt, cwd, *, execution_ref, on_snapshot, **kwargs):
        run, publish = _worker_run("codex", execution_ref, on_snapshot)

        async def capture():
            publish()
            [row] = (await reader.get(f"{team.channel}/active-runs")).json()["runs"]
            snapshots.append(row)

        run.session_id, run.started = native, True
        run.observed_at = run.engine_started_at = time.time()
        item = {"type": "command_execution", "command": "cat /private/worker-only.txt"}
        [start] = parse_codex_event({"type": "item.started", "item": item})
        fold_event(run, start)
        await capture()
        [end] = parse_codex_event({"type": "item.completed", "item": {**item, "exit_code": 0}})
        fold_event(run, end)
        await capture()
        run.final_text, run.exit_code = "已读完", 0
        run.observed_at = run.engine_finished_at = time.time()
        await capture()
        return run

    monkeypatch.setattr("src.agents.external_workers.run_personal_codex", consult)
    async with _local_owner(team) as owner, _client(team, team.member) as reader:
        sent = await _say(owner, team, "@alex 说明文件在哪里？")
        [reply] = await _until(lambda: _agent_replies(team, team.member, sent["id"]), timeout=30)

    for secret in (native, "worker-only.txt", team.root, "说明文件在哪里"):
        assert secret not in str(snapshots) and secret not in str(reply)
    live, output, finishing = [row["runProgress"] for row in snapshots]
    result = reply["meta"]["runProgress"]
    assert [p["phase"] for p in (live, output, finishing, result)] == ["running", "running", "finishing", "replied"]
    assert "firstOutputAt" not in live and "engineFinishedAt" not in output
    [action] = live["activities"]
    assert action["kind"] == "reading" and action["state"] == "active"
    assert result["activities"] == finishing["activities"] == output["activities"] == [
        {"kind": "reading", "state": "completed", "at": result["firstOutputAt"]}]
    assert result["engineStartedAt"] == live["engineStartedAt"]
    assert result["firstOutputAt"] == output["firstOutputAt"]
    assert result["engineFinishedAt"] == finishing["engineFinishedAt"]
    order = ("queuedAt", "dispatchedAt", "engineStartedAt", "firstOutputAt", "engineFinishedAt", "finishedAt", "repliedAt")
    stamps = [_utc(result[name]) for name in order]
    assert stamps == sorted(stamps)

    # Re-delivery after restart cannot replace a committed receipt with a partial observation.
    monkeypatch.setattr("src.workflow.staff.executions.process_instance", lambda _: "new-instance")
    [original] = _tasks(team)
    assert "engineStartedAt" not in run_progress(original)
    repeated = app_channel_agents.deliver(team.root, original)
    assert repeated["id"] == reply["id"] and repeated["meta"]["runProgress"] == result


def test_only_current_round_events_and_public_fields_can_contribute_to_the_timeline():
    task = _task("task-legacy", status="running")
    task.created = "2026-04-30T08:00:00Z"
    assert run_progress(task) == {"phase": "preparing"}
    queued = "2026-05-10T09:00:00.012345Z"
    started = "2026-05-10T09:00:00.099000Z"
    task.collaboration.update(round=2, messages=[
        {"kind": "started", "round": 1, "created": task.created},
        {"kind": "failed", "round": 1, "created": "2026-04-30T08:02:00Z"},
        {"kind": "retried", "round": 2, "created": queued},
        {"kind": "started", "round": 2, "created": started},
    ])
    task.status = "blocked"
    assert run_progress(task) == {"phase": "blocked", "queuedAt": queued, "dispatchedAt": started}
    task.status = "interrupted"
    assert "finishedAt" not in run_progress(task)
    dirty = {"phase": "interrupted", "queuedAt": queued, "prompt": "private", "sessionId": "secret",
             "engineStartedAt": "not a time", "firstOutputAt": task.created, "repliedAt": "invented"}
    assert reply_progress(dirty, started) == {"phase": "interrupted", "queuedAt": queued, "repliedAt": started}
    assert reply_progress({"phase": "running"}, started) is None
