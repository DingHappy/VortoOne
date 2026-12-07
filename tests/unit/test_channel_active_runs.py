"""Channel activity is a disposable view of committed task records."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.web import app_channel_agents
from src.workflow.staff.service import assign_channel_mention
from src.workflow.tasks.tasks import BackgroundTask, TaskLedger


def _task(task_id, channel="team", status="queued", *, private=False, source="staff"):
    return BackgroundTask(
        id=task_id, kind="delegation", prompt="test", status=status,
        collaboration={"dispatch": {"source": source, "member": "helper", "channel": {
            "id": channel, "thread": "thread", "message": "ask", "privateDraft": private,
        }}},
    )


def _write(ledger, task):
    ledger._path(task.id).write_text(json.dumps(task.to_dict()), encoding="utf-8")


def _ids(ledger, channel="team"):
    return [task.id for task in ledger.active_channel_records(channel)]


def test_older_active_task_stays_visible_and_blocks_a_duplicate_mention(tmp_path, monkeypatch):
    root = str(tmp_path)
    ledger = TaskLedger(root)
    assert ledger.save(_task("work", status="running"))
    for i in range(510):
        _write(ledger, _task(f"history-{i}", status="done"))
    assert all(task.id != "work" for task in ledger.list(limit=500))

    assert [row["runId"] for row in app_channel_agents.runs(root, "team")] == ["work"]
    dispatched = []
    service = SimpleNamespace(assign=lambda *args, **kwargs: dispatched.append(kwargs["channel"]["id"]))
    monkeypatch.setattr("src.scheduling.staff_runner.get_staff_service", lambda _root: service)

    def mention(channel):
        assign_channel_mention(root, "owner", {"member": "helper", "prompt": "new task"},
                               initiator=None, requester="owner-id",
                               channel={"id": channel, "thread": "thread", "message": "new"},
                               replayed=False, audit=lambda: True)

    with pytest.raises(ValueError, match="上一件事"):
        mention("team")
    mention("other")
    assert dispatched == ["other"]


def test_warm_index_reloads_only_current_channel_and_follows_committed_changes(tmp_path, monkeypatch):
    ledger = TaskLedger(str(tmp_path))
    work = _task("work")
    for task in (work, _task("elsewhere", "other"), _task("history", status="done"),
                 _task("draft", private=True), _task("non-staff", source="api")):
        assert ledger.save(task)
    assert _ids(ledger) == ["work"]

    reads = []
    load = ledger.load

    def counted(task_id, **kwargs):
        reads.append(task_id)
        return load(task_id, **kwargs)

    monkeypatch.setattr(ledger, "load", counted)
    assert TaskLedger(str(tmp_path)).save(_task("new-history", "other", "done"))
    work.status = "blocked"
    assert ledger.save(work)
    assert _ids(ledger) == ["work"]
    work.collaboration["dispatch"]["channel"]["id"] = "second"
    assert ledger.save(work)
    assert _ids(ledger) == []
    assert _ids(ledger, "second") == ["work"]
    work.status = "cancelled"
    assert ledger.save(work)
    assert _ids(ledger, "second") == []
    assert reads == ["work", "work"]


def test_offline_directory_replacement_rebuilds_the_index(tmp_path):
    ledger = TaskLedger(str(tmp_path))
    assert ledger.save(_task("work"))
    assert _ids(ledger) == ["work"]
    directory = ledger._dir()
    directory.rename(directory.with_name("previous-tasks"))
    directory.mkdir()
    _write(ledger, _task("restored", "other"))
    assert _ids(ledger) == []
    assert _ids(ledger, "other") == ["restored"]


def test_read_and_write_failures_preserve_committed_activity(tmp_path, monkeypatch):
    ledger = TaskLedger(str(tmp_path))
    work = _task("work")
    assert ledger.save(work)
    read = Path.read_text

    def unavailable(path, *args, **kwargs):
        if path == ledger._path(work.id):
            raise OSError("record temporarily unavailable")
        return read(path, *args, **kwargs)

    for _ in range(2):
        with monkeypatch.context() as patch:
            patch.setattr(Path, "read_text", unavailable)
            with pytest.raises(OSError, match="temporarily unavailable"):
                ledger.active_channel_records("team")
        assert _ids(ledger) == ["work"]

    def fail_replace(_path, _dest):
        raise OSError("replace failed")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail_replace)
        work.status = "done"
        assert not ledger.save(work)
        assert not ledger.save(_task("uncommitted"))
    assert _ids(ledger) == ["work"]
