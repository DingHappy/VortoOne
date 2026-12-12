"""Channel run snapshots reveal progress, but never worker text, files or native identities."""
from dataclasses import replace

from src.agents.backends.execution import ExecutionRef, ExecutionSnapshot, ExecutionState, process_instance
from src.agents.external_workers import WorkerEvent, WorkerRun
from src.agents.team_delivery import NO_CHANGES
from src.web import app_channel_agents, app_channel_tasks
from src.workflow.board import channel_deliveries
from src.workflow.tasks.tasks import TaskLedger
from tests.unit.test_channel_active_runs import _task


def test_shared_project_activity_is_fenced_by_intake_and_execution(tmp_path, monkeypatch):
    root = str(tmp_path)
    ledger = TaskLedger(root)
    task = _task("task-channel-example")
    task.collaboration["dispatch"]["channel_mention_by"] = "owner"
    task.collaboration["round"] = 1
    assert ledger.save(task)
    assert "projectWork" not in app_channel_agents.runs(root, "team")[0]
    monkeypatch.setattr(channel_deliveries, "intake_work", lambda *_: {
        "issueNumber": 5, "title": "add tests", "state": "in_progress", "secret": "hidden"})
    assert app_channel_agents.runs(root, "team")[0]["projectWork"] == {
        "issueNumber": 5, "title": "add tests", "phase": "queued"}
    assert app_channel_agents.runs(root, "unrelated") == []
    task.status = "running"
    assert app_channel_tasks._project_phase(task) == "preparing"
    worker = WorkerRun("codex", started=True, task_id=task.id, instance_id=process_instance("staff"),
                       session_id="native-private", events=[WorkerEvent("command", "private text")])
    for phase in ("working", "edited", "checking"):
        if phase == "edited":
            worker.events.extend([WorkerEvent("file", "private/path"), WorkerEvent("command", "private")])
        if phase == "checking":
            worker.exit_code = 0
        task.collaboration["execution"] = {"round": 1, "snapshot": worker.execution_report.to_dict()}
        assert ledger.save(task)
        row = app_channel_agents.runs(root, "team")[0]
        assert row["projectWork"]["phase"] == phase
        assert "private" not in str(row) and "hidden" not in str(row)
    task.collaboration["round"] = 2
    assert app_channel_tasks._project_phase(task) == "unknown"
    assert app_channel_tasks.project_progress(root, task, "wrong") is None
    task.collaboration["dispatch"]["channel"]["privateDraft"] = True
    assert app_channel_tasks.project_progress(root, task, "team") is None


def test_project_stops_and_waits_do_not_look_like_work_or_success():
    task = _task("task-channel-other", status="blocked")
    assert app_channel_tasks._project_phase(task) == "waiting"
    ref = ExecutionRef("codex", process_instance("staff"), "id", task_id=task.id)
    waiting = ExecutionSnapshot(ref, ExecutionState.WAITING_USER, 1)
    task.collaboration.update(round=1, execution={"round": 1, "snapshot": waiting.to_dict()})
    assert app_channel_tasks._project_phase(replace(task, status="running")) == "waiting"
    assert app_channel_tasks._project_phase(replace(task, status="failed", error=NO_CHANGES)) == "unchanged"
    assert app_channel_tasks._project_phase(replace(task, status="failed")) == "failed"
    assert app_channel_tasks._project_phase(replace(task, status="cancelled")) == "stopped"
