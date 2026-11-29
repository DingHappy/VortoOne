"""Owner-local multi-session Codex through the Desktop routes and worker dispatch."""
from pathlib import Path

from src.agents import external_workers
from src.agents.staff import execute_staff
from tests.unit.test_app_personal_codex import local_client  # noqa: F401
from tests.unit.test_app_staff import _finish, home  # noqa: F401


LEGACY_THREAD = "01914290-2069-7800-a000-7a997b48d17b"
SECOND_THREAD = "01914290-2069-7800-a000-7a997b48d17c"


async def test_personal_codex_manager_keeps_original_thread_and_scopes_new_ones(home, local_client, monkeypatch):
    base, pool, service = (home[key] for key in ("base", "pool", "service"))
    remote = home["client"]
    calls = []

    async def codex(prompt, cwd, *, write, **kwargs):
        assert not write and not list(Path(cwd).iterdir())
        calls.append((prompt, Path(cwd), kwargs["resume_session_id"]))
        thread = kwargs["resume_session_id"] or (LEGACY_THREAD if len(calls) == 1 else SECOND_THREAD)
        return external_workers.WorkerRun("codex", final_text="验收答复", session_id=thread, exit_code=0)

    monkeypatch.setattr(external_workers, "personal_codex_status", lambda: "ready")
    monkeypatch.setattr(external_workers, "run_personal_codex", codex)
    service.execute = lambda task, work, role, member, check: execute_staff(
        service.root, task, work, role, member, check)

    response = local_client.post(f"{base}/personal-codex-agent", json={"name": "本机 Codex", "handle": "codex-sessions"})
    assert response.status_code == 200, response.text
    agent = response.json()["id"]
    endpoints = f"{base}/personal-codex-agent/{agent}"
    listing = f"{endpoints}/sessions"

    def open_dm(session=None):
        body = {"agentId": agent, **({"sessionId": session} if session is not None else {})}
        response = local_client.post(f"{base}/dms", json=body)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        return response.json()

    def artifact(marker, session=None):
        params = {"sessionId": session} if session else {}
        upload = local_client.post(f"{endpoints}/attachments", params=params,
                                   files={"file": ("合成验收.txt", marker.encode(), "text/plain")})
        assert upload.status_code == 201, upload.text
        return upload.json()["id"]

    async def finish():
        task_id, = pool.jobs
        await _finish(pool, task_id)
        pool.jobs.pop(task_id)

    legacy = open_dm()
    legacy_channel = legacy["channelId"]
    assert legacy["codexSession"]["id"] == "default"
    legacy_messages = f"{base}/channels/{legacy_channel}/messages"
    old_file = artifact("DOCUMENT-ONLY-LEGACY")
    first = local_client.post(legacy_messages, json={"body": "PROMPT-ONLY-LEGACY", "attachments": [old_file]})
    assert first.status_code == 200, first.text
    await finish()
    assert open_dm("default")["channelId"] == legacy_channel
    assert local_client.get(f"{endpoints}/session").json() == {"threadId": LEGACY_THREAD, "running": False}
    assert remote.get(listing).status_code == 403

    created = local_client.post(listing, json={"title": "另一条会话"})
    assert created.status_code == 201, created.text
    second_id = created.json()["id"]
    assert second_id != "default" and created.json()["threadId"] is None
    assert remote.post(f"{base}/dms", json={"agentId": agent, "sessionId": second_id}).status_code == 403
    second = open_dm(second_id)
    second_channel = second["channelId"]
    assert second_channel == f"codexdm_{agent}_{second_id}"
    second_messages = f"{base}/channels/{second_channel}/messages"
    assert local_client.get(second_messages).json() == {"messages": []}
    assert remote.get(second_messages).status_code == 403
    new_file = artifact("DOCUMENT-ONLY-SECOND", second_id)
    assert local_client.post(second_messages, json={"attachments": [old_file]}).status_code == 409
    assert local_client.post(legacy_messages, json={"attachments": [new_file]}).status_code == 409
    assert not pool.jobs
    sent = local_client.post(second_messages, json={"body": "PROMPT-ONLY-SECOND", "attachments": [new_file],
                                                   "clientId": "scoped-retry"})
    assert sent.status_code == 200, sent.text
    assert sent.json()["channelId"] == second_channel
    runs = local_client.get(f"{base}/channels/{second_channel}/active-runs").json()["runs"]
    assert len(runs) == 1 and runs[0]["channelId"] == second_channel
    assert local_client.get(f"{base}/channels/{legacy_channel}/active-runs").json() == {"runs": []}
    assert local_client.patch(f"{listing}/{second_id}", json={"archived": True}).status_code == 422
    await finish()
    assert "DOCUMENT-ONLY-LEGACY" in calls[0][0]
    assert "DOCUMENT-ONLY-SECOND" in calls[1][0] and "ONLY-LEGACY" not in calls[1][0]
    assert calls[0][1] != calls[1][1] and calls[0][2] is calls[1][2] is None
    assert local_client.get(f"{endpoints}/session", params={"sessionId": second_id}).json()["threadId"] == SECOND_THREAD

    for path, scope in ((legacy_messages, "LEGACY"), (second_messages, "SECOND")):
        response = local_client.post(path, json={"body": f"FOLLOW-UP-{scope}"})
        assert response.status_code == 200, response.text
        await finish()
    assert calls[2][2] == LEGACY_THREAD and calls[3][2] == SECOND_THREAD
    assert [call[1] for call in calls[2:]] == [call[1] for call in calls[:2]]
    for path, scope, other in ((legacy_messages, "LEGACY", "SECOND"), (second_messages, "SECOND", "LEGACY")):
        rows = local_client.get(path).json()["messages"]
        assert sorted(row["body"] for row in rows if row["author"]["type"] == "person") == [
            f"FOLLOW-UP-{scope}", f"PROMPT-ONLY-{scope}"]
        assert f"ONLY-{other}" not in repr(rows)

    edited = local_client.patch(f"{listing}/{second_id}", json={"title": "改名后"})
    assert edited.status_code == 200 and edited.json()["title"] == "改名后"
    archive = local_client.patch(f"{listing}/{second_id}", json={"archived": True})
    assert archive.status_code == 200 and archive.json()["archived"] is True
    assert open_dm(second_id)["codexSession"]["threadId"] == SECOND_THREAD
    assert local_client.get(second_messages).status_code == 200
    assert local_client.post(second_messages, json={"body": "已归档不能发送"}).status_code == 409
    assert local_client.patch(f"{listing}/{second_id}", json={"archived": False}).json()["archived"] is False

    org = base.rsplit("/", 1)[1]
    with local_client.websocket_connect(f"ws://127.0.0.1/api/ws?orgId={org}") as socket:
        assert socket.receive_json()["type"] == "ready"
        socket.send_json({"type": "subscribe", "channelId": second_channel})
        assert socket.receive_json() == {"type": "subscribed", "channelId": second_channel}
        messages = [socket.receive_json()["event"]["message"] for _ in range(4)]
        assert all(row["channelId"] == second_channel for row in messages)
        assert any(row["body"] == "PROMPT-ONLY-SECOND" for row in messages)
    with remote.websocket_connect(f"ws://127.0.0.1/api/ws?orgId={org}") as socket:
        assert socket.receive_json()["type"] == "ready"
        socket.send_json({"type": "subscribe", "channelId": second_channel})
        assert socket.receive_json() == {"type": "error", "code": "owner_proof_required", "channelId": second_channel}
