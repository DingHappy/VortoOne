"""ADR-043 Phase 3 集成测试：OIDC 管理/公开路由、server_hosted 模式与审计日志导出。"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from src.web import server as web_server


def test_phase3_oidc_admin_public_hosted_desk_and_audit_export_http(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    app = web_server.app
    if hasattr(app.state, "workbench_services"):
        app.state.workbench_services.clear()

    client = TestClient(app)

    # 1. 管理员配置一个通用 OIDC 提供方（响应绝不回传 clientSecret 明文）
    create_res = client.post(
        "/api/auth/oidc/admin/providers",
        json={
            "name": "Corp SSO",
            "issuer": "https://id.corp.example",
            "clientId": "vorto-corp",
            "clientSecret": "top-secret-999",
            "authorizationEndpoint": "https://id.corp.example/oauth2/authorize",
            "tokenEndpoint": "https://id.corp.example/oauth2/token",
            "jwksUri": "https://id.corp.example/.well-known/jwks.json",
            "allowedDomains": ["corp.example"],
            "autoProvision": False,
            "enabled": True,
        },
    )
    assert create_res.status_code == 201
    prov = create_res.json()["provider"]
    assert prov["hasClientSecret"] is True
    assert "top-secret-999" not in create_res.text

    # 2. 登录页公开接口仅返回 id/name/issuer
    pub_res = client.get("/api/auth/oidc/providers")
    assert pub_res.status_code == 200
    assert len(pub_res.json()["providers"]) == 1
    assert set(pub_res.json()["providers"][0].keys()) == {"id", "name", "issuer"}

    # 3. 发起 PKCE OIDC 登录获得授权跳转地址
    start_res = client.post(
        "/api/auth/oidc/start",
        json={"providerId": prov["id"], "returnTo": "/workbench"},
    )
    assert start_res.status_code == 200
    assert "code_challenge_method=S256" in start_res.json()["authorizationUrl"]

    # 4. 创建 server_hosted 轻量托管工作台并导出 JSONL / CSV 审计日志
    desk_res = client.post(
        "/api/workbench/desks",
        json={
            "title": "Ops Weekly Analysis",
            "kind": "general",
            "executionHost": "server_hosted",
            "orgId": "local",
        },
    )
    assert desk_res.status_code == 200
    assert desk_res.json()["desk"]["execution_host"] == "server_hosted"

    exp_jsonl = client.get("/api/workbench/audit/export?format=jsonl")
    assert exp_jsonl.status_code == 200
    assert exp_jsonl.headers["cache-control"] == "no-store"
    assert "hosted_desk_created" in exp_jsonl.text

    exp_csv = client.get("/api/workbench/audit/export?format=csv")
    assert exp_csv.status_code == 200
    assert "attachment; filename=\"workbench-audit.csv\"" in exp_csv.headers["content-disposition"]
    assert "hosted_desk_created" in exp_csv.text

    # 5. 删除 OIDC 提供方
    del_res = client.delete(f"/api/auth/oidc/admin/providers/{prov['id']}")
    assert del_res.status_code == 204
    assert client.get("/api/auth/oidc/providers").json()["providers"] == []
