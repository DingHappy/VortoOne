"""Message-to-task submissions keep the source and channel ACL through dispatch."""
import json
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from types import SimpleNamespace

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


async def test_channel_draft_carries_long_source_once_and_keeps_trailing_criteria(home, monkeypatch):
    owner = home["owner"]
    channel = _create(home, "channel-draft-budget")
    agent = home["agent"]["id"]
    assert owner.post(f"{channel}/members", json={"agentId": agent}).status_code == 204
    source = "原始需求" + "资料" * 1480 + "仅限内部使用。"
    message = _message(owner, channel, source)
    route = f"{channel}/messages/{message}/task"
    prompts = []

    async def execute(task, _work, _role, _staff, check):
        check()
        prompts.append(task.prompt)
        return "准备好了"

    monkeypatch.setattr(home["service"], "execute", execute)
    assignee = {"type": "agent", "id": agent}
    result = _submission(owner, route, assignee=assignee, criteria=["逐项说明", "末条约束"])
    await _finish(home["pool"], result["dispatch"]["taskId"])
    [prompt] = prompts
    assert prompt.count("原始需求") == 1 and source in prompt and "逐项说明" in prompt and "末条约束" in prompt


def test_rejects_over_budget_channel_draft_before_creating_work(home):
    from src.web import app_views
    from src.workflow.board.store import Board

    owner = home["owner"]
    channel = _create(home, "channel-draft-overflow")
    agent = home["agent"]["id"]
    assert owner.post(f"{channel}/members", json={"agentId": agent}).status_code == 204
    message = _message(owner, channel, "首条材料" + "长文" * 760 + "文末限制")
    route = f"{channel}/messages/{message}/task"
    body = {"clientId": "too-long", "title": "整理材料", "assignee": {"type": "agent", "id": agent},
            "description": "定制要求" + "内容" * 1220, "criteria": ["最后一项不能省略" * 8]}
    rejected = owner.post(route, json=body)
    assert rejected.status_code == 400 and "过长" in rejected.text
    assert not Board(home["root"]).issues() and not TaskLedger(home["root"]).list() and not home["pool"].jobs
    assert _submission(owner, route, assignee={"type": "person", "id": app_views.owner_id(home["root"])},
                       description=body["description"], criteria=body["criteria"])["issue"]["number"] == 1


async def test_agent_message_task_uses_one_run_and_projects_its_result(home, monkeypatch):
    owner = home["owner"]
    channel = _create(home, "agent-board")
    assert owner.post(f"{channel}/members", json={"agentId": home['agent']['id']}).status_code == 204
    source = "只把这一条带入任务" + "材料" * 520 + "限定范围在最后"
    message = _message(owner, channel, source)
    _message(owner, channel, "切勿读取其他频道消息")
    route = f"{channel}/messages/{message}/task"
    assignee = {"type": "agent", "id": home["agent"]["id"]}
    service = home["service"]

    async def execute(task, _work, _role, _staff, check):
        check()
        assert source in task.prompt and "请生成清单" in task.prompt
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
    assert final["status"] == "in_review"
    assert final["channelDispatch"] == {"taskId": task_id, "state": "in_review", "result": "合成任务结果",
                                        "revision": 1, "canAccept": True, "canRequestChanges": True}
    [card] = owner.get(f"{channel}/board").json()["items"]
    assert card["state"] == "in_review" and card["resultPreview"] == "合成任务结果"
    assert len(owner.get(f"{channel}/messages").json()["messages"]) == 2
    changed = owner.patch(f"{home['base']}/issues/{issue['id']}", json={"status": "canceled"})
    assert changed.status_code == 200, changed.text
    app_channel_agents.sweep(home["root"])
    assert owner.get(detail).json()["status"] == "canceled"
    assert owner.get(f"{channel}/board").json()["items"][0]["state"] == "canceled"


