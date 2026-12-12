"""Opt-in macOS check against the pinned native Codex CLI with a loopback model."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import pytest

from src.utils.async_ops import timeout_scope
from src.agents import codex_app_server as app
from src.agents.external_workers import _env_for, _personal_codex_env
from src.workflow.staff import codex_external_control as external
from src.workflow.staff.codex_external_catalog import ExternalCodexRecord, _source_stamp, native_account_scope

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or os.getenv("VORTOONE_TEST_NATIVE_CODEX") != "1",
    reason="Set VORTOONE_TEST_NATIVE_CODEX=1 on a Mac with Codex CLI 0.172.0",
)


def write_login(path: Path) -> None:
    def segment(value: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    auth = {"chatgpt_user_id": "native-handoff-fixture", "chatgpt_plan_type": "plus"}
    claims = {"email": "native-handoff-fixture@example.invalid", "https://api.openai.com/auth": auth,
              "exp": int(time.time()) + 86400}
    fake_id = f"{segment({'alg': 'RS256'})}.{segment(claims)}.c3ludGhldGlj"
    path.write_text(json.dumps({
        "auth_mode": "chatgpt", "OPENAI_API_KEY": None, "last_refresh": datetime.now(timezone.utc).isoformat(),
        "tokens": {"id_token": fake_id, "access_token": "synthetic-access", "refresh_token": "synthetic-refresh",
                   "account_id": None},
    }))
    path.chmod(0o600)


@pytest.fixture
def hold_native_model():
    pending, respond = threading.Event(), threading.Event()
    respond.set()
    return pending, respond


@pytest.fixture
def native_fixture(tmp_path, monkeypatch, hold_native_model):
    zstd = pytest.importorskip("zstandard")
    pending, respond = hold_native_model
    monkeypatch.setenv("VORTOONE_CODEX_SESSION_CONTROL", "1")
    source_home = tmp_path / "codex"
    cwd = tmp_path / "project"
    process_home = tmp_path / "process-home"
    for directory in (source_home, cwd, process_home):
        directory.mkdir(mode=0o700)
    write_login(source_home / "auth.json")
    requests: list[dict] = []

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.headers.get("Upgrade", "").lower() == "websocket":
                self.send_response(426)
                self.end_headers()
                return
            payload = {"models": []} if self.path.startswith("/backend-api/codex/models") else {}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def do_POST(self):
            if self.path != "/backend-api/codex/responses":
                self.send_error(404)
                return
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if self.headers.get("Content-Encoding") == "zstd":
                raw = zstd.ZstdDecompressor().decompress(raw, max_output_size=4 * 1024 * 1024)
            requests.append(json.loads(raw))
            pending.set()
            if not respond.wait(30):
                self.send_error(504)
                return
            seq = len(requests)
            response = {"id": f"resp_{seq}", "object": "response", "created_at": int(time.time()),
                        "status": "in_progress", "error": None, "model": "gpt-5.4", "output": []}
            item = {"id": f"msg_{seq}", "role": "assistant", "type": "message", "status": "completed",
                    "content": [{"type": "output_text", "text": f"C6_SYNTHETIC_REPLY_{seq}", "annotations": []}]}
            usage = {"input_tokens": 10, "output_tokens": 6, "total_tokens": 16,
                     "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}
            frames = (
                {"type": "response.created", "response": response},
                {"type": "response.output_item.added", "output_index": 0,
                 "item": {**item, "status": "in_progress", "content": []}},
                {"type": "response.output_item.done", "output_index": 0, "item": item},
                {"type": "response.completed",
                 "response": {**response, "status": "completed", "output": [item], "usage": usage}},
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for frame in frames:
                self.wfile.write(f"data: {json.dumps(frame)}\n\n".encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    base_url = f"http://127.0.0.1:{server.server_port}/backend-api/"

    def settings(*args, **kwargs):
        return [*app._app_settings(*args, **kwargs), "-c", f"chatgpt_base_url={json.dumps(base_url)}",
                "-c", f"openai_base_url={json.dumps(base_url + 'codex')}"]

    monkeypatch.setattr(external, "_app_settings", settings)
    try:
        yield source_home, cwd, process_home, settings, requests
    finally:
        respond.set()
        server.shutdown()
        worker.join()
        server.server_close()


async def open_native_fixture(native_fixture):
    source_home, cwd, process_home, settings, requests = native_fixture
    binary = await asyncio.to_thread(app._select_binary, source_home)
    env = _personal_codex_env(source_home)
    env.update(HOME=str(process_home), CODEX_DISABLE_REMOTE_CONTROL="1")
    argv = [binary, "app-server", "--stdio", "--strict-config", *settings(cwd, process_home, source_home, False)]
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=cwd, env=_env_for(binary, env), stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True, limit=app._LINE_LIMIT,
    )
    events: asyncio.Queue = asyncio.Queue()
    peer = app.CodexAppServer(proc, cwd, events.put_nowait, lambda: None)
    peer._verified_runtime = source_home
    try:
        await peer._initialize()
    except BaseException:
        await peer.close()
        raise
    return peer, events


async def test_codex_cli_releases_and_resumes_exact_original_thread(native_fixture, tmp_path):
    source_home, cwd, _, _, requests = native_fixture
    root = str(tmp_path / "vorto-workspace")

    def authorize():
        pass

    original, events = await open_native_fixture(native_fixture)
    try:
        thread_id = await original.start_thread(model="gpt-5.4")
        first_turn = await original.start_turn(thread_id, [{"type": "text", "text": "C6_SYNTHETIC_BEFORE"}])
        async with timeout_scope(35):
            while True:
                event = await events.get()
                if event.get("method") == "turn/completed" and event["params"]["turn"]["id"] == first_turn:
                    assert event["params"]["turn"]["status"] == "completed"
                    break
        metadata = await original._call("thread/read", {"threadId": thread_id, "includeTurns": False})
        path = Path(metadata["thread"]["path"])
        source = ExternalCodexRecord(
            ref="opaque-fixture", native_id=thread_id, source_home=source_home, cwd=cwd, rollout_path=path,
            source_version="source-v1", account_scope=await native_account_scope(original._call, source_home),
            source_stamp=_source_stamp(source_home), title="Synthetic", project_label="project", updated_at=None,
            source="appServer",
        )
        busy = await external.continue_session(root, source, command_id=uuid4().hex, authorize=authorize)
        assert (busy["state"], busy["code"]) == ("failed", "session_busy")
        assert len(requests) == 1
    finally:
        await original.close()

    attached = await external.continue_session(root, source, command_id=uuid4().hex, authorize=authorize)
    assert attached["state"] == "attached" and len(requests) == 1
    controller, config = external.session_control(root, source)
    try:
        current = await controller.runtime()
        assert current["externalAttached"] and current["controller"] == "human"
        command = {"commandId": uuid4().hex, "action": "send", "expectedControlEpoch": current["controlEpoch"],
                   "model": "gpt-5.4", "input": [{"type": "text", "text": "C6_SYNTHETIC_AFTER"}]}
        accepted = await controller.command(command, authorize=authorize, config=config)
        assert accepted["status"] == "accepted"
        assert await controller.command(command, authorize=authorize, config=config) == accepted
        async with timeout_scope(35):
            while (await controller.runtime())["status"] != "idle":
                await asyncio.sleep(0.1)
        assert (await controller.receipt(command["commandId"]))["status"] == "completed"
        returned = await external.return_session(root, source, command_id=uuid4().hex, authorize=authorize)
        assert returned["state"] == "released"
    finally:
        await controller.shutdown()

    reopened, _ = await open_native_fixture(native_fixture)
    try:
        assert await reopened.start_thread(resume_id=thread_id, model="gpt-5.4") == thread_id
        assert len(requests) == 2 and "C6_SYNTHETIC_BEFORE" in json.dumps(requests[1]["input"])
        original_history = path.read_text()
        assert "C6_SYNTHETIC_BEFORE" in original_history and "C6_SYNTHETIC_AFTER" in original_history
    finally:
        await reopened.close()
