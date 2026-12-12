"""Native catalog pagination and account isolation with synthetic local history."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import socket
import sys
from uuid import uuid4

import httpx
import pytest
import uvicorn

from src.utils.async_ops import timeout_scope
from src.gateway.main_conversation import claim_main_chat
from src.workflow.staff import codex_external_catalog as catalog
from src.workflow.staff.codex_session_control import shutdown
from tests.integration.test_codex_external_handoff import hold_native_model, native_fixture, open_native_fixture  # noqa: F401

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or os.getenv("VORTOONE_TEST_NATIVE_CODEX") != "1",
    reason="Set VORTOONE_TEST_NATIVE_CODEX=1 on a Mac with Codex CLI 0.172.0",
)


async def test_native_catalog_reads_same_thread_and_revokes_switched_account(native_fixture, tmp_path, monkeypatch):
    source_home, _, process_home, settings, requests = native_fixture
    monkeypatch.setenv("HOME", str(process_home))
    monkeypatch.setenv("VORTOONE_CODEX_EXTERNAL_READ", "1")
    monkeypatch.setattr(catalog, "_source_home", lambda: source_home)
    monkeypatch.setattr(catalog, "_app_settings", settings)
    owner = catalog.ExternalCodexCatalog(str(tmp_path), "synthetic-owner", "fixture-local-proof")
    assert not (await owner.status())["connected"]
    assert not requests

    async with catalog._open_query_server(source_home) as original:
        events: asyncio.Queue = asyncio.Queue()
        original._on_message = events.put_nowait
        thread_id = await original.start_thread(model="gpt-5.4")
        for index in range(1, 3):
            turn_id = await original.start_turn(
                thread_id, [{"type": "text", "text": f"C6_CATALOG_FIXTURE_{index}"}],
            )
            async with timeout_scope(35):
                while True:
                    event = await events.get()
                    if event.get("method") == "turn/completed" and event["params"]["turn"]["id"] == turn_id:
                        assert event["params"]["turn"]["status"] == "completed"
                        break
        assert len(requests) == 2
        assert (await owner.connect())["connected"]
        listing = await owner.list_sessions()
        assert len(listing["items"]) == 1 and listing["nextCursor"] is None
        row = listing["items"][0]
        assert thread_id not in json.dumps(row) and str(source_home) not in json.dumps(row)
        ref = row["ref"]
        page, record = await owner.history_with_record(ref)
        assert record.native_id == thread_id and original.alive
        assert not page["incomplete"] and page["nextCursor"]
        assert [item["text"] for item in page["items"]] == ["C6_CATALOG_FIXTURE_2", "C6_SYNTHETIC_REPLY_2"]
        older = await owner.history(ref, cursor=page["nextCursor"])
        assert not older["incomplete"] and older["nextCursor"] is None
        assert [item["text"] for item in older["items"]] == ["C6_CATALOG_FIXTURE_1", "C6_SYNTHETIC_REPLY_1"]
        assert len(requests) == 2

    auth_file = source_home / "auth.json"
    auth = json.loads(auth_file.read_text())
    head, payload, signature = auth["tokens"]["id_token"].split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims["email"] = "second-native-catalog-fixture@example.invalid"
    claims["https://api.openai.com/auth"]["chatgpt_user_id"] = "second-native-catalog-fixture"
    encoded = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    auth["tokens"]["id_token"] = ".".join((head, encoded, signature))
    replacement = source_home / "fixture-auth.json"
    replacement.write_text(json.dumps(auth))
    replacement.chmod(0o600)
    replacement.replace(auth_file)

    assert not (await owner.status())["connected"]
    assert (await owner.connect())["connected"]
    assert (await owner.list_sessions())["items"] == []
    with pytest.raises(catalog.ExternalCodexError) as stale:
        await owner.history(ref)
    assert stale.value.status == 404
    assert len(requests) == 2


async def test_native_owner_http_browses_continues_and_returns_without_agent(native_fixture, tmp_path, monkeypatch):
    from src.web.server import app

    source_home, _, process_home, settings, requests = native_fixture
    workspace = tmp_path / "vorto-workspace"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "fixture-c6-local-owner")
    monkeypatch.setenv("VORTOONE_CODEX_EXTERNAL_READ", "1")
    monkeypatch.setattr(catalog, "_source_home", lambda: source_home)
    monkeypatch.setattr(catalog, "_app_settings", settings)
    native_env = catalog._personal_codex_env
    monkeypatch.setattr(catalog, "_personal_codex_env", lambda home: {**native_env(home), "HOME": str(process_home)})
    claim_main_chat(str(workspace), "sid-c6-local-owner")

    with socket.create_server(("127.0.0.1", 0)) as listener:
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", access_log=False, log_level="critical"))
        service = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with timeout_scope(5):
                while not server.started:
                    await asyncio.sleep(0.02)
            origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
            authorization = {"Authorization": "Bearer fixture-c6-local-owner"}
            async with httpx.AsyncClient(base_url=origin, headers=authorization, timeout=20, trust_env=False) as owner:
                org = (await owner.get("/api/app/me")).json()["organizations"][0]["id"]
                base = f"/api/app/organizations/{org}"
                directory = f"{base}/personal-codex/external"
                before_agents = (await owner.get(f"{base}/agents")).json()
                assert not (await owner.get(directory)).json()["connected"]
                assert not requests
                original, events = await open_native_fixture(native_fixture)
                try:
                    thread = await original.start_thread(model="gpt-5.4")
                    turn = await original.start_turn(thread, [{"type": "text", "text": "C6_HTTP_BEFORE"}])
                    async with timeout_scope(30):
                        while True:
                            item = await events.get()
                            if item.get("method") == "turn/completed" and item["params"]["turn"]["id"] == turn:
                                assert item["params"]["turn"]["status"] == "completed"
                                break
                    assert (await owner.post(f"{directory}/connect")).json()["connected"]
                    listing = (await owner.get(f"{directory}/sessions")).json()["items"]
                    assert len(listing) == 1 and thread not in json.dumps(listing)
                    resource = f"{directory}/sessions/{listing[0]['ref']}"
                    history = await owner.get(f"{resource}/history")
                    assert history.headers["cache-control"] == "no-store" and "C6_HTTP_BEFORE" in history.text
                    assert len(requests) == 1
                    denied = await owner.get(f"{resource}/history", headers={"X-Forwarded-For": "127.0.0.1"})
                    assert denied.status_code == 403 and "C6_HTTP_BEFORE" not in denied.text
                    version = history.json()["session"]["sourceVersion"]
                    busy = await owner.post(f"{resource}/continue", json={"commandId": str(uuid4()), "sourceVersion": version})
                    assert busy.json()["code"] == "session_busy" and len(requests) == 1, busy.text
                finally:
                    await original.close()
                attached = await owner.post(f"{resource}/continue", json={"commandId": str(uuid4()), "sourceVersion": version})
                assert attached.json()["state"] == "attached" and len(requests) == 1
                runtime = (await owner.get(f"{resource}/runtime")).json()
                command = {"commandId": str(uuid4()), "expectedControlEpoch": runtime["controlEpoch"], "action": "send",
                           "model": "gpt-5.4", "input": [{"type": "text", "text": "C6_HTTP_AFTER"}]}
                assert (await owner.post(f"{resource}/commands", json=command)).status_code == 202
                async with timeout_scope(35):
                    while (await owner.get(f"{resource}/runtime")).json()["status"] != "idle":
                        await asyncio.sleep(0.08)
                returned = await owner.post(f"{resource}/return-to-codex", json={"commandId": str(uuid4())})
                assert returned.json()["state"] == "released"
                original, _ = await open_native_fixture(native_fixture)
                try:
                    assert await original.start_thread(resume_id=thread, model="gpt-5.4") == thread
                    thread_data = (await original._call("thread/read", {"threadId": thread, "includeTurns": True}))["thread"]
                    assert "C6_HTTP_AFTER" in json.dumps(thread_data["turns"])
                finally:
                    await original.close()
                assert (await owner.get(f"{base}/agents")).json() == before_agents
                assert len(requests) == 2 and "C6_HTTP_BEFORE" in json.dumps(requests[1]["input"])
        finally:
            await shutdown()
            server.should_exit = True
            await asyncio.wait_for(service, 10)