def test_board_blockers_require_the_visible_current_dispatch_and_live_ledger(home, monkeypatch):
    from src.workflow.board.channel_tasks import sync_message_task

    owner, reader = home["owner"], _join(home)
    outsider = _join(home, "outsider@example.test")
    channel = _create(home, "blockers", visibility="private", people=[reader.member_id])
    agent = home["agent"]["id"]
    assert owner.post(f"{channel}/members", json={"agentId": agent}).status_code == 204
    source = _message(owner, channel, "交付材料")
    saved = _submission(owner, f"{channel}/messages/{source}/task", assignee={"type": "agent", "id": agent})
    issue = saved["issue"]
    issues = f"{home['base']}/issues"
    detail = f"{issues}/by-number/{issue['number']}"
    ledger = TaskLedger(home["root"])
    task = ledger.load(saved["dispatch"]["taskId"])

    def publish(status):
        task.status = status
        assert ledger.save(task)
        sync_message_task(home["root"], task)

    def badge():
        [row] = reader.get(issues).json()["issues"]
        assert row["status"] == "in_progress" and "channelDispatch" not in row
        assert "private-content" not in json.dumps(row)
        assert reader.get(detail).json()["blocked"] == row["blocked"]
        return row["blocked"]

    task.collaboration["approval"] = {"status": "pending", "payload": {"message": "private-content"}}
    publish("paused")
    assert badge() is None
    publish("blocked")
    blocked = badge()
    assert set(blocked) == {"reason", "since"} and blocked["reason"] == "waiting_approval" and blocked["since"]
    task.collaboration.pop("approval")
    task.collaboration["quota"] = {"status": "waiting", "reason": "private-content"}
    publish("blocked")
    assert badge()["reason"] == "paused"
    task.collaboration.pop("quota")
    task.collaboration["questions"] = [{"status": "open", "question": "private-content"}]
    publish("blocked")
    assert badge()["reason"] == "waiting_input"
    # Both resumption and a mismatching record invalidate the receipt before the next sync.
    task.status = "running"
    assert ledger.save(task)
    assert badge() is None
    task.status = "blocked"
    where = task.collaboration["dispatch"]["channel"]
    actor, where["actorId"] = where["actorId"], "someone-else"
    assert ledger.save(task)
    assert badge() is None
    where["actorId"] = actor
    assert ledger.save(task)

    # An ordinary active dispatch on the same board must not trigger another ledger read.
    other = _message(owner, channel, "其他材料")
    response = owner.post(f"{channel}/messages/{other}/task", json={
        "clientId": "submit-2", "title": "进行中", "assignee": {"type": "agent", "id": agent}})
    assert response.status_code == 201
    running = ledger.load(response.json()["dispatch"]["taskId"])
    running.status = "running"
    assert ledger.save(running)
    sync_message_task(home["root"], running)
    loads = []
    load = TaskLedger.load

    def counted(self, tid, **kwargs):
        loads.append(tid)
        return load(self, tid, **kwargs)

    monkeypatch.setattr(TaskLedger, "load", counted)
    assert outsider.get(issues).json()["issues"] == []
    assert outsider.get(detail).status_code == 404
    assert reader.get(issues, params={"q": "unrelated"}).json()["issues"] == []
    assert loads == []
    rows = reader.get(issues).json()["issues"]
    assert len(rows) == 2 and [row["id"] for row in rows if row["blocked"]] == [issue["id"]]
    assert loads == [task.id]
    # Moving the work to a person severs the live binding without changing its stage.
    moved = owner.patch(f"{issues}/{issue['id']}", json={"assignee": {"type": "person", "id": reader.member_id}})
    assert moved.status_code == 200 and moved.json()["blocked"] is None
    loads.clear()
    assert all(row["blocked"] is None for row in reader.get(issues).json()["issues"])
    assert loads == []


