"""Round-trip an @mention through the real model transport, using only an ephemeral loopback server."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from src.llm import desktop_models
from tests.unit.test_channel_agents_answer import _agent_replies, _client, _say, _tasks, team  # noqa: F401
from tests.unit.test_local_model_channels import home, private_channel  # noqa: F401


@pytest.mark.parametrize("redirect", [False, True])
async def test_local_channel_wire_boundary(team, monkeypatch, redirect):
    private_channel(team, agents=[team.agent])
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            if redirect and len(seen) == 1:
                self.send_response(307)
                self.send_header("Location", "/unexpected")
                self.end_headers()
                return
            data = json.dumps({"id": "answer", "model": "fixture", "object": "chat.completion", "created": 1,
                               "choices": [{"index": 0, "finish_reason": "stop",
                                            "message": {"role": "assistant", "content": "2 人"}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        try:
            monkeypatch.setenv("OPENAI_API_BASE", f"http://localhost:{server.server_port}/v1")
            monkeypatch.setenv("DEFAULT_MODEL", "fixture")
            monkeypatch.delenv("OPENAI_API_KEY", raising=False)
            monkeypatch.delenv("OPENAI_CUSTOM_HEADERS", raising=False)
            monkeypatch.setattr(desktop_models, "saved", lambda: (None, []))
            async with _client(team) as owner:
                previous = await _say(owner, team, "不得发送上一条消息")
                body = "@helper 统计人数，名单为甲、乙。"
                sent = await _say(owner, team, body, replyTo=previous["id"])
        finally:
            server.shutdown()
            worker.join(2)
    [(path, payload)] = seen
    assert path == "/v1/chat/completions"
    assert "tools" not in payload and previous["body"] not in str(payload)
    assert payload["messages"][-1] == {"role": "user", "content": body}
    [reply] = _agent_replies(team, team.owner, sent["id"])
    assert ("未切换到外部模型" if redirect else "2 人") in reply["body"]
    assert not _tasks(team)
