"""An external Muse can deliver to exactly one channel without owner access."""
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from tests.unit.test_member_agents import _join, home  # noqa: F401
from tests.unit.test_team_channels import _create


def _client(app, origin="http://127.0.0.1"):
    return TestClient(app, base_url=origin, client=("127.0.0.1", 49000))


def _owner(home):
    local = _client(home["app"])
    local.headers["Authorization"] = home["owner"].headers["Authorization"]
    return local


def _source_task(home, room, reviewer, suffix):
    owner = home["owner"]
    post = owner.post(f"{room}/messages", json={"body": f"频道里的私有资料 {suffix}"})
    assert post.status_code == 200, post.text
    message_id = post.json()["id"]
    result = owner.post(f"{room}/messages/{message_id}/task", json={
        "clientId": f"muse-source-{suffix}", "title": f"私有任务 {suffix}",
        "assignee": {"type": "person", "id": reviewer.member_id},
    })
    assert result.status_code == 201, result.text
    return result.json()["issue"], message_id


def test_personal_muse_private_channel_round_trip(home, monkeypatch):
    from src.web.muse_channel_bridge import app

    monkeypatch.setenv("VORTOONE_MUSE_CHANNEL_TRIAL", "1")
    monkeypatch.setenv("VORTOONE_MUSE_CHANNEL_PUBLIC_URL", "http://127.0.0.1:50882")
    human = _join(home)
    owner = _owner(home)
    room = _create(home, "muse-trial", visibility="private", people=[human.member_id])
    neighbor = _create(home, "other", visibility="private", people=[human.member_id])
    issue, message_id = _source_task(home, room, human, "first")
    other_issue, _ = _source_task(home, neighbor, human, "other")
    base = f"{room}/personal-muse"
    action = f"{base}/tasks/{issue['id']}"
    assert owner.get(base).json()["enabled"] is True
    assert human.post(base, json={}).status_code in (403, 404)
    assert home["owner"].post(base, json={}).status_code == 403  # not the local owner path
    connection = owner.post(base, json={})
    assert connection.status_code == 200, connection.text
    assert connection.headers["Cache-Control"] == "no-store"
    token = connection.json()["token"]
    auth = {"Authorization": f"Bearer {token}"}
    status = owner.get(base)
    assert status.json()["grantId"] == connection.json()["grantId"]
    assert token not in status.text
    assert owner.post(f"{base}/tasks/{other_issue['id']}", json={"prompt": "other room"}).status_code in (403, 404)
    dispatch = owner.post(action, json={"prompt": "只复述这个测试代号 BLUE"})
    assert dispatch.status_code == 200, dispatch.text
    task = dispatch.json()
    assert task["issueId"] == issue["id"] and task["status"] == "waiting"
    assert owner.post(action, json={"prompt": "只复述这个测试代号 BLUE"}).json() == task
    assert owner.post(action, json={"prompt": "更换资料"}).status_code == 409

    bridge = _client(app)
    assert bridge.get("/api/app/me", headers=auth).status_code == 404
    assert bridge.get("/tasks").status_code == 401
    schema = bridge.get("/openapi.json").json()
    assert set(schema["paths"]) == {"/tasks", "/tasks/{task_id}/reply"}
    assert schema["servers"] == [{"url": "http://127.0.0.1:50882"}]
    assert bridge.get("/tasks", headers=auth).json()["tasks"][0]["prompt"] == "只复述这个测试代号 BLUE"
    assert "私有资料" not in bridge.get("/tasks", headers=auth).text
    assert "私有任务" not in bridge.get("/tasks", headers=auth).text
    assert owner.get(action).json()["delivery"]["status"] == "read"

    endpoint = f"/tasks/{task['taskId']}/reply"
    neighbor_token = owner.post(f"{neighbor}/personal-muse", json={}).json()["token"]
    assert bridge.post(endpoint, headers={"Authorization": f"Bearer {neighbor_token}"},
                       json={"text": "wrong room"}).status_code in (403, 404)
    result = {"text": "BLUE @helper"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _: bridge.post(endpoint, headers=auth, json=result), range(2)))
    assert [item.status_code for item in replies] == [200, 200], [item.text for item in replies]
    reply = replies[0].json()
    assert reply == replies[1].json() and reply["status"] == "replied" and reply["issueId"] == issue["id"]
    assert bridge.post(endpoint, headers=auth, json={"text": "different"}).status_code == 409
    assert bridge.get("/tasks", headers=auth).json() == {"tasks": []}
    assert not home["pool"].jobs  # external text does not wake local agents

    messages = owner.get(f"{room}/messages", params={"threadId": message_id}).json()["messages"]
    [posted] = [row for row in messages if row["author"]["id"] == "external:personal-muse"]
    assert (posted["id"], posted["body"], posted["threadId"]) == (reply["replyId"], result["text"], message_id)
    detail = f"{home['base']}/issues/by-number/{issue['number']}"
    review = human.get(detail).json()
    assert review["status"] == "in_review"
    assert review["personalMuseReply"] == {"replyId": reply["replyId"], "threadId": message_id, "result": result["text"]}
    accepted = human.patch(f"{home['base']}/issues/{issue['id']}", json={"status": "done"})
    assert accepted.status_code == 200 and accepted.json()["id"] == issue["id"], accepted.text
    assert bridge.post(endpoint, headers=auth, json=result).json() == reply
    assert human.get(detail).json()["status"] == "done"
    assert owner.delete(base).status_code == 200
    assert bridge.get("/tasks", headers=auth).status_code == 401
    assert bridge.post(endpoint, headers=auth, json=result).status_code == 401


