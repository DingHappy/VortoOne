"""小智语音端点：专用令牌、只在常驻助理开放、只有一个只读工具（任务单两个工具随派活台账按 ADR-034 删除）。"""
from __future__ import annotations

import pytest

VOICE = "voice-secret"
MAIN = "main-secret"


@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_WORKSPACE_SCOPE", "general")
    monkeypatch.setenv("VORTOONE_VOICE_MCP_TOKEN", VOICE)
    monkeypatch.setenv("VORTOONE_API_TOKEN", MAIN)
    from src.web.server import app
    return TestClient(app)


def _rpc(client, method, params=None, *, token=VOICE, msg_id=1):
    body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if msg_id is not None:
        body["id"] = msg_id
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post("/api/voice/mcp", json=body, headers=headers)


def _call(client, name, **arguments):
    reply = _rpc(client, "tools/call", {"name": name, "arguments": arguments}).json()["result"]
    return reply["content"][0]["text"], reply["isError"]


def test_only_the_voice_token_on_the_resident_assistant_gets_in(client, monkeypatch):
    assert _rpc(client, "tools/list").status_code == 200
    assert _rpc(client, "tools/list", token=None).status_code == 404
    assert _rpc(client, "tools/list", token="wrong").status_code == 404
    assert _rpc(client, "tools/list", token=MAIN).status_code == 404            # 主 API 令牌进不来
    other = client.get("/api/assistant/profile", headers={"Authorization": f"Bearer {VOICE}"})
    assert other.status_code == 401                                             # 语音令牌也进不了别的 API
    monkeypatch.setenv("VORTOONE_WORKSPACE_SCOPE", "project")
    assert _rpc(client, "tools/list").status_code == 404                        # 项目服务上不开
    monkeypatch.setenv("VORTOONE_WORKSPACE_SCOPE", "general")
    monkeypatch.delenv("VORTOONE_VOICE_MCP_TOKEN")
    assert _rpc(client, "tools/list").status_code == 404                        # 不设令牌 = 不存在


def test_mcp_handshake_and_tool_list(client):
    init = _rpc(client, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                       "clientInfo": {"name": "xiaozhi", "version": "1"}}).json()
    assert init["result"]["serverInfo"]["name"] == "vortocode-assistant" and "tools" in init["result"]["capabilities"]
    assert _rpc(client, "notifications/initialized", msg_id=None).status_code == 202
    names = [tool["name"] for tool in _rpc(client, "tools/list").json()["result"]["tools"]]
    assert names == ["today_brief"]
    assert _rpc(client, "resources/list").json()["error"]["code"] == -32601
    assert client.get("/api/voice/mcp", headers={"Authorization": f"Bearer {VOICE}"}).status_code == 405


def test_today_brief_reads_the_shared_waiting_list(client):
    assert _call(client, "today_brief") == ("现在没有需要你处理的事。", False)
    assert _call(client, "propose_task", request="做件事")[1] is True                # 已删除的工具：如实报错


def test_today_brief_sees_failed_routines(client, tmp_path):
    """语音和早报读的是同一份「等你处理」：例行作业最新一次失败也要说出来。"""
    from src.workflow.workbench.runs import CommandRun, RunLedger
    run = CommandRun.new("python -m src.scheduling.relay_duty", "cron")
    run.status, run.error = "failed", "中转站巡检失败"
    RunLedger(str(tmp_path)).save(run)
    assert _call(client, "today_brief")[0] == "有 1 件等你处理：例行作业失败。"
