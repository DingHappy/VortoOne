"""Two local test identities; no model, account service, sockets or real teams."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from src.gateway.desktop_link import GuestError
from src.gateway.relay_channels import approve_member, dispatch
from src.web import app_board
from src.workflow.board.store import Board
from tests.unit.test_app_board import _drop_from_everyone, _new
from tests.unit.test_desktop_workspaces import ROUTE, paired_guest
from tests.unit.test_member_agents import _join, home  # noqa: F401
from tests.unit.test_relay_channels import _EMAIL, _SUBJECT, team  # noqa: F401


def person(key):
    return {"type": "person", "id": key}


def command(task, action, **fields):
    return {"op": "task_action", "taskId": task["id"], "action": action,
            "expectedUpdatedAt": task["updatedAt"], **fields}


@pytest.mark.parametrize("direct", [False, True])
async def test_paired_desktop_work_from_assignment_through_host_review(team, tmp_path, direct):
    root, _, owner, _, grant, _ = team
    member = approve_member(root, _SUBJECT, _EMAIL, [grant])
    issue = app_board.create(root, owner, {
        "title": "校对文档", "assignee": person(member), "criteria": ["截图", "回归测试"],
        "priority": "urgent", "dueDate": "2027-01-10"})
    manager, guest = paired_guest(tmp_path / "visitor")

    async def exchange(request):
        return await dispatch(root, [grant], request, member_id=member, subject=_SUBJECT)

    async def ask(request):
        return (await manager.action({"action": "request", "route": ROUTE, "request": request}))["result"]

    with pytest.raises(GuestError, match="forbidden"):
        await ask({"op": "tasks"})
    guest.paired({"dm": 1, "tasks": 1}, "host")
    guest.status("direct" if direct else "relay")
    guest.link = SimpleNamespace(serial=asyncio.Lock(), exchange=exchange, paused=False, direct=direct)
    assert manager.view()["workspaces"][0]["tasks"] is True
    page = await ask({"op": "tasks", "scope": "mine"})
    assert page["viewerId"] == member
    [row] = page["tasks"]
    assert row["assignee"]["id"] == member and row["assignedBy"]["id"] == owner.id
    assert row["priority"] == "urgent" and row["dueDate"] == "2027-01-10" and "start" in row["actions"]
    started = (await ask(command(row, "start")))["task"]
    assert started["status"] == "in_progress" and "submit" in started["actions"]
    item = started["criteria"][0]
    ticked = (await ask(command(started, "criterion", done="1", criterionId=item["id"], text=item["text"])))["task"]
    assert ticked["criteria"][0]["done"]
    assert Board(root).issue(row["id"])["criteria"][0]["doneBy"] == person(member)
    commented = await ask(command(ticked, "comment", text="第一轮已完成"))
    assert commented["comments"][0]["author"]["id"] == member
    with pytest.raises(ValueError):
        await ask(command(ticked, "comment", text="第一轮已完成"))
    submitted = (await ask(command(commented["task"], "submit", text="请核对截图")))["task"]
    assert submitted["status"] == "in_review" and "accept" not in submitted["actions"]
    with pytest.raises(ValueError, match="forbidden"):
        await ask(command(submitted, "accept"))
    changes = app_board.workbench_action(root, owner, issue["id"], {
        "action": "return", "expectedUpdatedAt": submitted["updatedAt"], "text": "请补回归结果"})
    detail = await ask({"op": "task_detail", "taskId": issue["id"]})
    assert detail["task"]["status"] == "in_progress" and detail["comments"][-1]["text"] == "请补回归结果"
    submitted_again = (await ask(command(changes, "submit")))["task"]
    result = app_board.workbench_action(root, owner, issue["id"], {
        "action": "accept", "expectedUpdatedAt": submitted_again["updatedAt"]})
    assert result["status"] == "done"
    guest.status("offline")
    assert not manager.view()["workspaces"][0]["tasks"]


async def test_device_grants_membership_scope_and_plain_text_only(team):
    root, channels, owner, other, grant, separate = team
    member = approve_member(root, _SUBJECT, _EMAIL, [grant, separate])
    identity = {"member_id": member, "subject": _SUBJECT}
    board = Board(root)
    hidden = app_board.create(root, owner, {"title": "不应透露", "audience": {"mode": "people", "userIds": [owner.id]}})
    card = app_board.create(root, owner, {"title": "成员可见", "assignee": person(other.id),
                                         "description": "password: secret123", "criteria": ["/Users/private/file"]})
    board.comment(card["id"], person(owner.id), "https://private.example.test")
    restricted, _ = board.create_from_message(person(owner.id), {"title": "另一个频道", "assignee": person(member)},
        {"type": "message", "channelId": separate, "messageId": "private"}, client_id="1", fingerprint="x")

    async def ask(data):
        return await dispatch(root, [grant], data, **identity)

    assert (await ask({"op": "tasks", "scope": "mine"}))["tasks"] == []
    [task] = (await ask({"op": "tasks"}))["tasks"]
    assert task["id"] == card["id"] and task["actions"] == ["comment"]
    for unavailable in (hidden, restricted):
        with pytest.raises(ValueError, match="forbidden"):
            await ask({"op": "task_detail", "taskId": unavailable["id"]})
    with pytest.raises(ValueError, match="forbidden"):
        await ask(command(task, "start"))
    with pytest.raises(ValueError, match="forbidden"):
        await dispatch(root, [grant], {"op": "tasks"})  # A paired owner must never lend owner rights.
    for bad in ({"op": "tasks", "memberId": owner.id}, command(card, "comment", text="@agent"),
                command(card, "comment", text="/run task"), command(card, "comment", text="password: test"),
                command(card, "accept", assignee=member), command(card, "comment", text="x" * 2001)):
        with pytest.raises(ValueError, match="invalid"):
            await ask(bad)
    detail = await ask({"op": "task_detail", "taskId": card["id"]})
    assert detail["task"]["criteria"][0]["hidden"] is True
    for secret in ("secret123", "private", "audience", "githubUrl", "channelDispatch", "doneBy"):
        assert secret not in json.dumps(detail)
    channels.set_person(owner, grant, member, False)
    with pytest.raises(ValueError, match="forbidden"):
        await ask(command(card, "comment", text="撤销后不能写"))
    assert len(board.recent_comments(card["id"])) == 1


async def test_followed_agent_work_stays_protected_but_human_channel_work_can_start(team):
    root, _, owner, _, grant, _ = team
    member = approve_member(root, _SUBJECT, _EMAIL, [grant])
    board = Board(root)

    async def ask(data):
        return await dispatch(root, [grant], data, member_id=member, subject=_SUBJECT)

    for index, assignee in enumerate([{"type": "agent", "id": "agent-a"}, person(member)]):
        card, job = board.create_from_message(
            person(owner.id), {"title": "频道里的任务", "assignee": assignee},
            {"type": "message", "channelId": grant, "messageId": str(index)}, client_id=str(index), fingerprint="x")
        if assignee["type"] == "agent":
            board.message_task_progress(card["id"], job["task_id"], "in_review")
            row = (await ask({"op": "task_detail", "taskId": card["id"]}))["task"]
            assert row["actions"] == ["comment"]
            for action in ("start", "submit", "accept"):
                with pytest.raises(ValueError, match="forbidden"):
                    await ask(command(row, action))
            assert board.message_task(card["id"])["follow_dispatch"]
        else:
            assert (await ask(command(card, "start")))["task"]["status"] == "in_progress"
            assert (await ask({"op": "tasks", "scope": "mine"}))["tasks"][0]["id"] == card["id"]


def test_native_workbench_and_board_share_assignment_and_review_permissions(home):
    owner, base = home["owner"], home["base"]
    lead, worker = _join(home), _join(home, "worker@example.test")
    card = _new(owner, base, title="移交后验收", assignee=person(lead.member_id), criteria=["核对"])
    route = f"{base}/issues/{card['id']}"
    endpoint = route + "/workbench-action"

    def do(client, snapshot, action, **fields):
        return client.post(endpoint, json={"action": action, "expectedUpdatedAt": snapshot["updatedAt"], **fields})

    # The dispatcher's role follows the last real assignment, not the creator or assignee.
    assert owner.patch(route, json={"assignee": None}).status_code == 200
    assigned = lead.patch(route, json={"assignee": person(worker.member_id)}).json()
    assert assigned["assignedBy"] == person(lead.member_id) and "start" not in assigned["workbenchActions"]
    assert do(lead, assigned, "start").status_code == 403
    assert worker.post(route + "/ask-agent", json={"agentId": home["agent"]["id"]}).status_code == 403
    assert not home["pool"].jobs
    started = do(worker, assigned, "start").json()
    assert started["status"] == "in_progress"
    assert do(worker, assigned, "start").status_code == 409
    wrong_text = do(worker, started, "criterion", criterionId=card["criteria"][0]["id"], text="已改动", done=True)
    assert wrong_text.status_code == 409
    submitted = do(worker, started, "submit").json()
    assert do(worker, submitted, "accept").status_code == 403
    for patch in ({"status": "done"}, {"columnId": "col-done"}, {"status": "in_progress"},
                  {"assignee": None}, {"assignee": person(lead.member_id)}, {"criteria": []}):
        assert worker.patch(route, json=patch).status_code == 403
    assert do(lead, submitted, "return").status_code == 400
    returned = do(lead, submitted, "return", text="需补充").json()
    assert returned["status"] == "in_progress"
    again = do(worker, returned, "submit").json()
    assert do(lead, again, "accept").json()["status"] == "done"
    _drop_from_everyone(home, "edit_wiki")
    assert do(worker, again, "comment", text="无权限").status_code == 403


def test_self_managed_card_and_current_reviewer(home):
    owner, base = home["owner"], home["base"]
    worker, reviewer = _join(home), _join(home, "reviewer@example.test")
    own = _new(worker, base, assignee=person(worker.member_id))
    assert worker.patch(f"{base}/issues/{own['id']}", json={"status": "done"}).status_code == 200
    delegated = _new(owner, base, assignee=person(worker.member_id))
    route = f"{base}/issues/{delegated['id']}"
    card = owner.patch(route, json={"status": "in_review"}).json()
    action = {"action": "accept", "expectedUpdatedAt": card["updatedAt"]}
    assert reviewer.post(route + "/workbench-action", json=action).status_code == 403
    role = owner.post(f"{base}/roles", json={"name": "验收", "permissions": ["approve_actions"]}).json()["id"]
    for user in (worker, reviewer):
        assert owner.put(f"{base}/members/{user.member_id}/roles", json={"roleIds": [role]}).status_code == 200
    assert worker.post(route + "/workbench-action", json=action).status_code == 403
    assert reviewer.post(route + "/workbench-action", json=action).json()["status"] == "done"