def test_trial_requires_opt_in_and_private_channel(home, monkeypatch):
    from src.web.muse_channel_bridge import app

    monkeypatch.delenv("VORTOONE_MUSE_CHANNEL_TRIAL", raising=False)
    monkeypatch.setenv("VORTOONE_MUSE_CHANNEL_PUBLIC_URL", "https://muse-trial.example.test")
    owner = _owner(home)
    room = _create(home, "public-by-design")
    assert owner.get(f"{room}/personal-muse").json() == {"enabled": False, "connected": False}
    assert _client(app).get("/openapi.json").status_code == 404
    monkeypatch.setenv("VORTOONE_MUSE_CHANNEL_TRIAL", "1")
    assert owner.post(f"{room}/personal-muse", json={}).status_code in (403, 404, 409)
    plain = TestClient(app, base_url="http://muse-trial.example.test", client=("203.0.113.20", 49000))
    assert plain.get("/tasks", headers={"Authorization": "Bearer arbitrary"}).status_code == 404


def test_personal_muse_redelivers_same_card_to_a_confirmed_new_grant(home, monkeypatch):
    from src.web.muse_channel_bridge import app

    monkeypatch.setenv("VORTOONE_MUSE_CHANNEL_TRIAL", "1")
    monkeypatch.setenv("VORTOONE_MUSE_CHANNEL_PUBLIC_URL", "http://127.0.0.1:50882")
    human = _join(home)
    owner = _owner(home)
    room = _create(home, "muse-redelivery", visibility="private", people=[human.member_id])
    issue, message_id = _source_task(home, room, human, "redelivery")
    base = f"{room}/personal-muse"
    action = f"{base}/tasks/{issue['id']}"
    initial = owner.post(base, json={}).json()
    original = {"prompt": "请核对初次内容。"}
    old_task = owner.post(action, json=original).json()
    bridge = _client(app)
    old_auth = {"Authorization": f"Bearer {initial['token']}"}
    assert bridge.get("/tasks", headers=old_auth).json()["tasks"][0]["taskId"] == old_task["taskId"]

    assert owner.delete(base).status_code == 200
    current = owner.post(base, json={}).json()
    auth = {"Authorization": f"Bearer {current['token']}"}
    assert current["grantId"] != initial["grantId"]
    disconnected = {**old_task, "status": "disconnected", "wasRead": True}
    assert owner.get(action).json()["delivery"] == disconnected
    assert owner.post(action, json=original).json() == disconnected
    retry = {"prompt": "请核对新授权中的内容。", "retry": True, "grantId": current["grantId"]}
    rejected = owner.post(action, json={**retry, "grantId": initial["grantId"]})
    assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "connector_changed"
    assert bridge.get("/tasks", headers=auth).json() == {"tasks": []}

    handoff = owner.post(action, json=retry)
    assert handoff.status_code == 200, handoff.text
    new_task = handoff.json()
    assert new_task["issueId"] == issue["id"] and new_task["taskId"] != old_task["taskId"]
    assert owner.post(action, json=retry).json() == new_task
    assert owner.post(action, json={**retry, "prompt": "另一次交接"}).status_code == 409
    [entry] = bridge.get("/tasks", headers=auth).json()["tasks"]
    assert (entry["taskId"], entry["prompt"]) == (new_task["taskId"], retry["prompt"])
    assert bridge.post(f"/tasks/{old_task['taskId']}/reply", headers=auth, json={"text": "旧回复"}).status_code == 404
    endpoint = f"/tasks/{new_task['taskId']}/reply"
    assert bridge.post(endpoint, headers=old_auth, json={"text": "旧授权"}).status_code == 401
    delivered = bridge.post(endpoint, headers=auth, json={"text": "已核对。"})
    assert delivered.status_code == 200, delivered.text
    rejected = owner.post(action, json=retry)
    assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "already_replied"
    messages = owner.get(f"{room}/messages", params={"threadId": message_id}).json()["messages"]
    [posted] = [row for row in messages if row["author"]["id"] == "external:personal-muse"]
    assert posted["id"] == delivered.json()["replyId"]
    cards = owner.get(f"{home['base']}/issues").json()
    assert [row["id"] for row in cards["issues"]] == [issue["id"]]


