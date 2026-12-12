"""Opt-in two-client macOS Codex App Server check using an owner-private socket."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from uuid import uuid4

import pytest
from websockets import unix_connect

from src.utils.async_ops import timeout_scope
from src.agents import codex_app_server
from src.agents.external_workers import _env_for, _personal_codex_env
from src.workflow.staff import codex_external_shared as shared
from src.workflow.staff.codex_external_catalog import ExternalCodexRecord, _source_stamp, native_account_scope
from src.workflow.staff.codex_session_state import ControlError
from tests.integration.test_codex_external_handoff import hold_native_model, native_fixture, pytestmark  # noqa: F401


async def test_native_shared_turn_keeps_original_writer_and_broadcasts_once(native_fixture, hold_native_model,
                                                                           tmp_path, monkeypatch):
    source_home, cwd, process_home, settings, requests = native_fixture
    pending, respond = hold_native_model
    endpoint = tmp_path / "shared.sock"
    tmp_path.chmod(0o700)
    monkeypatch.setenv("VORTOONE_CODEX_EXTERNAL_SOCKET", str(endpoint))
    binary = await asyncio.to_thread(codex_app_server._select_binary, source_home)
    env = _personal_codex_env(source_home)
    env.update(HOME=str(process_home), CODEX_DISABLE_REMOTE_CONTROL="1")
    argv = [binary, "app-server", "--listen", f"unix://{endpoint}", "--strict-config",
            *settings(cwd, process_home, source_home, False)]
    proc = await asyncio.create_subprocess_exec(*argv, cwd=cwd, env=_env_for(binary, env),
                                               stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    root = str(tmp_path / "workspace")

    def authorize():
        pass

    async def completed(connection, events, turn):
        def matching(event):
            return event.get("method") == "turn/completed" and event["params"]["turn"]["id"] == turn

        async with timeout_scope(20):
            while not any(map(matching, events)):
                events.append(json.loads(await connection.recv()))
        assert sum(map(matching, events)) == 1

    try:
        async with timeout_scope(5):
            while not endpoint.is_socket():
                await asyncio.sleep(0.02)
        async with unix_connect(endpoint.resolve(), open_timeout=5) as native:
            notifications = []
            sequence = 0

            async def rpc(method, params):
                nonlocal sequence
                sequence += 1
                await native.send(json.dumps({"id": sequence, "method": method, "params": params}))
                async with timeout_scope(15):
                    while True:
                        response = json.loads(await native.recv())
                        if response.get("id") == sequence and "method" not in response:
                            assert "result" in response, f"Native probe method failed: {method}"
                            return response["result"]
                        notifications.append(response)

            await rpc("initialize", {"clientInfo": {"name": "vortoone_fixture", "version": "1"},
                                     "capabilities": {"experimentalApi": True}})
            await native.send('{"method":"initialized"}')
            scope = await native_account_scope(rpc, source_home)
            thread = (await rpc("thread/start", {"cwd": str(cwd), "model": "gpt-5.4", "approvalPolicy": "never"}))["thread"]
            thread_id = thread["id"]

            async def start_turn(text):
                pending.clear()
                respond.clear()
                result = await rpc("turn/start", {"threadId": thread_id, "input": [
                    {"type": "text", "text": text, "text_elements": []},
                ]})
                assert await asyncio.to_thread(pending.wait, 15)
                return result["turn"]["id"]

            first_turn = await start_turn("C6_SYNTHETIC_SHARED_START")
            metadata = await rpc("thread/read", {"threadId": thread_id, "includeTurns": False})
            record = ExternalCodexRecord("opaque-shared-fixture", thread_id, source_home, cwd,
                                         Path(metadata["thread"]["path"]), "source-v1", scope, _source_stamp(source_home),
                                         "Synthetic", "project", None, "appServer")
            accepted = await shared.attach(root, record, command_id=str(uuid4()), expected_version="source-v1",
                                           authorize=authorize)
            control = shared.attached(root, record)
            current = await control.runtime()
            assert accepted["state"] == "shared" and current["shared"] and current["turnId"] == first_turn
            assert current["capabilities"] == {"steer": True, "interrupt": True} and len(requests) == 1
            steer = {"action": "steer", "commandId": str(uuid4()), "expectedControlEpoch": current["controlEpoch"],
                     "expectedTurnId": first_turn, "input": [{"type": "text", "text": "C6_SYNTHETIC_SHARED_STEER"}]}
            receipt = await control.command(steer, authorize=authorize)
            assert receipt["status"] == "accepted" and receipt["turnId"] == first_turn
            assert await control.command(steer, authorize=authorize) == receipt
            respond.set()
            await completed(native, notifications, first_turn)
            async with timeout_scope(10):
                while control.turn is not None:
                    await asyncio.sleep(0.02)
            assert [event["turnId"] for event in (await control.events())["events"]
                    if event["type"] == "turn/completed"] == [first_turn]
            with pytest.raises(ControlError, match="原端轮次已变化"):
                await control.command({**steer, "commandId": str(uuid4())}, authorize=authorize)

            second_turn = await start_turn("C6_SYNTHETIC_SHARED_INTERRUPT")
            async with timeout_scope(5):
                while (await control.runtime())["turnId"] != second_turn:
                    await asyncio.sleep(0.02)
            ended = await control.command({"action": "interrupt", "expectedTurnId": second_turn,
                                           "expectedControlEpoch": current["controlEpoch"],
                                           "commandId": str(uuid4())}, authorize=authorize)
            assert ended["status"] == "accepted"
            respond.set()
            await completed(native, notifications, second_turn)
            detached = await shared.detach(root, record, command_id=str(uuid4()), authorize=authorize)
            assert detached["state"] == "detached" and shared.attached(root, record) is None
            assert (await rpc("thread/read", {"threadId": thread_id}))["thread"]["id"] == thread_id
    finally:
        respond.set()
        await shared.disconnect(root)
        if proc.returncode is None:
            proc.terminate()
            await proc.wait()
