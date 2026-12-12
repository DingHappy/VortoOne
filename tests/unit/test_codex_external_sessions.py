"""No-Agent native session access and authorization through VortoOne routes."""
import asyncio
from types import SimpleNamespace
from uuid import uuid4

import httpx

from src.utils.async_ops import timeout_scope
from src.gateway.main_conversation import claim_main_chat
from src.web.server import app
from src.workflow.staff import codex_external_control as external
from src.workflow.staff import codex_external_shared as shared
from tests.unit.test_channel_message_tasks import _message, _submission
from tests.unit.test_codex_external_catalog import external_catalog  # noqa: F401
from tests.unit.test_codex_session_controller import THREAD, Peer
from tests.unit.test_member_agents import _join, home  # noqa: F401
from tests.unit.test_personal_codex_privacy import codex_home  # noqa: F401
from tests.unit.test_team_channels import _create


async def test_local_owner_can_browse_and_resume_without_agent(tmp_path, monkeypatch, external_catalog):
    _, native_history = external_catalog
    row = native_history.threads["private-thread-a"]
    row["id"] = THREAD
    native_history.threads[THREAD] = row
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "synthetic-local-owner")
    monkeypatch.setenv("VORTOONE_CODEX_SESSION_CONTROL", "1")
    monkeypatch.delenv("VORTOONE_CODEX_EXTERNAL_SOCKET", raising=False)
    claim_main_chat(str(tmp_path), "sid-c6-owner")
    peers = []

    async def launch(root, source, private_home, cwd, emit, disconnected):
        assert source.native_id == THREAD and cwd == native_history.project
        peer = Peer(emit, disconnected)
        peers.append(peer)
        return peer

    monkeypatch.setattr(external, "_verify_source", lambda *_: None)
    monkeypatch.setattr(external, "_launch_original", launch)
    headers = {"Authorization": "Bearer synthetic-local-owner"}
    local = httpx.ASGITransport(app=app, client=("127.0.0.1", 49001))
    remote = httpx.ASGITransport(app=app, client=("192.0.2.1", 49002))
    async with (httpx.AsyncClient(transport=local, base_url="http://127.0.0.1", headers=headers) as owner,
                httpx.AsyncClient(transport=remote, base_url="http://127.0.0.1", headers=headers) as other):
        org = (await owner.get("/api/app/me")).json()["organizations"][0]["id"]
        base = f"/api/app/organizations/{org}"
        external_url = f"{base}/personal-codex/external"
        before = (await owner.get(f"{base}/agents")).json()
        assert not (await owner.get(external_url)).json()["connected"]
        assert (await other.post(f"{external_url}/connect")).status_code == 403
        assert (await owner.get(f"{external_url}/sessions")).status_code == 404
        assert not native_history.calls and not peers
        assert (await owner.post(f"{external_url}/connect")).json()["connected"]
        listed = (await owner.get(f"{external_url}/sessions")).json()["items"][0]
        path = f"{external_url}/sessions/{listed['ref']}"
        history = await owner.get(f"{path}/history")
        assert history.headers["cache-control"] == "no-store"
        assert history.json()["control"] == "available"
        assert THREAD not in history.text and "My private message" in history.text
        page = await owner.get(f"{path}/history", params={"cursor": history.json()["nextCursor"]})
        assert page.status_code == 200 and "recorded history only" in page.text
        assert (await other.get(f"{path}/history")).status_code == 403
        assert (await owner.get(f"{path}/history", headers={"X-Forwarded-For": "127.0.0.1"})).status_code == 403
        validation = await owner.post(f"{path}/continue", json={"commandId": "PRIVATE_INVALID_INPUT"})
        assert validation.status_code == 422 and validation.headers["cache-control"] == "no-store"
        assert "PRIVATE_INVALID_INPUT" not in validation.text
        assert not peers

        attach = {"commandId": str(uuid4()), "sourceVersion": listed["sourceVersion"]}
        connected = await owner.post(f"{path}/continue", json=attach)
        assert connected.json()["state"] == "attached", connected.text
        assert (await owner.post(f"{path}/continue", json=attach)).json() == connected.json()
        assert len(peers) == 1 and peers[0].writes == [("bind", THREAD)]
        state = (await owner.get(f"{path}/runtime")).json()
        assert state["controller"] == "human" and not state["capabilities"]["release"]
        assert (await owner.post(f"{external_url}/disconnect")).status_code == 409
        command = {"commandId": str(uuid4()), "expectedControlEpoch": state["controlEpoch"], "action": "send",
                   "input": [{"type": "text", "text": "续写现有线程"}]}
        assert (await other.post(f"{path}/commands", json=command)).status_code == 403
        turn = (await owner.post(f"{path}/commands", json=command)).json()["turnId"]
        assert len(peers[0].writes) == 2
        peers[0].terminal(turn)
        async with timeout_scope(3):
            while (await owner.get(f"{path}/runtime")).json()["status"] != "idle":
                await asyncio.sleep(0.01)
        returned = (await owner.post(f"{path}/return-to-codex", json={"commandId": str(uuid4())})).json()
        assert returned["state"] == "released" and not peers[0].alive
        assert not (await owner.post(f"{external_url}/disconnect")).json()["connected"]
        assert (await owner.get(f"{path}/history")).status_code == 404
        assert (await owner.get(f"{base}/agents")).json() == before