async def test_member_work_routes_review_to_initiator_and_acceptance_to_owner(home, monkeypatch):
    owner, initiator = home["owner"], _join(home)
    ordinary = _join(home, "ordinary@example.test")
    owner.headers.update({"Origin": "http://testserver"})
    channel = _create(home, "member-review", people=[initiator.member_id, ordinary.member_id])
    agent = home["agent"]["id"]
    assert owner.post(f"{channel}/members", json={"agentId": agent}).status_code == 204
    message = _message(initiator, channel, "核对退款记录")

    async def execute(_task, _work, _role, _staff, check):
        check()
        return "退款记录已核对"

    monkeypatch.setattr(home["service"], "execute", execute)
    work = _submission(initiator, f"{channel}/messages/{message}/task", assignee={"type": "agent", "id": agent})
    task_id = work["dispatch"]["taskId"]
    await _finish(home["pool"], task_id)
    app_channel_agents.sweep(home["root"])

    def waiting(browser):
        result = browser.get(f"{home['base']}/notifications?filter=waiting")
        assert result.status_code == 200, result.text
        return [item for item in result.json()["items"] if item["kind"] == "work_review"]

    [owner_item], [member_item] = waiting(owner), waiting(initiator)
    assert owner_item["source"] == member_item["source"]
    assert owner_item["id"] != member_item["id"]
    assert owner_item["allowedActions"] == ["accept"]
    assert member_item["allowedActions"] == ["rework"]
    assert waiting(ordinary) == []
    issue_path = f"{home['base']}/issues/{work['issue']['id']}"
    card = owner.get(f"{home['base']}/issues/by-number/{work['issue']['number']}").json()
    # Manual sorting includes the existing column. Neither this nor a same-status
    # write hands off responsibility or makes an unreviewed delivery complete.
    for patch in ({"columnId": card["columnId"], "boardRank": 42}, {"status": "in_review"}):
        updated = ordinary.patch(issue_path, json=patch)
        assert updated.status_code == 200, updated.text
        assert updated.json()["boardRank"] == 42
        assert ordinary.patch(issue_path, json={"status": "done"}).status_code == 400
        assert waiting(owner) == [owner_item]
        assert waiting(initiator) == [member_item]

    review = f"{issue_path}/review"
    accept = {"action": "accept", "taskId": task_id, "revision": 1}
    assert initiator.post(review, json=accept).status_code == 403
    assert ordinary.post(review, json={**accept, "action": "rework", "note": "请改"}).status_code == 403
    assert owner.post(review, json=accept).status_code == 200
    assert waiting(owner) == waiting(initiator) == []