def test_personal_muse_requires_reviewer_to_keep_board_edit_access(home, monkeypatch):
    from src.agents.principal import OWNER, Principal
    from src.web import app_channels
    from src.web.muse_channel_bridge import app

    monkeypatch.setenv("VORTOONE_MUSE_CHANNEL_TRIAL", "1")
    monkeypatch.setenv("VORTOONE_MUSE_CHANNEL_PUBLIC_URL", "http://127.0.0.1:50882")
    human = _join(home)
    owner = _owner(home)
    room = _create(home, "muse-review-permission", visibility="private", people=[human.member_id])
    issue, message_id = _source_task(home, room, human, "review-permission")
    base = f"{room}/personal-muse"
    action = f"{base}/tasks/{issue['id']}"
    issue_url = f"{home['base']}/issues/{issue['id']}"
    service = app_channels.channels(home["root"])
    actor = Principal(OWNER, service.owner_id, home["root"])
    link = owner.post(base, json={})
    assert link.status_code == 200, link.text
    bridge = _client(app)
    auth = {"Authorization": f"Bearer {link.json()['token']}"}
    prompt = {"prompt": "请核对这项任务。"}

    service.registry.set_permission_row(actor, "material.edit", 0, {})
    assert human.patch(issue_url, json={"status": "done"}).status_code == 403
    refused = owner.post(action, json=prompt)
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "reviewer_cannot_edit"
    assert owner.get(action).json()["delivery"] is None

    service.registry.set_permission_row(actor, "material.edit", 1, {})
    accepted = owner.post(action, json=prompt)
    assert accepted.status_code == 200, accepted.text
    task_id = accepted.json()["taskId"]
    assert bridge.get("/tasks", headers=auth).json()["tasks"][0]["taskId"] == task_id

    service.registry.set_permission_row(actor, "material.edit", 0, {})
    blocked = owner.get(action).json()["delivery"]
    assert (blocked["status"], blocked["reason"]) == ("blocked", "reviewer_cannot_edit")
    assert bridge.get("/tasks", headers=auth).json() == {"tasks": []}
    refused = bridge.post(f"/tasks/{task_id}/reply", headers=auth, json={"text": "已核对。"})
    assert refused.status_code == 409 and refused.json()["error"] == "reviewer_cannot_edit"
    messages = owner.get(f"{room}/messages", params={"threadId": message_id}).json()["messages"]
    assert not any(message["author"]["id"] == "external:personal-muse" for message in messages)
