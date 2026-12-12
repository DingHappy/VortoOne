"""The owner can link a managed session to Work without lending its subscription."""
import asyncio
import json
import os
import sys
from uuid import uuid4

import httpx

from src.agents.codex_app_server import CodexAppServer
from src.agents.staff import execute_staff
from src.agents.worktree import personal_git
from src.utils.async_ops import timeout_scope
from src.workflow.staff import codex_session_control
from src.workflow.staff.registry import StaffRegistry
from tests.unit.test_channel_message_tasks import _message, _submission
from tests.unit.test_codex_session_control import PEER
from tests.unit.test_member_agents import _finish, _join, home  # noqa: F401
from tests.unit.test_personal_codex_privacy import codex_home  # noqa: F401
from tests.unit.test_team_channels import _create


def test_work_sources_progress_and_private_session_access(codex_home, monkeypatch):
    fixture = codex_home
    monkeypatch.setenv("VORTOONE_CODEX_SESSION_CONTROL", "1")
    observer = _join(fixture, "observer@example.test")
    outsider = _join(fixture, "outsider@example.test")
    local, owner, base, agent = (fixture[key] for key in ("local_owner", "owner", "base", "codex"))
    channel = _create(fixture, "payments", visibility="private", people=[observer.member_id])
    repo = f"{base}/personal-codex-agent/{agent}"
    assert owner.post(f"{channel}/members", json={"agentId": agent}).status_code == 204

    def create_work(path, title, assignee):
        message = _message(owner, path, title)
        issue = _submission(owner, f"{path}/messages/{message}/task", title=title,
                            assignee={"type": "person", "id": assignee})["issue"]
        return issue, {"channelId": path.rsplit("/", 1)[1], "messageId": message, "issueId": issue["id"]}

    # Use separate card requests since message-to-work uses owner-global idempotency.
    message = _message(owner, channel, "退款修复")
    refund, source = create_work(channel, "合成退款回归", observer.member_id)
    isolated = _create(fixture, "access", visibility="private", people=[outsider.member_id])
    other_msg = _message(owner, isolated, "合成登录回归")
    other = owner.post(f"{isolated}/messages/{other_msg}/task", json={"clientId": "login-fixture", "title": "合成登录回归",
                       "assignee": {"type": "person", "id": outsider.member_id}})
    assert other.status_code == 201, other.text
    login = other.json()["issue"]

    first = local.post(f"{repo}/sessions", json={"title": "私人退款", "managed": True, "controller": "agent", "work": source})
    assert first.status_code == 201, first.text
    session = f"{repo}/sessions/{first.json()['id']}"
    second = local.post(f"{repo}/sessions", json={"title": "私人登录", "managed": True,
                                                "work": {"channelId": login["channelId"], "issueId": login["id"]}})
    assert second.status_code == 201, second.text
    sibling = f"{repo}/sessions/{second.json()['id']}"
    state = local.get(f"{session}/runtime").json()
    assert state["work"]["id"] == refund["id"] and state["controller"] == "agent"
    assert local.get(f"{sibling}/runtime").json()["work"]["id"] == login["id"]
    forged = local.post(f"{repo}/sessions", json={"title": "错误来源", "managed": True, "work": {**source, "messageId": message}})
    assert forged.status_code == 422

    paths = [f"{repo}/sessions", f"{repo}/overview", f"{session}/runtime", f"{session}/history", f"{session}/events"]
    for member in (observer, outsider):
        for path in paths:
            assert member.get(path).status_code in {403, 404}
        assert member.post(f"{session}/commands", json={"commandId": str(uuid4()), "action": "takeover",
                                                          "expectedControlEpoch": 0}).status_code in {403, 404}
    assert outsider.get(f"{base}/issues/by-number/{refund['number']}").status_code == 404
    conflict = _message(observer, channel, "@codex-chat 直接改接口", threadId=source["messageId"])
    assert conflict and not fixture["pool"].jobs
    assert local.get(f"{session}/events").json()["events"] == []
    assert [request["id"] for request in local.get(f"{session}/runtime").json()["work"]["requests"]] == [conflict]
    _message(observer, channel, f"@codex-chat #{refund['number']} 进展如何？", threadId=source["messageId"])
    progress = observer.get(f"{channel}/messages", params={"threadId": source["messageId"]}).json()["messages"]
    assert any(row["author"]["id"] == agent and refund["title"] in row["body"] for row in progress)
    assert not fixture["pool"].jobs
    dismiss = f"{session}/work-requests/{conflict}/dismiss"
    assert observer.post(dismiss, json={"workVersion": state["work"]["version"]}).status_code in {403, 404}
    dismissed = local.post(dismiss, json={"workVersion": state["work"]["version"]})
    assert dismissed.status_code == 200, dismissed.text
    assert local.get(f"{session}/runtime").json()["work"]["requests"] == []

    before = local.get(f"{sibling}/runtime").json()["controlEpoch"]
    takeover = local.post(f"{session}/commands", json={"commandId": str(uuid4()), "action": "takeover",
                                                       "expectedControlEpoch": 0})
    assert takeover.status_code == 202, takeover.text
    assert local.get(f"{sibling}/runtime").json()["controlEpoch"] == before

    question = {"q": "退款和登录分别有什么进展？", "clientId": str(uuid4())}
    asked = local.post(f"{repo}/overview", json=question)
    assert asked.status_code == 200, asked.text
    assert {row["id"] for row in asked.json()["works"]} == {refund["id"], login["id"]}
    assert all(issue["title"] in asked.json()["answer"] for issue in (refund, login))
    for item in asked.json()["works"]:
        assert item["updatedAt"] and "assignee" in item
    assert len(local.post(f"{repo}/overview", json=question).json()["conversation"]) == 1
    assert local.get(f"{repo}/overview").json()["conversation"][0]["question"] == question["q"]
    inbox = local.post(f"{base}/dms", json={"agentId": agent, "agentInbox": True}).json()
    legacy = local.post(f"{base}/dms", json={"agentId": agent, "sessionId": "default"}).json()
    assert inbox["agentInbox"] and inbox["channelId"] != legacy["channelId"]
    assert not fixture["pool"].jobs

    # A known channel member only sees deliberately selected progress text.
    shared = {"commandId": str(uuid4()), "workVersion": state["work"]["version"], "text": "已核对合成退款用例"}
    posted = local.post(f"{session}/share", json=shared)
    assert posted.status_code == 200, posted.text
    assert local.post(f"{session}/share", json=shared).json() == posted.json()
    thread = observer.get(f"{channel}/messages", params={"threadId": source["messageId"]}).json()
    assert sum(row["body"] == shared["text"] for row in thread["messages"]) == 1
    assert "私人退款" not in str(thread) and question["q"] not in str(thread)

    changed = owner.patch(f"{base}/issues/{refund['id']}", json={"description": "新范围先确认"})
    assert changed.status_code == 200, changed.text
    assert local.get(f"{session}/runtime").json()["work"]["changed"] is True
    refused = local.post(f"{session}/commands", json={"commandId": str(uuid4()), "action": "release",
                                                      "expectedControlEpoch": 1})
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "work_changed"

    # Toggling off the runtime preserves the controller and keeps legacy sends fenced.
    monkeypatch.setenv("VORTOONE_CODEX_SESSION_CONTROL", "0")
    disabled = local.get(f"{session}/runtime").json()
    assert (disabled["controller"], disabled["controlEpoch"], disabled["status"]) == ("human", 1, "offline")
    assert local.get(f"{session}/history").status_code == 200
    opened = local.post(f"{base}/dms", json={"agentId": agent, "sessionId": first.json()["id"]}).json()
    old_entry = local.post(f"{base}/channels/{opened['channelId']}/messages", json={"body": "旧路径也不能补跑"})
    assert old_entry.status_code == 409 and not fixture["pool"].jobs