async def test_approval_of_a_new_spec_version_invalidates_review_of_the_bound_result(home, monkeypatch):
    from src.agents.principal import OWNER, Principal
    from src.web import app_channels, app_views
    from src.workflow.members.spec_cards import SpecCards
    from src.workflow.specs import render

    owner = home["owner"]
    owner.headers.update({"Origin": "http://testserver"})
    channel = _create(home, "spec-review")
    channel_id = channel.rsplit("/", 1)[1]
    agent = home["agent"]["id"]
    assert owner.post(f"{channel}/members", json={"agentId": agent}).status_code == 204
    channels = app_channels.channels(home["root"])
    cards = SpecCards(channels.registry.directory)
    actor = Principal(OWNER, app_views.owner_id(home["root"]), home["root"])

    def publish(version, criterion, thread=None):
        body = render(goal="退款验收", scenarios="线上订单退款", acceptance=[criterion])
        card = cards.submit(channel=channel_id, thread=thread or "product", staff="pm", agent=agent,
                            page="refund-spec", slug="refund-spec", title="退款规格", version=version,
                            acceptance=[criterion], body=body)
        cards.decide(card["id"], state="approved", person=actor.id, target=channel_id)
        post = channels.post(actor, channel_id, "批准的规格", thread=thread, card="spec:handoff:" + card["id"])
        cards.handed_off(card["id"], thread or post["id"])
        return card["id"], thread or post["id"]

    first_spec, thread = publish(1, "验证原路退款")
    message = _message(owner, channel, "执行退款验收", threadId=thread)

    async def execute(_task, _work, _role, _staff, check):
        check()
        return "原路退款通过"

    monkeypatch.setattr(home["service"], "execute", execute)
    work = _submission(owner, f"{channel}/messages/{message}/task", assignee={"type": "agent", "id": agent})
    task_id = work["dispatch"]["taskId"]
    assert TaskLedger(home["root"]).load(task_id).collaboration["dispatch"]["channel"]["specId"] == first_spec
    await _finish(home["pool"], task_id)
    app_channel_agents.sweep(home["root"])
    issue = work["issue"]
    detail = f"{home['base']}/issues/by-number/{issue['number']}"
    assert owner.get(detail).json()["channelDispatch"]["approvedSpec"]["version"] == 1
    publish(2, "同时验证换卡后的退款", thread)
    assert owner.get(detail).json()["channelDispatch"]["basisChanged"] is True
    action = owner.post(f"{home['base']}/issues/{issue['id']}/review",
                        json={"action": "accept", "taskId": task_id, "revision": 1})
    assert action.status_code == 409 and action.json()["error"]["code"] == "issue.work_changed"
    assert TaskLedger(home["root"]).load(task_id).collaboration["review"] == "pending"


