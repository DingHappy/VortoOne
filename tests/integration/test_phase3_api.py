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


def test_member_signed_in_via_cookie_is_strictly_isolated_to_server_hosted_desks(
    tmp_path: Path, monkeypatch
):
    """非所有者成员（如 OIDC 登录员工）访问企业服时：
    - 可访问个人工作台，但强制落入隔离的 server_hosted 托管环境（无法越权访问宿主机路径/终端）；
    - 不可见所有者工作桌（404），不可修改策略/导出审计/配置 OIDC（403）；
    - /ws/workbench 按成员主体隔离。
    """
    from src.web import member_auth
    from src.workflow.members.accounts import MemberAccounts
    from src.workflow.members.registry import MemberRegistry

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "owner-master-token-xyz")
    app = web_server.app
    if hasattr(app.state, "workbench_services"):
        app.state.workbench_services.clear()

    # 创建一名经 OIDC 绑定的普通成员并签发外部会话 Cookie
    accounts = MemberAccounts(str(tmp_path))
    registry = MemberRegistry(str(tmp_path))
    aid = accounts.create_external_only("pm@corp.example", "PM Lin", "https://sso.corp.example", "sub-pm")
    mid = registry.provision_external_member(
        name="PM Lin", email="pm@corp.example", account=aid, issuer="https://sso.corp.example"
    )
    accounts.bind_member(aid, mid)
    member_token = accounts.open_external_session(aid, "https://sso.corp.example", "sub-pm")

    # 1. 所有者先建一个私密工作桌
    owner_client = TestClient(app)
    owner_headers = {"Authorization": "Bearer owner-master-token-xyz"}
    owner_desk = owner_client.post(
        "/api/workbench/desks",
        headers=owner_headers,
        json={"title": "Owner Private Desk", "kind": "general"},
    )
    assert owner_desk.status_code == 200
    owner_desk_id = owner_desk.json()["desk"]["id"]

    # 2. 成员凭 MEMBER_COOKIE 访问个人工作台（带同源 Origin）
    member_client = TestClient(app)
    member_client.cookies.set(member_auth.MEMBER_COOKIE, member_token)
    same_origin = {"Origin": "http://testserver"}

    # 成员看不到所有者的工作桌
    listed = member_client.get("/api/workbench/desks", headers=same_origin)
    assert listed.status_code == 200
    assert listed.json()["desks"] == []

    # 成员即使试图请求 local_sidecar + /etc，企业服也必须强制收口为 server_hosted 私有沙箱
    created = member_client.post(
        "/api/workbench/desks",
        headers=same_origin,
        json={
            "title": "PM Launch Brief",
            "kind": "code",
            "executionHost": "local_sidecar",
            "workingDir": "/etc",
            "repoRoot": "/etc",
        },
    )
    assert created.status_code == 200
    pm_desk = created.json()["desk"]
    assert pm_desk["execution_host"] == "server_hosted"
    assert pm_desk["kind"] == "general"
    assert "/workbench/hosted/" in pm_desk["working_dir"].replace("\\", "/")

    # 成员无法修改/删除所有者的工作桌
    assert member_client.patch(
        f"/api/workbench/desks/{owner_desk_id}", headers=same_origin, json={"title": "hacked"}
    ).status_code == 404

    # 成员无法调用仅管理员/所有者接口（策略修改、审计导出、OIDC 管理）
    pol = member_client.get("/api/workbench/policy", headers=same_origin)
    assert pol.status_code == 200
    assert pol.json()["canEdit"] is False
    assert member_client.put(
        "/api/workbench/policy", headers=same_origin, json={"policy": pol.json()["policy"]}
    ).status_code == 403
    assert member_client.get("/api/workbench/audit/export", headers=same_origin).status_code == 403
    assert member_client.get("/api/auth/oidc/admin/providers", headers=same_origin).status_code == 403

    # 成员工具列表强制按 server_hosted 评估：宿主机 terminal 被禁
    tools_res = member_client.get("/api/workbench/tools?executionHost=local_sidecar", headers=same_origin)
    assert tools_res.status_code == 200
    tools_by_id = {t["tool_id"]: t for t in tools_res.json()["tools"]}
    assert tools_by_id["terminal"]["policyAllowed"] is False
    assert tools_by_id["builtin"]["policyAllowed"] is True

    # /ws/workbench 成员可订阅自己的工作桌，但订阅所有者工作桌被拒（404 帧）
    with member_client.websocket_connect("/ws/workbench", headers=same_origin) as ws:
        ws.send_json({"op": "subscribe", "deskId": pm_desk["id"]})
        ok_frame = ws.receive_json()
        assert ok_frame == {"event": "subscribed", "deskId": pm_desk["id"]}
        ws.send_json({"op": "subscribe", "deskId": owner_desk_id})
        err_frame = ws.receive_json()
        assert err_frame["event"] == "error"
        assert err_frame["status"] == 404
