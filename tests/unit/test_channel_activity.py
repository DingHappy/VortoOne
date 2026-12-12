"""Only observed actions and actionable, public reasons may leave the original channel task."""

import pytest

from src.agents.backends.execution import (
    ExecutionActivity, ExecutionFailure, ExecutionProgress, ExecutionRef, ExecutionSnapshot, ExecutionState, process_instance,
)
from src.agents.external_workers import WorkerRun
from src.web import app_channel_agents
from src.workflow.staff.channel_progress import reply_progress, run_progress
from tests.unit.staff_owner_helpers import owner_action
from tests.unit.test_channel_active_runs import _task
from tests.unit.test_channel_agents_answer import _agent_replies, _client, _say, _tasks, _until, home, team  # noqa: F401
from tests.unit.test_channel_codex_consult import dev  # noqa: F401
from tests.unit.test_codex_in_channels import _local_owner
from tests.unit.test_delivery_cards import project  # noqa: F401


def _report(task, state, *, error="", activities=()):
    ref = ExecutionRef("codex", process_instance("staff"), "run", task_id=task.id, session_id="private-session")
    progress = ExecutionProgress("private details", engine_started_at=100, activities=activities)
    snapshot = ExecutionSnapshot(ref, state, 125, progress=progress,
                                 error=ExecutionFailure(error, "private error") if error else None)
    task.collaboration.update(round=1, execution={"round": 1, "snapshot": snapshot.to_dict()})


def test_observations_are_bounded_to_the_attempt_and_do_not_decide_outcome():
    task = _task("task-progress", status="running")
    _report(task, ExecutionState.RUNNING, activities=(
        ExecutionActivity("command", "failed", 105), ExecutionActivity("reading", "active", 110)))
    current = run_progress(task)
    assert current["phase"] == "running" and "blocker" not in current
    assert [(item["kind"], item["state"]) for item in current["activities"]] == [
        ("command", "failed"), ("reading", "active")]
    assert "private" not in str(current)
    task.collaboration["round"] = 2
    assert "activities" not in run_progress(task)
    task.status = "queued"
    assert run_progress(task) == {"phase": "queued"}


@pytest.mark.parametrize(("code", "reason"), [
    ("rate_limited", "quota"), ("model_unavailable", "model"), ("login_required", "login"),
    ("timeout", "timeout"), ("session_busy", "busy"), ("unavailable", "unavailable"),
    ("unknown-private", "failed"),
])
def test_failure_reasons_are_an_allowlist(code, reason):
    task = _task("task-failed", status="failed")
    _report(task, ExecutionState.FAILED, error=code)
    shared = run_progress(task)
    assert shared["blocker"] == reason and "private" not in str(shared)
    task.status = "cancelled"
    assert "blocker" not in run_progress(task)


def test_only_current_delivery_verification_and_current_waits_are_visible():
    task = _task("task-status", status="done")
    task.collaboration.update(round=2, delivery={"round": 1, "verified": False})
    assert "blocker" not in run_progress(task)
    task.collaboration["delivery"].update(round=2, verified=None)
    assert "blocker" not in run_progress(task)
    task.collaboration["delivery"]["verified"] = False
    assert run_progress(task) == {"phase": "replied", "blocker": "verification"}
    task.status = "blocked"
    task.collaboration.update(quota={"status": "waiting", "name": "private"})
    assert run_progress(task) == {"phase": "blocked", "blocker": "quota"}
    task.collaboration["quota"]["status"] = "resumed"
    assert "blocker" not in run_progress(task)
    _report(task, ExecutionState.WAITING_USER)
    assert run_progress(task)["blocker"] == "input"
    task.collaboration["approval"] = {"status": "approved"}
    assert "blocker" not in run_progress(task)


def test_channel_intent_uses_the_authenticated_assignment_without_copying_the_prompt():
    task = _task("task-intent", status="running")
    _report(task, ExecutionState.RUNNING)
    dispatch = task.collaboration["dispatch"]
    dispatch.update(channel_mention_by="person", channel_expectation="answer")
    assert run_progress(task)["intent"] == "answer"
    dispatch["channel_expectation"] = "private"
    assert "intent" not in run_progress(task)
    dispatch["channel"]["continuationOf"] = "private"
    assert run_progress(task)["intent"] == "followup"
    assert "private" not in str(run_progress(task))
    task.status = "queued"
    assert "intent" not in run_progress(task)


