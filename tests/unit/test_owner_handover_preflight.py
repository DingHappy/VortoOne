"""ADR-039 第 3 步：所有者转让前的预检（docs/MULTI_ADMIN_TRANSFER_DESIGN.md 第 4 节第 4 项）。

还在以所有者身份跑的事——没记成员发起人的例行工作和任务、没收尾的 Mission、所有者连的电脑——没停就不能转让；
成员发起的按他自己的权限跑，不拦。读不了的按「说不清」拦下。预检只读。
"""
import json
import os

from src.runtime_entry import main
from src.utils.state_dir import state_dir
from src.workflow.owner_handover import running_as_owner
from src.workflow.staff.routines import Routines
from src.workflow.tasks.tasks import TaskLedger
from tests.unit.test_admin_routines_batch5a import case  # noqa: F401  (夹具)
from tests.unit.test_connected_computers import _claimed, _pair
from tests.unit.test_member_agents import home  # noqa: F401  (夹具)
from tests.unit.test_mission_runs import _client, _settled, mission, team  # noqa: F401  (夹具)


def _files(root):
    return sorted(os.path.relpath(os.path.join(d, f), root) for d, _, fs in os.walk(root) for f in fs)


def test_an_empty_home_is_clear_and_the_check_writes_nothing(tmp_path):
    assert running_as_owner(str(tmp_path)) == {"routines": [], "missions": [], "tasks": [], "computers": [], "approvals": [],
                                               "unreadable": [], "clear": True}
    assert _files(tmp_path) == []


def test_the_owners_routines_block_and_members_routines_do_not(case):
    found = running_as_owner(case["root"])
    assert [row["id"] for row in found["routines"]] == [case["owners"]]
    assert found["clear"] is False
    current = next(row for row in Routines(case["root"]).list() if row["id"] == case["owners"])
    Routines(case["root"]).control(case["owners"], current["revision"], enabled=False)
    assert running_as_owner(case["root"])["routines"] == []          # 停了就不拦；成员建的那条始终不拦


def test_owner_tasks_block_until_they_finish_and_member_tasks_never_do(tmp_path):
    ledger = TaskLedger(str(tmp_path))
    owners = ledger.create("dev", "所有者派的活")
    members = ledger.create("dev", "成员派的活")
    members.collaboration = {"dispatch": {"initiator": {"kind": "member", "id": "m_1"}}}
    assert ledger.save(members)
    found = running_as_owner(str(tmp_path))
    assert [row["id"] for row in found["tasks"]] == [owners.id] and found["clear"] is False

    owners.status = "done"
    assert ledger.save(owners)
    assert running_as_owner(str(tmp_path))["clear"] is True


def test_a_task_whose_initiator_cannot_be_read_counts_as_the_owners(tmp_path):
    ledger = TaskLedger(str(tmp_path))
    task = ledger.create("dev", "发起人记录写坏了")
    task.collaboration = {"dispatch": {"initiator": {"kind": "member", "id": ""}}}
    assert ledger.save(task)
    assert [row["id"] for row in running_as_owner(str(tmp_path))["tasks"]] == [task.id]


async def test_an_unfinished_mission_blocks(mission):
    async with _client(mission) as owner:
        assert (await owner.post(mission.route + "/start", json={})).status_code == 200
        await _settled(mission, "paused")
    found = running_as_owner(mission.root)
    assert [(row["id"], row["status"]) for row in found["missions"]] == [(mission.mission["id"], "paused")]
    assert found["clear"] is False


def test_the_owners_connected_computer_blocks_until_revoked(tmp_path):
    _claimed(tmp_path)
    store, granted = _pair(tmp_path)
    assert [row["id"] for row in running_as_owner(str(tmp_path))["computers"]] == [granted["connector_id"]]
    store.revoke(granted["connector_id"])
    assert running_as_owner(str(tmp_path))["computers"] == []


def test_a_store_that_cannot_be_read_blocks_instead_of_counting_as_empty(tmp_path):
    folder = state_dir(str(tmp_path)) / "staff"
    folder.mkdir(parents=True)
    (folder / "routines.json").write_text("{坏了")
    found = running_as_owner(str(tmp_path))
    assert found["unreadable"] == ["routines"] and found["clear"] is False


def test_the_command_checks_and_without_yes_only_rehearses(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["owner-handover"]) == 2                       # 没有家：演练报不能转让
    printed = json.loads(capsys.readouterr().out)
    assert printed["dry_run"] is True and "--yes" in printed["hint"]

    assert main(["owner-handover", "--check"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    task = TaskLedger(str(tmp_path)).create("dev", "还在跑")
    assert main(["owner-handover", "--check"]) == 2
    printed = json.loads(capsys.readouterr().out)
    assert printed["ok"] is False and [row["id"] for row in printed["tasks"]] == [task.id]


def test_an_approval_still_waiting_for_the_owner_blocks(tmp_path):
    from src.workflow.staff.approvals import StaffApprovals
    from tests.unit.test_staff_contract import role

    proposal = StaffApprovals(str(tmp_path)).propose("owner", "role", role(), "需要独立审查")
    found = running_as_owner(str(tmp_path))
    assert [row["id"] for row in found["approvals"]] == [proposal["id"]] and found["clear"] is False
