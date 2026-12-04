"""TaskRunner persistence failures and cancellation boundaries."""

import asyncio
import json

import pytest

from src.agents import dev_plan
from src.workflow.tasks.tasks import TaskLedger, TaskRunner


@pytest.mark.asyncio
async def test_submit_save_failure_never_notifies_or_executes(tmp_path, monkeypatch):
    calls, updates = [], []

    async def worker(task, progress):
        calls.append(task.id)
        return "done"

    runner = TaskRunner(str(tmp_path), worker, on_update=updates.append)
    monkeypatch.setattr(TaskLedger, "save", lambda *args: False)
    with pytest.raises(OSError):
        await runner.submit("未持久提交")
    assert runner.active_count == 0 and calls == updates == []


@pytest.mark.asyncio
async def test_running_save_failure_never_invokes_worker(tmp_path, monkeypatch):
    calls, updates = [], []

    async def worker(task, progress):
        calls.append(task.id)
        return "done"

    runner = TaskRunner(str(tmp_path), worker, on_update=lambda task: updates.append(task.status))
    task = await runner.submit("未持久运行")
    save = TaskLedger.save
    monkeypatch.setattr(TaskLedger, "save", lambda self, task: False if task.status == "running" else save(self, task))
    await runner.join(task.id)
    assert calls == [] and runner.get(task.id).status == "failed"
    assert updates == ["queued", "failed"]


@pytest.mark.asyncio
async def test_terminal_save_failure_never_emits_success_and_can_recover(tmp_path, monkeypatch):
    updates = []

    async def worker(task, progress):
        return "真实执行结果，但终态未落盘"

    runner = TaskRunner(str(tmp_path), worker, on_update=lambda task: updates.append(task.status))
    task = await runner.submit("结果落盘失败")
    save = TaskLedger.save
    with monkeypatch.context() as patch:
        patch.setattr(TaskLedger, "save", lambda self, task: False if task.status == "done" else save(self, task))
        with pytest.raises(OSError):
            await runner.join(task.id)
    assert runner.get(task.id).status == "running" and updates == ["queued", "running"]
    runner.recover()
    assert runner.get(task.id).status == "interrupted" and updates[-1] == "interrupted"


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["cancel", "pause"])
async def test_stop_before_first_timeslice_is_durable(tmp_path, action):
    calls, updates = [], []

    async def worker(task, progress):
        calls.append(task.id)
        return "unexpected"

    runner = TaskRunner(str(tmp_path), worker, on_update=lambda task: updates.append(task.status))
    task = await runner.submit("首时隙前停止")
    if action == "pause":
        assert (await runner.pause(task.id)).status == "paused"
    else:
        assert runner.cancel(task.id)
        await runner.join(task.id)
    await asyncio.sleep(0)
    assert runner.get(task.id).status == ("paused" if action == "pause" else "cancelled")
    assert calls == [] and updates == ["queued", runner.get(task.id).status]


@pytest.mark.asyncio
async def test_pause_save_failure_is_not_reported_as_paused(tmp_path, monkeypatch):
    started = asyncio.Event()
    updates = []

    async def worker(task, progress):
        started.set()
        await asyncio.Event().wait()

    runner = TaskRunner(str(tmp_path), worker, on_update=lambda task: updates.append(task.status))
    task = await runner.submit("暂停落盘失败")
    await started.wait()
    save = TaskLedger.save
    monkeypatch.setattr(TaskLedger, "save", lambda self, task: False if task.status == "paused" else save(self, task))
    with pytest.raises(OSError):
        await runner.pause(task.id)
    assert runner.get(task.id).status == "running" and "paused" not in updates and runner.active_count == 0


@pytest.mark.parametrize("bad_id", [None, 42, "other-plan", "../other-plan"])
def test_corrupt_plan_identity_is_not_resumable_or_listed(tmp_path, bad_id):
    plan = dev_plan.DevPlan.new("不重定向计划", "vorto/recovery", "main")
    dev_plan.save_plan(str(tmp_path), plan)
    path = tmp_path / ".vortoone/dev_plans" / f"{plan.plan_id}.json"
    path.write_text(json.dumps({**plan.to_dict(), "plan_id": bad_id}))
    before = path.read_bytes()
    assert dev_plan.load_plan(str(tmp_path), plan.plan_id) is None
    assert dev_plan.list_plans(str(tmp_path)) == [] and path.read_bytes() == before