def test_explicit_summary_prepares_private_work_session_and_unlinks(codex_home, external_catalog, monkeypatch):
    _, native_history = external_catalog
    fixture = codex_home
    monkeypatch.setenv("VORTOONE_CODEX_SESSION_CONTROL", "1")
    owner, local, base, agent = (fixture[key] for key in ("owner", "local_owner", "base", "codex"))
    teammate = _join(fixture, "c6-work-viewer@example.test")
    channel = _create(fixture, "c6-handoff", visibility="private", people=[teammate.member_id])
    issue_msg = _message(owner, channel, "合成 Work 来源")
    issue = _submission(owner, f"{channel}/messages/{issue_msg}/task", title="C6 客户回复",
                        assignee={"type": "person", "id": teammate.member_id})["issue"]
    directory = f"{base}/personal-codex/external"
    assert local.post(f"{directory}/connect").json()["connected"]
    row = local.get(f"{directory}/sessions").json()["items"][0]
    url = f"{directory}/sessions/{row['ref']}/association"
    body = {"commandId": str(uuid4()), "sourceVersion": row["sourceVersion"], "agentId": agent,
            "summary": "本人批准的短摘要", "work": {"channelId": issue["channelId"], "issueId": issue["id"]}}
    for response in (teammate.get(url), teammate.post(url, json=body)):
        assert response.status_code in {403, 404}
    linked = local.post(url, json=body)
    assert linked.status_code == 200, linked.text
    association = linked.json()["association"]
    assert association["summary"] == body["summary"] and association["work"]["issueId"] == issue["id"]
    assert local.post(url, json=body).json() == linked.json()
    new_session = f"{base}/personal-codex-agent/{agent}/sessions/{association['sessionId']}"
    runtime = local.get(f"{new_session}/runtime").json()
    assert runtime["controller"] == "human" and not runtime["capabilities"]["release"]
    assert runtime["work"]["id"] == issue["id"] and not runtime["queue"] and not fixture["pool"].jobs
    shared = teammate.get(f"{base}/issues/by-number/{issue['number']}")
    assert shared.status_code == 200 and body["summary"] not in shared.text and row["ref"] not in shared.text
    assert native_history.calls and all(not name.startswith("turn/") for name, _ in native_history.calls)
    command = {"commandId": str(uuid4())}
    assert local.delete(url, params=command).json() == {"association": None}
    assert local.delete(url, params=command).json() == {"association": None}
    assert local.post(url, json=body).json() == {"association": None}


def test_unknown_shared_write_fences_same_native_turn_after_reconnect(tmp_path):
    root, turn = str(tmp_path), "original-turn"
    first = SimpleNamespace(account_scope="original-local-account", native_id=THREAD, ref="first-connection")
    reconnect = SimpleNamespace(account_scope=first.account_scope, native_id=THREAD, ref="new-connection")
    other = SimpleNamespace(account_scope="different-local-account", native_id=THREAD, ref=first.ref)
    command = str(uuid4())
    assert shared._reserve(root, shared._journal_scope(first), command, "request-hash", "steer", turn=turn) is None
    assert shared._may_have_written(root, shared._journal_scope(reconnect), turn)
    assert not shared._may_have_written(root, shared._journal_scope(reconnect), "next-turn")
    assert not shared._may_have_written(root, shared._journal_scope(other), turn)
