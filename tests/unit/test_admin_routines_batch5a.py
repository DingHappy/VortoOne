"""ADR-039 第 2 步第 5 批（5a 例行工作）：持有「管理例行工作」的人管成员建的例行工作。

成员建的例行工作带着 ``initiator``，每次运行都按创建者自己的权限核对。所有者自己的例行工作按所有者的权限跑
（主助理、他的电脑），改它、跑它、看它的记录、拿它的 webhook 仍只给所有者。批准例行工作提议、接手留到第 6 批
（批准走内核的「只有主人写入路由」那条规矩）。
"""
import pytest

from src.workflow.staff.approvals import StaffApprovals
from src.workflow.staff.routines import Routines
from tests.unit.staff_owner_helpers import proposal_body
from tests.unit.test_app_routine_run import _approve, _propose
from tests.unit.test_member_agents import ORIGIN, _join, home  # noqa: F401  (home 是夹具)

ADMINS = "admins"


def _give(home, member, role):
    assert home["owner"].put(f"{home['base']}/members/{member.member_id}/roles", json={"roleIds": [role]},
                             headers=ORIGIN).status_code == 200


@pytest.fixture
def case(home):
    owner, base = home["owner"], home["base"]
    routines_role = owner.post(f"{base}/roles", json={"name": "排期", "permissions": ["manage_routines"]}).json()["id"]
    people = {"owner": owner}
    for who, email in (("creator", "creator@example.test"), ("manager", "manager@example.test"),
                       ("admin", "admin@example.test"), ("plain", "plain@example.test")):
        people[who] = _join(home, email, who)
    _give(home, people["creator"], routines_role)
    _give(home, people["manager"], routines_role)
    _give(home, people["admin"], ADMINS)

    made = _propose(home, home["agent"]["id"])
    assert made.status_code == 200, made.text
    _approve(home)
    owners = made.json()["id"]

    asked = people["creator"].post(f"{base}/routines/proposals", json={
        "agentId": home["agent"]["id"], "reason": "每天核对资料",
        "definition": {"id": "routine-member-report", "name": "例行核对", "prompt": "核对公开资料",
                       "schedule": "0 9 * * *", "timezone": "UTC"}})
    assert asked.status_code == 201, asked.text
    pending = StaffApprovals(home["root"]).get(asked.json()["id"])
    assert owner.post(f"/api/staff/proposals/{pending['id']}/decision", json=proposal_body(pending)).status_code == 200
    return {**home, "people": people, "owners": owners, "team": "routine-member-report"}


def _routine(case, routine_id):
    return next(row for row in Routines(case["root"]).list() if row["id"] == routine_id)


@pytest.mark.parametrize("who, allowed", [("owner", True), ("manager", True), ("admin", True), ("plain", False)])
def test_a_team_routines_runs_follow_manage_routines(case, who, allowed):
    answer = case["people"][who].get(f"{case['base']}/routines/{case['team']}/runs")
    assert answer.status_code == (200 if allowed else 403), answer.text


@pytest.mark.parametrize("who", ["manager", "admin"])
def test_the_owners_own_routines_stay_the_owners(case, who):
    client, at = case["people"][who], f"{case['base']}/routines/{case['owners']}"
    before = _routine(case, case["owners"])
    for answer in (client.get(f"{at}/runs"), client.get(f"{at}/hook"), client.post(f"{at}/run", json={}),
                   client.post(f"{at}/stop", json={}), client.patch(at, json={"active": False}), client.delete(at)):
        assert answer.status_code == 403 and answer.json()["error"]["code"] == "routine.owner_only", answer.text
    after = _routine(case, case["owners"])
    assert (after["enabled"], after["retired"], after["revision"]) == (before["enabled"], False, before["revision"])
    assert case["owner"].get(f"{at}/runs").status_code == 200


def test_a_manager_pauses_and_deletes_a_team_routine(case):
    client, at = case["people"]["manager"], f"{case['base']}/routines/{case['team']}"
    assert client.patch(at, json={"active": False}).status_code == 200
    assert _routine(case, case["team"])["enabled"] is False
    manager = case["people"]["manager"].member_id
    rows = case["owner"].get(f"{case['base']}/audit").json()["rows"]
    assert any(r["action"] == "routine.updated" and r["actor"]["id"] == manager for r in rows)
    assert client.delete(at).status_code == 204
    assert all(row["id"] != case["team"] or row["retired"] for row in Routines(case["root"]).list())


def test_a_manager_runs_a_team_routine_as_its_creator(case):
    """立即运行照常按创建者的权限核对；台账记下是谁按的。"""
    import json
    from src.utils.state_dir import state_dir
    answer = case["people"]["manager"].post(f"{case['base']}/routines/{case['team']}/run", json={})
    assert answer.status_code == 200, answer.text
    raw = [json.loads(line) for line in (state_dir(case["root"]) / "audit.log").read_text().splitlines()]
    assert any(r.get("approval_source") == "routine_manual" and r.get("actor") == case["people"]["manager"].member_id
               and r.get("routine_id") == case["team"] and r.get("operation") == "手动运行例行工作" for r in raw)


def test_gates_pass_before_the_routine_itself_answers(case):
    """过了关卡才轮到「没在跑」「不是 webhook 触发的」这类回答。"""
    client, at = case["people"]["manager"], f"{case['base']}/routines/{case['team']}"
    assert client.post(f"{at}/stop", json={}).json()["error"]["code"] == "routine.not_running"
    assert client.get(f"{at}/hook").status_code == 404
    assert case["people"]["plain"].post(f"{at}/stop", json={}).status_code == 403


def test_approving_proposals_and_taking_over_stay_the_owners(case):
    """批准提议、接手留到第 6 批。"""
    for who in ("manager", "admin"):
        client = case["people"][who]
        assert client.get(f"{case['base']}/routines/proposals/review").status_code == 403
        assert client.get(f"{case['base']}/routines/{case['team']}/take-over").status_code == 403


def test_none_of_these_reach_the_phone_bridge(case):
    from src.web.mobile_v2_bridge import _allowed_path
    org = "/api/app/organizations/o/routines/r"
    for path in (org, f"{org}/runs", f"{org}/run", f"{org}/stop", f"{org}/hook", f"{org}/hook/test"):
        assert not _allowed_path(path), path


@pytest.mark.parametrize("who, sees", [("owner", {"owners", "team"}), ("manager", {"team"}), ("admin", {"team"}),
                                       ("plain", set())])
def test_the_list_shows_what_each_person_may_manage(case, who, sees):
    rows = case["people"][who].get(f"{case['base']}/routines").json()["routines"]
    assert {row["id"] for row in rows} == {case[key] for key in sees}
    if who in ("manager", "admin"):
        row, = rows
        assert row["canManage"] is True and row["canTakeOver"] is False
        assert row["createdByUserId"] == case["people"]["creator"].member_id
