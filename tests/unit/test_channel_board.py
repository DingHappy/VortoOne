"""A channel board reads real work without widening channel or task visibility."""
from fastapi.testclient import TestClient

from src.workflow.board.store import Board
from src.workflow.tasks.tasks import BackgroundTask, TaskLedger
from tests.unit.test_app_mission_drafts import _draft
from tests.unit.test_channel_recommendation_confirm import (
    _confirm, _enable_fake_task_execution, _preview_token, preview, seeded_preview,  # noqa: F401
)
from tests.unit.test_member_agents import _finish, _join, home  # noqa: F401
from tests.unit.test_team_channels import _create


def _read(client, channel, **params):
    response = client.get(f"{channel}/board", params=params)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def test_board_projects_own_channel_runs_and_missions_with_live_source_links(home):
    owner, member, outsider = home["owner"], _join(home), _join(home, "outsider@example.test")
    channel = _create(home, "board-project", visibility="private", people=[member.member_id])
    other = _create(home, "board-separate")
    assert _read(member, channel) == {"items": [], "hasMore": False}
    assert not Board(home["root"]).path.exists()
    assert outsider.get(f"{channel}/board").status_code == 404
    assert TestClient(home["app"]).get(f"{channel}/board").status_code == 401
    assert owner.get(f"{home['base']}/channels/{home['channel']}/board").status_code == 404

    agent, staff = home["agent"], home["staff"]
    for room in (channel, other):
        added = owner.post(f"{room}/members", json={"agentId": agent["id"]})
        assert added.status_code == 204, added.text
    root = owner.post(f"{channel}/messages", json={"body": "项目资料"}).json()["id"]
    response = owner.post(f"{channel}/messages", json={
        "body": f"@{staff['id']}　核对里程碑\n并列出风险", "threadId": root, "openThread": True,
    })
    assert response.status_code == 200, response.text
    trigger = response.json()["id"]
    ledger = TaskLedger(home["root"])
    [task] = ledger.list()
    draft = _draft(home, root, title="跟踪专项任务")
    result = _read(member, channel)
    rows = {row["kind"]: row for row in result["items"]}
    assert not result["hasMore"] and set(rows) == {"run", "mission"}
    assert {key: rows["run"][key] for key in ("id", "title", "state", "threadId", "messageId", "assigneeName")} == {
        "id": task.id, "title": "核对里程碑 并列出风险", "state": "todo", "threadId": root,
        "messageId": trigger, "assigneeName": agent["name"],
    }
    assert rows["mission"]["id"] == draft["id"] and rows["mission"]["threadId"] == root
    assert rows["mission"]["state"] == "todo"
    assert _read(owner, other)["items"] == []

    task.status = "running"
    assert ledger.save(task)
    assert next(row for row in _read(member, channel)["items"] if row["id"] == task.id)["state"] == "in_progress"
    task.status = "done"
    task.result = "内部任务台账中的正文"
    assert ledger.save(task)
    result = _read(member, channel, limit=1)
    assert [row["id"] for row in result["items"]] == [draft["id"]] and result["hasMore"]
    result = _read(member, channel)
    assert [row["state"] for row in result["items"]] == ["todo", "done"]
    assert "内部任务台账中的正文" not in str(result)

    foreign_root = owner.post(f"{other}/messages", json={"body": "另一频道的资料"}).json()["id"]
    task.collaboration["dispatch"]["channel"]["thread"] = foreign_root
    assert ledger.save(task)
    for malformed in ("broken", {"dispatch": ["broken"]}, {"dispatch": {
        "source": "staff", "member": staff["id"], "channel": {
            "id": channel.rsplit("/", 1)[1], "privateDraft": "true", "thread": root, "message": trigger,
        },
    }}):
        damaged = BackgroundTask.new("delegation", "这段私有草稿正文永远不可见")
        damaged.collaboration = malformed
        assert ledger.save(damaged)
    [mission, run] = _read(member, channel)["items"]
    assert mission["kind"] == "mission" and run["id"] == task.id
    assert "threadId" not in run and run["messageId"] == trigger


