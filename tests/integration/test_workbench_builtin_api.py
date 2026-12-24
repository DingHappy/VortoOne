"""普通成员通过真实工作台路由使用内置对话，离线替换模型网络传输。"""

from fastapi.testclient import TestClient

from src.llm.client import LLMClient
from src.llm.usage_ledger import current_source
from src.web import member_auth
from src.web.server import app
from src.workflow.members.accounts import MemberAccounts
from src.workflow.members.registry import MemberRegistry


def test_member_builtin_http_provider_readiness_and_history(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "wb-owner-test-token")
    monkeypatch.setenv("OPENAI_API_BASE", "https://models.example/v1")
    monkeypatch.setenv("DEFAULT_MODEL", "workbench-test")
    for var in ("OPENAI_API_KEY", "OPENAI_CUSTOM_HEADERS", "VORTOONE_MODEL_ROLES"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(app.state, "workbench_services", {}, raising=False)
    calls = []

    async def answer(client, messages, **kwargs):
        calls.append((current_source(), messages, kwargs["tools"]))
        return {"content": f"answer{len(calls)}"}

    monkeypatch.setattr(LLMClient, "_chat_once", answer)
    accounts = MemberAccounts(str(tmp_path))
    aid = accounts.create_external_only("pm@corp.example", "PM", "https://sso.example", "pm")
    mid = MemberRegistry(str(tmp_path)).provision_external_member(
        name="PM", email="pm@corp.example", account=aid, issuer="https://sso.example"
    )
    accounts.bind_member(aid, mid)
    token = accounts.open_external_session(aid, "https://sso.example", "pm")
    member = TestClient(app, headers={"Origin": "http://testserver"})
    member.cookies.set(member_auth.MEMBER_COOKIE, token)
    owner = TestClient(app, headers={"Authorization": "Bearer wb-owner-test-token"})

    def status():
        res = member.get("/api/workbench/tools")
        assert res.status_code == 200
        return next(tool["status"] for tool in res.json()["tools"] if tool["tool_id"] == "builtin")

    try:
        assert status() == "unavailable"
        monkeypatch.setenv("OPENAI_API_KEY", "offline-test-key")
        assert status() == "ready" and not calls
        desk = member.post("/api/workbench/desks", json={"title": "hosted"}).json()["desk"]
        assert desk["execution_host"] == "server_hosted"
        session = member.post(
            f"/api/workbench/desks/{desk['id']}/sessions", json={"toolId": "builtin"}
        ).json()["session"]
        path = f"/api/workbench/sessions/{session['id']}"
        for i in (1, 2):
            res = member.post(path + "/prompt", json={"text": f"question{i}"})
            assert res.status_code == 200 and res.json()["state"] == "finished", res.text
            assert res.json()["text"] == f"answer{i}"
        assert owner.get(path).status_code == 404
        source, messages, tools = calls[-1]
        assert source == f"personal:{mid}" and tools is None
        assert [msg["content"] for msg in messages[1:]] == ["question1", "answer1", "question2"]
        policy = owner.get("/api/workbench/policy").json()["policy"]
        policy["models"].update(mode="enterprise_gateway", allowedProviders=["corp"])
        assert owner.put("/api/workbench/policy", json={"policy": policy}).status_code == 200
        assert status() == "unavailable"
        assert member.post(path + "/prompt", json={"text": "blocked"}).json()["state"] == "failed"
        assert len(calls) == 2
    finally:
        member.close()
        owner.close()
