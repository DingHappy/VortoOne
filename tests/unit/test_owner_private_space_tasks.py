"""ADR-039 第 3 步：拆开任务台账（docs/MULTI_ADMIN_TRANSFER_DESIGN.md 第 6 节第 3 步）。

所有者私下交代的事（和 agent 的私聊、他的例行工作、只给自己看的频道草稿）连同交付文件随导出交给旧所有者；
频道与 Mission 里的事、成员交代的事留在家里。记录写坏了、说不清归谁的，列为拿不准，不带也不猜。
"""
import json
import tarfile
from contextlib import contextmanager

import pytest

from src.utils.state_dir import state_dir
from src.workflow import owner_private_space as space
from src.workflow.owner_private_space import (
    MEMBER, OWNER, ROWS, TEAM, PrivateSpaceError, classify, export_owner_space, inventory, owner_tasks, task_belongs,
)
from src.workflow.staff.initiators import record
from src.workflow.tasks.task_outputs import TaskOutputs
from src.workflow.tasks.tasks import BackgroundTask, TaskLedger

MEMBER_ID = "m_0123456789ab"


@pytest.fixture(autouse=True)
def _no_maintenance_lock(monkeypatch):
    @contextmanager
    def unlocked(root, *, require_stopped=False):
        assert require_stopped is True
        yield
    monkeypatch.setattr(space, "home_maintenance", unlocked)


def _task(root, tid, prompt, dispatch=None):
    task = BackgroundTask.new("delegation", prompt, tid=tid)
    if dispatch is not None:
        task.collaboration = {"round": 1, "review": "pending", "dispatch": {"member": "staff-1", **dispatch}}
    assert TaskLedger(str(root)).save(task)
    return task


def _ledger(root):
    _task(root, "task-owner-chat", "所有者私下交代的事", {})
    _task(root, "task-owner-routine", "所有者的例行工作", {"routine": "rt-1"})
    _task(root, "task-owner-draft", "只给自己看的草稿",
          {"channel": {"id": "c1", "actorId": "owner", "privateDraft": True, "ownerIdentity": "x"}})
    _task(root, "task-legacy", "早期的后台任务")
    _task(root, "task-channel", "频道里的事", {"channel": {"id": "c1", "thread": "t1", "message": "m1"}})
    _task(root, "task-mission", "Mission 里的事", {"mission": {"id": "ms-1"}})
    _task(root, "task-member", "成员交代的事", {"initiator": record(MEMBER_ID)})
    _task(root, "task-member-draft", "成员的草稿",
          {"initiator": record(MEMBER_ID), "channel": {"id": "c1", "actorId": MEMBER_ID, "privateDraft": True}})
    outputs = TaskOutputs(str(root))
    outputs.store("task-owner-chat", 1, "所有者的交付", tainted=False)
    outputs.store("task-channel", 1, "频道的交付", tainted=False)
    outputs.store("task-member", 1, "成员的交付", tainted=False)


def _package(path):
    with tarfile.open(path) as archive:
        return {name: archive.extractfile(name).read() for name in archive.getnames()}


def test_each_task_goes_to_whoever_gave_it(tmp_path):
    _ledger(tmp_path)
    found = owner_tasks(state_dir(str(tmp_path)))
    assert sorted(path.stem for path in found["records"]) == [
        "task-legacy", "task-owner-chat", "task-owner-draft", "task-owner-routine"]
    assert found[TEAM] == 2 and found[MEMBER] == 2 and found["unsure"] == []
    outputs = [path for path in found["files"] if path.suffix == ".txt"]
    assert [path.parent.name for path in outputs] == ["task-owner-chat"]
    assert classify("tasks") == ROWS and inventory(str(tmp_path))[ROWS] == ["tasks"]