async def test_channel_work_peer_rework_and_accept_are_bound_to_one_submission(home, monkeypatch):
    from src.agents.staff import execute_staff
    from src.memory import team_memory
    from src.workflow.board.channel_tasks import peer_id

    owner = home["owner"]
    owner.headers.update({"Origin": "http://testserver"})
    member = _join(home)
    channel = _create(home, "work-review", people=[member.member_id])
    author = home["agent"]["id"]
    reviewer = owner.post(f"{home['base']}/agents", json={"name": "复核", "handle": "reader"}).json()["id"]
    for agent in (author, reviewer):
        assert owner.post(f"{channel}/members", json={"agentId": agent}).status_code == 204
    message = _message(owner, channel, "核对本月数据")
    rule = team_memory.share(home["root"], "scope", "只统计本月", "owner")
    _message(owner, channel, "无关消息")
    contexts = []

    async def chat(messages, **kwargs):
        data = json.loads(messages[1]["content"])
        shared = data.pop("sharedContext")
        assert ("只统计本月" if not contexts else "只统计上月") in shared
        if contexts:
            assert "只统计本月" not in shared
        assert "无关消息" not in data.pop("draft")
        assignment = data.pop("assignment")
        assert ("逐项复核" in assignment) == (len(contexts) in (1, 3))
        contexts.append(data)
        return {"content": ["缺少样本，无法核对", "需要说明样本规模", "100 人中有 72 人完成", "本轮样本已核对"][len(contexts) - 1]}

    async def close():
        pass

    monkeypatch.setattr("src.llm.background.background_client",
                        lambda: SimpleNamespace(config=SimpleNamespace(), chat=chat, close=close))
    monkeypatch.setattr("src.llm.desktop_models.assigned", lambda _: "")
    monkeypatch.setattr("src.llm.providers.chat_target", lambda _: None)
    monkeypatch.setattr(home["service"], "execute", partial(execute_staff, home["root"]))
    created = _submission(owner, f"{channel}/messages/{message}/task", assignee={"type": "agent", "id": author},
                          criteria=["数字已核对"])
    issue, tid = created["issue"], created["dispatch"]["taskId"]
    url = f"{home['base']}/issues/{issue['id']}"
    detail = f"{home['base']}/issues/by-number/{issue['number']}"
    review = f"{url}/review"
    decision = {"taskId": tid, "revision": 1, "action": "accept"}

    def waiting(browser):
        result = browser.get(f"{home['base']}/notifications", params={"filter": "waiting"})
        assert result.status_code == 200, result.text
        return [row for row in result.json()["items"] if row["kind"] == "work_review"]

    await _finish(home["pool"], tid)
    app_channel_agents.sweep(home["root"])
    [notification] = waiting(owner)
    assert notification["source"]["taskId"] == tid and notification["source"]["revision"] == 1
    assert notification["source"]["issueNumber"] == issue["number"]
    assert set(notification["allowedActions"]) == {"check", "peer", "rework"}
    assert waiting(member) == []
    assert owner.get(detail).json()["status"] == "in_review"
    assert owner.patch(url, json={"status": "done"}).status_code == 400
    assert owner.post(review, json=decision).status_code == 400
    team_memory.edit(home["root"], rule["id"], "只统计上月", "owner")
    assert member.post(review, json=decision).status_code == 403
    invite = {**decision, "action": "peer", "agentId": reviewer}
    assert owner.post(review, json={**invite, "agentId": author}).status_code == 403
    assert member.post(review, json=invite).status_code == 403
    for _ in range(2):
        response = owner.post(review, json=invite)
        assert response.status_code == 200, response.text
        assert response.json()["channelDispatch"]["peer"]["state"] == "todo"
    assert len(home["pool"].jobs) == 2
    rework = {**decision, "action": "rework", "note": "按样本复核并说明"}
    assert owner.post(review, json=rework).status_code == 400
    await _finish(home["pool"], peer_id(tid, 1))
    assert contexts[1] == {"submission": "缺少样本，无法核对", "version": 1}
    assert owner.get(detail).json()["channelDispatch"]["peer"]["result"] == "需要说明样本规模"
    [card] = owner.get(f"{channel}/board").json()["items"]
    assert (card["state"], card["reviewer"], card["reviewState"]) == ("in_review", "reader", "done")
    criterion = issue["criteria"][0]
    check_url = f"{url}/criteria/{criterion['id']}"
    assert owner.put(check_url, json={"done": True}).status_code == 200
    returned = owner.post(review, json=rework)
    assert returned.status_code == 200, returned.text
    assert returned.json()["status"] == "todo" and not returned.json()["criteria"][0]["done"]
    assert owner.post(review, json=rework).status_code == 409
    assert waiting(owner) == []
    await _finish(home["pool"], tid)
    app_channel_agents.sweep(home["root"])
    assert contexts[2] == {"previousSubmission": "缺少样本，无法核对", "requestedChanges": "按样本复核并说明",
                           "peerFeedback": "需要说明样本规模"}
    latest = owner.get(detail).json()["channelDispatch"]
    [replacement] = waiting(owner)
    assert replacement["id"] != notification["id"] and replacement["source"]["revision"] == 2
    assert latest["revision"] == 2 and "peer" not in latest
    assert latest["history"] == [{"revision": 1, "result": "缺少样本，无法核对", "requestedChanges": "按样本复核并说明",
                                  "peer": {"handle": "reader", "result": "需要说明样本规模"}}]
    invite_latest = owner.post(review, json={**invite, "revision": 2})
    assert invite_latest.status_code == 200, invite_latest.text
    await _finish(home["pool"], peer_id(tid, 2))
    assert contexts[3] == {"submission": "100 人中有 72 人完成", "version": 2, "requestedChanges": "按样本复核并说明"}
    assert owner.put(check_url, json={"done": True}).status_code == 200
    assert owner.post(review, json=decision).status_code == 409
    accepted = owner.post(review, json={**decision, "revision": 2})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "done"
    assert waiting(owner) == []
    assert TaskLedger(home["root"]).load(tid).collaboration["review"] == "accepted"
    app_channel_agents.sweep(home["root"])
    [card] = owner.get(f"{channel}/board").json()["items"]
    assert card["state"] == "done" and card["resultPreview"] == "100 人中有 72 人完成"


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