async def test_two_sessions_and_owner_confirmed_project_review(
        codex_home, monkeypatch, tmp_path, isolated_personal_codex_git):
    fixture = codex_home
    root, base, owner, local, pool, service = (fixture[key] for key in ("root", "base", "owner", "local_owner", "pool", "service"))
    monkeypatch.setenv("VORTOONE_CODEX_SESSION_CONTROL", "1")
    monkeypatch.setenv("VORTOONE_CODEX_SESSION_PROJECTS", "1")
    repo = tmp_path / "refund-repository"
    repo.mkdir()
    personal_git(repo, "init")
    personal_git(repo, "config", "user.name", "Work fixture")
    personal_git(repo, "config", "user.email", "fixture@example.test")
    (repo / "refund.txt").write_text("baseline\n")
    personal_git(repo, "add", "refund.txt")
    personal_git(repo, "commit", "-m", "Synthetic refund fixture")
    monkeypatch.setattr("src.workflow.staff.projects.target", lambda name: {"name": name, "repo_root": str(repo), "port": 8013})
    observer = _join(fixture, "refund-reviewer@example.test")
    outsider = _join(fixture, "login-reviewer@example.test")
    channel = _create(fixture, "refund-project", visibility="private", people=[observer.member_id])
    other_channel = _create(fixture, "login-project", visibility="private", people=[outsider.member_id])

    def create_work(path, client_id, title, assignee):
        message = _message(owner, path, title)
        result = owner.post(f"{path}/messages/{message}/task", json={"clientId": client_id, "title": title,
                            "criteria": ["核对变更"], "assignee": {"type": "person", "id": assignee}})
        assert result.status_code == 201, result.text
        issue = result.json()["issue"]
        return issue, {"channelId": issue["channelId"], "issueId": issue["id"], "messageId": message}

    issue, source = create_work(channel, "refund-work", "退款回归", observer.member_id)
    _, sibling_source = create_work(other_channel, "login-work", "登录回归", outsider.member_id)
    alex = local.post(f"{base}/personal-codex-agent", json={"name": "Alex", "handle": "alex-review", "project": "refund-fixture"})
    assert alex.status_code == 200, alex.text
    agent = alex.json()["id"]
    reviewer = fixture["agent"]["id"]
    registry = StaffRegistry(root)
    member = registry.member("alex-review")
    registry.register_member({**member, "limits": {**member["limits"], "parallel": 2}})
    for channel_agent in (agent, reviewer):
        assert owner.post(f"{channel}/members", json={"agentId": channel_agent}).status_code == 204

    peer_inputs = []

    async def execute(task, work, role, member, check):
        if member["engine"] == "codex":
            return await execute_staff(root, task, work, role, member, check)
        from src.workflow.board.channel_tasks import draft_context

        check()
        peer_inputs.append(draft_context(root, task))
        return "已核对提交的合成证据"

    monkeypatch.setattr(service, "execute", execute)
    launched, tasks = {}, []

    async def launch(cwd, *, runtime_dir, write, on_message, on_disconnect):
        assert write
        sid = runtime_dir.parent.name
        log = tmp_path / f"{sid}.jsonl"
        read, send = os.pipe()
        thread, turn, next_turn = (str(uuid4()) for _ in range(3))
        launched[sid] = (cwd, read, send, log, thread, turn, next_turn)
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-u", "-c", PEER, str(log), str(read), thread, turn, next_turn,
            cwd=cwd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, pass_fds=(read,),
        )
        return await CodexAppServer.from_process(proc, cwd=cwd, on_message=on_message, on_disconnect=on_disconnect)

    monkeypatch.setattr(CodexAppServer, "launch", staticmethod(launch))
    listing = f"{base}/personal-codex-agent/{agent}/sessions"
    issue_api = f"{base}/issues/{issue['id']}"
    issue_detail = f"{base}/issues/by-number/{issue['number']}"
    private_text = "合成私人输入 只能留在本机会话里"
    summary = "已修复合成退款回归，变更证据以提交摘要为准。"

    transport = httpx.ASGITransport(app=local.app, client=("127.0.0.1", 49152))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1",
                                 headers={"Authorization": local.headers["Authorization"]}) as client:
        async def make_session(where, title):
            result = await client.post(listing, json={"title": title, "managed": True, "controller": "agent", "work": where})
            assert result.status_code == 201, result.text
            sid = result.json()["id"]
            dm = await client.post(f"{base}/dms", json={"agentId": agent, "sessionId": sid})
            assert dm.status_code == 200, dm.text
            return sid, f"{base}/channels/{dm.json()['channelId']}/messages"

        async def start(sid, dm, text, *, next_turn=False):
            before = set(pool.jobs)
            sent = await client.post(dm, json={"body": text, "clientId": str(uuid4())})
            assert sent.status_code == 200, sent.text
            task_id, = set(pool.jobs) - before
            task = asyncio.create_task(_finish(pool, task_id))
            tasks.append(task)
            async with timeout_scope(6):
                while not task.done():
                    running = (await client.get(f"{listing}/{sid}/runtime")).json()
                    if running.get("turnId"):
                        assert running["turnId"] == launched[sid][6 if next_turn else 5]
                        return task_id, task, running
                    await asyncio.sleep(0)
            await task
            raise AssertionError("missing managed turn")

        async def finish(sid, job, text):
            cwd, _, send, *_ = launched[sid]
            (cwd / "refund.txt").write_text(text)
            os.write(send, b"x")
            await asyncio.wait_for(job[1], timeout=6)
            del pool.jobs[job[0]]

        async def preview(path):
            result = await client.get(path)
            assert result.status_code == 200 and result.headers["Cache-Control"] == "no-store", result.text
            return result.json()

        async def confirm(path, view, *, command=None, chosen_summary=summary, expected=200, **changed):
            assert view["delivery"] is not None
            current = view["current"] or {}
            inputs = {"commandId": command or str(uuid4()), "workVersion": view["work"]["version"],
                      "expectedTaskId": current.get("taskId"), "expectedRevision": current.get("revision"),
                      "deliveryId": view["delivery"]["id"], "summary": chosen_summary, **changed}
            response = await client.post(path, json=inputs)
            assert response.status_code == expected, response.text
            return response.json()

        try:
            sid, dm = await make_session(source, "私人退款开发")
            sibling, sibling_dm = await make_session(sibling_source, "私人登录开发")
            path = f"{listing}/{sid}/work-submission"
            assert (await preview(path))["canSubmit"] is False
            first = await start(sid, dm, private_text)
            independent = await start(sibling, sibling_dm, "另一条合成会话")
            taken = await client.post(f"{listing}/{sid}/commands", json={"commandId": str(uuid4()), "action": "takeover",
                                                                    "expectedControlEpoch": first[2]["controlEpoch"]})
            assert taken.status_code == 202, taken.text
            steered = await client.post(f"{listing}/{sid}/commands", json={"commandId": str(uuid4()), "action": "steer",
                                                                      "expectedControlEpoch": first[2]["controlEpoch"] + 1,
                                                                      "expectedTurnId": first[2]["turnId"],
                                                                      "input": [{"type": "text", "text": "合成私人插话"}]})
            assert steered.status_code == 202, steered.text
            _message(observer, channel, "@alex-review 直接改接口", threadId=source["messageId"])
            still = (await client.get(f"{listing}/{sibling}/runtime")).json()
            assert still["turnId"] == independent[2]["turnId"] and still["controller"] == "agent"
            assert set(pool.jobs) == {first[0], independent[0]}
            await finish(sid, first, "baseline\nfirst\n")
            await finish(sibling, independent, "baseline\nseparate\n")

            a = await preview(path)
            assert a["canSubmit"] and a["current"] is None and a["delivery"]["files"] == ["refund.txt"]
            assert observer.get(path).status_code in {403, 404}
            assert outsider.get(issue_detail).status_code == 404
            branch = a["delivery"]["branch"]
            head = a["delivery"]["head"]
            ref = f"refs/heads/{branch}"
            personal_git(repo, "update-ref", ref, "HEAD", head)
            rejected = await confirm(path, a, expected=409)
            assert rejected["error"]["code"] == "delivery_changed"
            personal_git(repo, "update-ref", ref, head, "HEAD")
            command_id = str(uuid4())
            published = await confirm(path, a, command=command_id)
            assert await confirm(path, a, command=command_id) == published
            assert (await confirm(path, a, command=command_id, chosen_summary="不一致的重试", expected=409))["error"]["code"] == "submission_conflict"
            carrier = published["taskId"]
            assert published["state"] == "in_review" and published["revision"] == 1
            visible = observer.get(issue_detail)
            assert visible.status_code == 200, visible.text
            shared = visible.json()["channelDispatch"]
            assert shared["result"] == summary and shared["artifact"]["head"] == head
            for private in (private_text, "合成私人插话", sid, branch, first[0]):
                assert private not in visible.text
            acceptance = {"action": "accept", "taskId": carrier, "revision": 1}
            assert observer.post(f"{issue_api}/review", json=acceptance).status_code == 403
            assert owner.post(f"{issue_api}/review", json=acceptance).status_code == 400
            invited = owner.post(f"{issue_api}/review", json={**acceptance, "action": "peer", "agentId": reviewer})
            assert invited.status_code == 200, invited.text
            peer_task, = pool.jobs
            await _finish(pool, peer_task)
            del pool.jobs[peer_task]
            assert peer_inputs and peer_inputs[0]["submission"] == summary and sid not in str(peer_inputs)
            criterion = f"{issue_api}/criteria/{issue['criteria'][0]['id']}"
            assert owner.put(criterion, json={"done": True}).status_code == 200
            returned = owner.post(f"{issue_api}/review", json={**acceptance, "action": "rework", "note": "只补充退款回归测试"})
            assert returned.status_code == 200, returned.text
            assert not pool.jobs
            old_work = await preview(path)
            assert old_work["current"]["state"] == "rework_requested" and old_work["current"]["requestedChanges"] == "只补充退款回归测试"
            assert not old_work["canSubmit"] and old_work["delivery"]["id"] == a["delivery"]["id"]
            assert (await client.get(f"{listing}/{sid}/runtime")).json()["work"]["changed"] is False

            live = (await client.get(f"{listing}/{sid}/runtime")).json()
            release = await client.post(f"{listing}/{sid}/commands", json={"commandId": str(uuid4()), "action": "release",
                                                                        "expectedControlEpoch": live["controlEpoch"]})
            assert release.status_code == 202, release.text
            assert not pool.jobs
            revised = await start(sid, dm, "本人确认按退回意见补测试", next_turn=True)
            await finish(sid, revised, "baseline\nfirst\nsecond\n")
            b = await preview(path)
            assert b["canSubmit"] and b["delivery"]["id"] != a["delivery"]["id"]
            assert (await confirm(path, old_work, expected=409))["error"]["code"] == "delivery_changed"
            version_two = await confirm(path, b, chosen_summary="按退回意见补充了合成测试。")
            assert version_two["taskId"] == carrier and version_two["revision"] == 2
            assert owner.post(f"{issue_api}/review", json=acceptance).status_code == 409
            assert owner.put(criterion, json={"done": True}).status_code == 200
            final = owner.post(f"{issue_api}/review", json={**acceptance, "revision": 2})
            assert final.status_code == 200, final.text
            assert final.json()["status"] == "done" and final.json()["channelDispatch"]["revision"] == 2
            assert final.json()["channelDispatch"]["history"][0]["result"] == summary
            assert not pool.jobs and (repo / "refund.txt").read_text() == "baseline\n"

            def writes(sid):
                return [json.loads(row)[2]["method"] for row in launched[sid][3].read_text().splitlines()]

            assert writes(sid).count("turn/start") == 2 and writes(sid).count("turn/steer") == 1
            assert writes(sibling).count("turn/start") == 1 and "turn/steer" not in writes(sibling)
        finally:
            await codex_session_control.shutdown()
            for _, read, send, *_ in launched.values():
                os.close(read)
                os.close(send)
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