def test_records_nobody_can_place_are_held_back(tmp_path):
    _ledger(tmp_path)
    tasks = state_dir(str(tmp_path)) / "tasks"
    (tasks / "task-broken.json").write_text("{not json")
    (tasks / "task-moved.json").write_text(json.dumps({"id": "task-elsewhere"}))
    (tasks / "task-bad-initiator.json").write_text(json.dumps(
        {"id": "task-bad-initiator", "collaboration": {"dispatch": {"initiator": {"kind": "member", "id": "nobody"}}}}))
    (tasks / "task-no-dispatch.json").write_text(json.dumps(
        {"id": "task-no-dispatch", "collaboration": {"round": 1}}))
    (tasks / "task-owner-chat.json.tmp").write_text("{}")
    (tasks / "task-link.json").symlink_to(tasks / "task-owner-chat.json")
    (tasks / "outputs" / "task-gone").mkdir()
    found = owner_tasks(state_dir(str(tmp_path)))
    assert found["unsure"] == [
        "tasks/task-bad-initiator.json", "tasks/task-broken.json", "tasks/task-link.json",
        "tasks/task-moved.json", "tasks/task-no-dispatch.json", "tasks/task-owner-chat.json.tmp",
        "tasks/outputs/task-gone"]
    assert len(found["records"]) == 4


def test_the_export_carries_the_owners_tasks_and_their_deliveries_only(tmp_path):
    _ledger(tmp_path)
    tasks = state_dir(str(tmp_path)) / "tasks"
    (tasks / "task-broken.json").write_text("{not json")
    manifest = export_owner_space(str(tmp_path), str(tmp_path / "out.tar.gz"))
    package = _package(tmp_path / "out.tar.gz")
    names = sorted(name for name in package if name.startswith(".vortoone/tasks/"))
    assert [name for name in names if name.endswith(".json")] == [
        ".vortoone/tasks/task-legacy.json", ".vortoone/tasks/task-owner-chat.json",
        ".vortoone/tasks/task-owner-draft.json", ".vortoone/tasks/task-owner-routine.json"]
    outputs = [name for name in names if "/outputs/" in name]
    assert len(outputs) == 1 and package[outputs[0]] == "所有者的交付".encode()
    everything = b"".join(package.values())
    for other in ("频道里的事", "Mission 里的事", "成员交代的事", "成员的草稿", "频道的交付", "成员的交付"):
        assert other.encode() not in everything
    assert manifest["tasks"] == {"owner": 4, "member": 2, "team": 2}
    assert manifest["not_included"]["tasks_unsure"] == ["tasks/task-broken.json"]
    assert "tasks" not in manifest["not_included"]["mixed"]


def test_a_task_ledger_swapped_for_a_link_is_refused(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    _ledger(elsewhere)
    state = state_dir(str(tmp_path))
    state.mkdir(parents=True)
    (state / "tasks").symlink_to(state_dir(str(elsewhere)) / "tasks")
    with pytest.raises(PrivateSpaceError):
        export_owner_space(str(tmp_path), str(tmp_path / "out.tar.gz"))
    assert not (tmp_path / "out.tar.gz").exists()


def test_the_rule_matches_the_owners_private_conversation_with_an_agent():
    assert task_belongs({}) == OWNER
    assert task_belongs({"collaboration": {"dispatch": {"via": {"kind": "ai_app", "name": "x"}}}}) == OWNER
    assert task_belongs({"collaboration": {"dispatch": {"channel": "c1"}}}) == TEAM
    assert task_belongs({"collaboration": {"dispatch": {"initiator": MEMBER_ID}}}) is None
    assert task_belongs({"collaboration": []}) is None
    assert task_belongs([]) is None


def test_task_reviews_follow_their_task(tmp_path):
    _ledger(tmp_path)
    reviews = state_dir(str(tmp_path)) / "task_reviews"
    reviews.mkdir()
    for tid in ("task-owner-chat", "task-member", "task-gone"):
        (reviews / f"{tid}.json").write_text(json.dumps({"task": tid, "note": f"评审 {tid}"}))
    manifest = export_owner_space(str(tmp_path), str(tmp_path / "out.tar.gz"))
    package = _package(tmp_path / "out.tar.gz")
    assert sorted(name for name in package if name.startswith(".vortoone/task_reviews/")) == [
        ".vortoone/task_reviews/task-owner-chat.json"]
    assert manifest["not_included"]["tasks_unsure"] == ["task_reviews/task-gone.json"]
    assert space.classify("task_reviews") == space.ROWS


def test_a_task_review_folder_swapped_for_a_link_is_refused(tmp_path):
    _ledger(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (state_dir(str(tmp_path)) / "task_reviews").symlink_to(elsewhere)
    with pytest.raises(space.PrivateSpaceError):
        export_owner_space(str(tmp_path), str(tmp_path / "out.tar.gz"))
