"""Message-to-task submissions keep the source and channel ACL through dispatch."""
from concurrent.futures import ThreadPoolExecutor

from src.web import app_channel_agents
from src.workflow.tasks.tasks import TaskLedger
from tests.unit.test_member_agents import _finish, _join, home  # noqa: F401
from tests.unit.test_team_channels import _create


def _message(client, channel, text, **fields):
    reply = client.post(f"{channel}/messages", json={"body": text, **fields})
    assert reply.status_code == 200, reply.text
    return reply.json()["id"]


def _submission(client, route, **body):
    result = client.post(route, json={"clientId": "submit-1", "title": "核对任务", **body})
    assert result.status_code == 201, result.text
    return result.json()


def test_message_task_binds_exact_source_and_live_channel_acl(home):
    owner, reader = home["owner"], _join(home)
    outsider = _join(home, "other@example.test")
    channel = _create(home, "work", visibility="private", people=[reader.member_id])
    other = _create(home, "separate")
    root = _message(owner, channel, "当前话题")
    message = _message(reader, channel, "任务参考材料", threadId=root, openThread=True)
    wrong = _message(owner, other, "不属于来源频道")
    route = f"{channel}/messages/{message}/task"
    assignee = {"type": "person", "id": reader.member_id}
    options = reader.get(route)
    assert options.status_code == 200, options.text
    assert assignee in [{key: option[key] for key in assignee} for option in options.json()["candidates"]]
    request = {"clientId": "submit-1", "title": "核对任务", "assignee": assignee}
    assert owner.post(f"{channel}/messages/{wrong}/task", json=request).status_code == 404
    assert outsider.get(route).status_code == 404
    assert outsider.post(route, json=request).status_code == 404

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(lambda _: _submission(reader, route, assignee=assignee), range(2))
    assert first == second and "dispatch" not in first
    issue = first["issue"]
    channel_id = channel.rsplit("/", 1)[1]
    assert issue["description"] == "任务参考材料"
    assert issue["source"] == {"type": "message", "channelId": channel_id, "messageId": message, "threadId": root}
    assert issue["channelId"] == issue["audience"]["channelId"] == channel_id
    assert reader.post(route, json={**request, "title": "不同的内容"}).status_code == 400
    issues = f"{home['base']}/issues"
    assert [row["id"] for row in reader.get(issues).json()["issues"]] == [issue["id"]]
    [card] = reader.get(f"{channel}/board").json()["items"]
    assert (card["messageId"], card["threadId"], card["issueNumber"]) == (message, root, issue["number"])
    assert outsider.get(issues).json()["issues"] == []
    detail = f"{issues}/by-number/{issue['number']}"
    assert outsider.get(detail).status_code == 404
    share = owner.put(f"{issues}/{issue['id']}/audience", json={"mode": "everyone"})
    assert share.status_code == 403, share.text
    assert owner.delete(f"{channel}/members/people/{reader.member_id}").status_code == 204
    assert reader.get(issues).json()["issues"] == [] and reader.get(detail).status_code == 404


async def test_agent_message_task_uses_one_run_and_projects_its_result(home, monkeypatch):
    owner = home["owner"]
    channel = _create(home, "agent-board")
    assert owner.post(f"{channel}/members", json={"agentId": home['agent']['id']}).status_code == 204
    message = _message(owner, channel, "只把这一条带入任务")
    _message(owner, channel, "切勿读取其他频道消息")
    route = f"{channel}/messages/{message}/task"
    assignee = {"type": "agent", "id": home["agent"]["id"]}
    service = home["service"]

    async def execute(task, _work, _role, _staff, check):
        check()
        assert "只把这一条带入任务" in task.prompt and "请生成清单" in task.prompt
        assert "切勿读取其他频道消息" not in task.prompt
        return "合成任务结果"

    monkeypatch.setattr(service, "execute", execute)
    monkeypatch.setattr(service, "on_update", lambda task: app_channel_agents.on_update(home["root"], task))
    first = _submission(owner, route, assignee=assignee, description="请生成清单")
    repeated = _submission(owner, route, assignee=assignee, description="请生成清单")
    task_id = first["dispatch"]["taskId"]
    assert repeated["dispatch"]["taskId"] == task_id
    assert first["dispatch"]["state"] == "todo" and list(home["pool"].jobs) == [task_id]
    assert len(TaskLedger(home["root"]).list()) == 1
    await _finish(home["pool"], task_id)
    app_channel_agents.sweep(home["root"])
    issue = first["issue"]
    detail = f"{home['base']}/issues/by-number/{issue['number']}"
    final = owner.get(detail).json()
    assert final["status"] == "done"
    assert final["channelDispatch"] == {"taskId": task_id, "state": "done", "result": "合成任务结果"}
    [card] = owner.get(f"{channel}/board").json()["items"]
    assert card["state"] == "done" and card["resultPreview"] == "合成任务结果"
    assert len(owner.get(f"{channel}/messages").json()["messages"]) == 2
    changed = owner.patch(f"{home['base']}/issues/{issue['id']}", json={"status": "canceled"})
    assert changed.status_code == 200, changed.text
    app_channel_agents.sweep(home["root"])
    assert owner.get(detail).json()["status"] == "canceled"
    assert owner.get(f"{channel}/board").json()["items"][0]["state"] == "canceled"


def test_board_link_follows_a_message_moved_into_a_thread(home):
    owner = home["owner"]
    channel = _create(home, "move-source")
    message = _message(owner, channel, "核对测试报告")
    last = _message(owner, channel, "同一段对话")
    candidates = owner.get(f"{channel}/messages/{message}/task").json()["candidates"]
    assignee = next(row for row in candidates if row["type"] == "person")
    issue = _submission(owner, f"{channel}/messages/{message}/task",
                        assignee={"type": assignee["type"], "id": assignee["id"]})["issue"]
    thread = owner.post(f"{home['base']}/threads", json={
        "channelId": channel.rsplit("/", 1)[1], "firstMessageId": message, "lastMessageId": last,
    })
    assert thread.status_code == 201, thread.text
    thread_id = thread.json()["id"]
    assert owner.post(f"{home['base']}/threads/{thread_id}/move", json={}).status_code == 200
    [card] = owner.get(f"{channel}/board").json()["items"]
    assert (card["messageId"], card["threadId"]) == (message, thread_id)
    detail = f"{home['base']}/issues/by-number/{issue['number']}"
    assert owner.get(detail).json()["source"]["threadId"] == thread_id
    assert owner.post(f"{home['base']}/threads/{thread_id}/return", json={}).status_code == 200
    [card] = owner.get(f"{channel}/board").json()["items"]
    assert card["messageId"] == message and "threadId" not in card