def test_reports_never_prove_a_delivery_or_outlive_the_current_run():
    task = _task("task-stage", status="running")
    _report(task, ExecutionState.RUNNING)
    task.collaboration["dispatch"].update(channel_mention_by="person", channel_expectation="result")
    task.collaboration["execution"]["snapshot"]["progress"]["reported_stage"] = "fixing"
    current = run_progress(task)
    assert current["reportedStage"] == "fixing" and "outcome" not in current
    task.status = "blocked"
    assert "reportedStage" not in run_progress(task)
    task.status = "running"
    task.collaboration["round"] = 2
    assert "reportedStage" not in run_progress(task)
    task.status = "done"
    delivery = dict(round=1, branch="private", head="private", files=["private"], verified=True)
    task.collaboration["delivery"] = delivery
    assert "outcome" not in run_progress(task)
    delivery["round"] = 2
    assert run_progress(task) == {"phase": "replied", "outcome": "checked"}
    delivery["verified"] = None
    assert run_progress(task) == {"phase": "replied", "outcome": "submitted"}
    delivery["verified"] = False
    assert run_progress(task)["blocker"] == "verification"
    delivery["error"] = "failed"
    assert "outcome" not in run_progress(task)
    assert reply_progress({"phase": "replied", "outcome": "private", "reportedStage": "fixing"}, "t") == {
        "phase": "replied", "repliedAt": "t"}


def test_damaged_receipt_does_not_render_raw_values_or_running_actions():
    at = "2026-12-12T10:20:00.000000Z"
    stored = {"phase": "replied", "blocker": "secret", "activities": [
        {"kind": "secret", "state": "completed", "at": at},
        {"kind": "reading", "state": "completed", "at": at, "path": "secret"},
        {"kind": "testing", "state": "active", "at": at},
        {"kind": "editing", "state": "completed", "at": "invalid"}]}
    assert reply_progress(stored, at) == {"phase": "replied", "repliedAt": at,
        "activities": [{"kind": "reading", "state": "completed", "at": at}]}


async def test_failure_receipt_keeps_local_diagnostics_out_of_the_channel(team, dev, monkeypatch):
    async def fail(*args, **kwargs):
        return WorkerRun("codex", error="private-diagnostic /Users/test/path", exit_code=1)

    monkeypatch.setattr("src.agents.external_workers.run_personal_codex", fail)
    async with _local_owner(team) as owner:
        message = await _say(owner, team, "@alex 说明文件在哪里？")
        [reply] = await _until(lambda: _agent_replies(team, team.member, message["id"]), timeout=30)
    [task] = _tasks(team)
    assert task.status == "failed" and "private-diagnostic" in task.error
    assert "private-diagnostic" not in str(reply) and "/Users/" not in str(reply)
    assert reply["meta"]["runProgress"]["blocker"] == "failed"
    assert app_channel_agents.deliver(team.root, task)["id"] == reply["id"]


async def test_only_a_live_approval_is_advertised_in_the_channel(team):
    async def execute(task, work, role, member, check):
        await team.service.confirm_action(task, role, member, {
            "tool": "read_file", "kind": "read", "message": "private-prompt", "args": {"path": "/private/path"}})
        return "已处理"

    team.service.execute = execute
    async with _client(team) as owner:
        message = await _say(owner, team, "@helper 帮我检查一下")
        [task] = await _until(lambda: [t for t in _tasks(team) if t.status == "blocked"])
        card = task.collaboration["approval"]
        actions = team.service.actions
        try:
            [row] = (await owner.get(f"{team.channel}/active-runs")).json()["runs"]
            assert row["runProgress"]["blocker"] == "approval" and "private" not in str(row)
            clock = actions.clock
            try:
                actions.clock = lambda: card["payload"]["expires_at"] + 1
                [row] = (await owner.get(f"{team.channel}/active-runs")).json()["runs"]
                assert "blocker" not in row["runProgress"]
            finally:
                actions.clock = clock
        finally:
            owner_action(team.service, task, card, approve=False, reason="本次不用查看")
        await _until(lambda: _agent_replies(team, team.owner, message["id"]))


async def test_preflight_io_error_does_not_expose_paths(team, monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError("private-diagnostic /Users/test/path")

    monkeypatch.setattr(app_channel_agents, "_start", refuse)
    async with _client(team) as owner:
        message = await _say(owner, team, "@helper 帮我检查一下")
        [note] = await _until(lambda: _agent_replies(team, team.owner, message["id"]))
    assert "没能接这件事" in note["body"] and "private-diagnostic" not in str(note)


async def test_revoked_mention_cannot_publish_failure_details_on_recovery(team):
    from tests.unit.test_team_channels import _override

    async def fail(*args):
        raise ValueError("private details")

    team.service.on_update = None
    team.service.execute = fail
    async with _client(team, team.member) as member:
        posted = await _say(member, team, "@helper 帮我检查一下")
        [task] = await _until(lambda: [t for t in _tasks(team) if t.status == "failed"])
        assert _override(team.owner, team.channel, "person", team.member.member_id, deny=["talk_to_agents"]).is_success
        assert app_channel_agents.deliver(team.root, task) is None
    assert not _agent_replies(team, team.owner, posted["id"])