async def test_private_agent_work_and_result_visible_only_to_the_exact_initiator(preview, monkeypatch):
    channel = preview["team_channel"]
    token = _preview_token(preview, monkeypatch, "agent")
    actual_result = "验收🗂" * 190
    _enable_fake_task_execution(preview, monkeypatch, actual_result)
    response = _confirm(preview, token)
    assert response.status_code == 200, response.text
    task_id = response.json()["taskId"]
    [queued] = _read(preview["initiator"], channel)["items"]
    assert queued["id"] == task_id and queued["state"] == "todo"
    assert queued["title"] == "列出两个定位步骤"
    assert "resultPreview" not in queued
    for other in (preview["owner"], preview["member"]):
        assert _read(other, channel) == {"items": [], "hasMore": False}
    await _finish(preview["pool"], task_id)
    completed = _confirm(preview, token)
    assert completed.json()["status"] == "agent_completed"
    [done] = _read(preview["initiator"], channel)["items"]
    assert done["state"] == "done" and done["resultPreview"] == actual_result[:500]
    assert all(key not in done for key in ("threadId", "messageId", "issueId"))
    for other in (preview["owner"], preview["member"]):
        assert _read(other, channel) == {"items": [], "hasMore": False}


def test_channel_board_reads_only_visible_linked_issues_and_tracks_current_status(preview, monkeypatch):
    channel = preview["team_channel"]
    observer = _join(preview, email="observer@example.test", name="观察者")
    assert preview["owner"].post(f"{channel}/members", json={"userId": observer.member_id}).status_code == 204
    token = _preview_token(preview, monkeypatch, "person")
    receipt = _confirm(preview, token).json()
    assert receipt["status"] == "assigned"
    issue_id = receipt["issueId"]
    board_url = f"{preview['base']}/issues"
    unrelated = preview["owner"].post(board_url, json={"title": "普通看板任务"})
    assert unrelated.status_code == 200, unrelated.text
    assert _read(observer, channel)["items"] == []
    for viewer in (preview["initiator"], preview["member"], preview["owner"]):
        [assigned] = _read(viewer, channel)["items"]
        assert assigned["id"] == issue_id and assigned["issueNumber"] == receipt["issueNumber"]
        assert assigned["kind"] == "assignment" and assigned["state"] == "todo"
        assert "resultPreview" not in assigned
    changed = preview["member"].patch(f"{board_url}/{issue_id}", json={"status": "done"})
    assert changed.status_code == 200, changed.text
    assert _read(preview["initiator"], channel)["items"][0]["state"] == "done"


def test_only_the_original_person_suggestion_has_a_direct_completion(preview, monkeypatch):
    worker, lead = preview["member"], preview["initiator"]
    issues = f"{preview['base']}/issues"
    receipt = _confirm(preview, _preview_token(preview, monkeypatch, "person")).json()
    path = f"{issues}/{receipt['issueId']}"
    card = worker.get(f"{issues}/by-number/{receipt['issueNumber']}").json()
    # A manual card with identical content, audience and assignee still needs review.
    copy = lead.post(issues, json={key: card[key] for key in ("title", "description", "assignee", "audience")})
    assert copy.status_code == 200, copy.text
    assert worker.patch(f"{issues}/{copy.json()['id']}", json={"status": "done"}).status_code == 403
    for patch in ({"columnId": "col-done"}, {"status": "done", "title": "改名"}, {"status": "done", "criteria": []}):
        assert worker.patch(path, json=patch).status_code == 403
    assert worker.patch(path, json={"status": "in_progress"}).status_code == 200
    assert worker.patch(path, json={"status": "done"}).status_code == 403
    submitted = worker.patch(path, json={"status": "in_review"}).json()
    assert submitted["status"] == "in_review"
    assert worker.patch(path, json={"status": "done"}).status_code == 403
    assert worker.post(path + "/workbench-action", json={
        "action": "accept", "expectedUpdatedAt": submitted["updatedAt"],
    }).status_code == 403
    assert lead.patch(path, json={"status": "todo"}).status_code == 200
    assert worker.patch(path, json={"status": "done"}).status_code == 403


def test_channel_assignment_reassigned_back_to_original_member_still_needs_review(preview, monkeypatch):
    worker, lead = preview["member"], preview["initiator"]
    receipt = _confirm(preview, _preview_token(preview, monkeypatch, "person")).json()
    path = f"{preview['base']}/issues/{receipt['issueId']}"
    for assignee in (None, {"type": "person", "id": worker.member_id}):
        assert lead.patch(path, json={"assignee": assignee}).status_code == 200
    assert worker.patch(path, json={"status": "done"}).status_code == 403
