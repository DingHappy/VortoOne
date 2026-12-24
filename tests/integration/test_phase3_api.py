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

    # 1.5 管理接口返回企业身份源快捷预设（飞书/钉钉/Okta 等），并支持保留原密钥编辑/停用
    admin_list = client.get("/api/auth/oidc/admin/providers")
    assert admin_list.status_code == 200
    preset_ids = {p["id"] for p in admin_list.json().get("presets", [])}
    assert {"feishu", "okta", "entra", "google"}.issubset(preset_ids)

    disable_res = client.post(
        "/api/auth/oidc/admin/providers",
        json={
            "id": prov["id"],
            "name": "Corp SSO (Paused)",
            "issuer": prov["issuer"],
            "clientId": prov["clientId"],
            "authorizationEndpoint": prov["authorizationEndpoint"],
            "tokenEndpoint": prov["tokenEndpoint"],
            "jwksUri": prov["jwksUri"],
            "allowedDomains": prov["allowedDomains"],
            "autoProvision": False,
            "discover": False,
            "enabled": False,
        },
    )
    assert disable_res.status_code == 201
    assert disable_res.json()["provider"]["hasClientSecret"] is True
    assert disable_res.json()["provider"]["enabled"] is False
    assert client.get("/api/auth/oidc/providers").json()["providers"] == []

    # 重新启用以便验证后续登录启动
    enable_res = client.post(
        "/api/auth/oidc/admin/providers",
        json={
            "id": prov["id"],
            "name": "Corp SSO",
            "issuer": prov["issuer"],
            "clientId": prov["clientId"],
            "authorizationEndpoint": prov["authorizationEndpoint"],
            "tokenEndpoint": prov["tokenEndpoint"],
            "jwksUri": prov["jwksUri"],
            "allowedDomains": prov["allowedDomains"],
            "autoProvision": False,
            "discover": False,
            "enabled": True,
        },
    )
    assert enable_res.status_code == 201

    # 2. 登录页公开接口仅返回 id/name/issuer
    pub_res = client.get("/api/auth/oidc/providers")
    assert pub_res.status_code == 200
    assert len(pub_res.json()["providers"]) == 1
    assert set(pub_res.json()["providers"][0].keys()) == {"id", "name", "issuer"}

    # 3. 发起 PKCE OIDC 登录获得授权跳转地址（验证 VORTOONE_PUBLIC_URL 受信任回跳域名优先）
    monkeypatch.setenv("VORTOONE_PUBLIC_URL", "https://vorto.corp.example")
    start_res = client.post(
        "/api/auth/oidc/start",
        headers={"Host": "evil.attacker.example"},
        json={"providerId": prov["id"], "returnTo": "/workbench"},
    )
    assert start_res.status_code == 200
    auth_url = start_res.json()["authorizationUrl"]
    assert "code_challenge_method=S256" in auth_url
    assert "redirect_uri=https%3A%2F%2Fvorto.corp.example%2Fapi%2Fauth%2Foidc%2Fcallback" in auth_url
    monkeypatch.delenv("VORTOONE_PUBLIC_URL", raising=False)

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
    from src.agents.principal import OWNER, Principal
    from src.web import app_views, member_auth
    from src.workflow.board.store import Board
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

    # ── 企业工作项可见性与编辑权隔离（安全回归） ─────────────────────────
    owner_uid = app_views.owner_id(str(tmp_path))
    board = Board(str(tmp_path))
    private_issue = board.create(
        {"type": "person", "id": owner_uid},
        {"title": "Confidential Executive Comp", "description": "Owner eyes only"},
        audience={"mode": "people", "userIds": [owner_uid], "channelId": None},
    )
    public_issue = board.create(
        {"type": "person", "id": owner_uid},
        {"title": "Q4 Launch Plan", "description": "Visible to everyone"},
        audience={"mode": "everyone", "userIds": [], "channelId": None},
    )

    # 成员列表企业工作项仅返回公开项，绝不泄露私密项
    work_res = member_client.get("/api/workbench/enterprise/work", headers=same_origin)
    assert work_res.status_code == 200
    visible_ids = {item["id"] for item in work_res.json()["items"]}
    assert public_issue["id"] in visible_ids
    assert private_issue["id"] not in visible_ids

    # 成员尝试 Pull 私密工作项必须 404
    pull_priv = member_client.post(
        "/api/workbench/enterprise/pull",
        headers=same_origin,
        json={"workId": private_issue["id"], "orgId": "local"},
    )
    assert pull_priv.status_code == 404

    # 成员在 server_hosted 工作桌执行 verifyCommand 必须被 403 拦截（禁止宿主机命令执行）
    bad_stage = member_client.post(
        f"/api/workbench/desks/{pm_desk['id']}/staging",
        headers=same_origin,
        json={"summary": "attempt shell", "verifyCommand": "echo pwn"},
    )
    assert bad_stage.status_code == 403

    # 成员生成纯摘要暂存包：推向私密工作项必须 404；推向公开工作项成功且评论作者为规范成员 ID (mid)
    ok_stage = member_client.post(
        f"/api/workbench/desks/{pm_desk['id']}/staging",
        headers=same_origin,
        json={"summary": "PM verified spec ready"},
    )
    assert ok_stage.status_code == 200
    bundle_id = ok_stage.json()["bundle"]["id"]

    push_priv = member_client.post(
        f"/api/workbench/desks/{pm_desk['id']}/staging/{bundle_id}/push",
        headers=same_origin,
        json={"targetWorkId": private_issue["id"], "moveToReview": True},
    )
    assert push_priv.status_code == 404

    push_pub = member_client.post(
        f"/api/workbench/desks/{pm_desk['id']}/staging/{bundle_id}/push",
        headers=same_origin,
        json={"targetWorkId": public_issue["id"], "moveToReview": True},
    )
    assert push_pub.status_code == 200
    activities = board.activity(public_issue["id"])
    comments = [a for a in activities if a["kind"] == "comment"]
    assert comments
    assert comments[-1]["author"] == {"type": "person", "id": mid}

    # 撤销 EVERYONE 组「编辑资料」权限后，成员再尝试 Push 必须 403
    registry.change_group(Principal(kind=OWNER, id=owner_uid), "everyone", items=())
    ok_stage2 = member_client.post(
        f"/api/workbench/desks/{pm_desk['id']}/staging",
        headers=same_origin,
        json={"summary": "Should be denied without edit_wiki"},
    )
    assert ok_stage2.status_code == 200
    push_denied = member_client.post(
        f"/api/workbench/desks/{pm_desk['id']}/staging/{ok_stage2.json()['bundle']['id']}/push",
        headers=same_origin,
        json={"targetWorkId": public_issue["id"], "moveToReview": False},
    )
    assert push_denied.status_code == 403

    # ── Phase 4：管理员个人工具台治理看板 + OIDC 外部身份列表与一键强制解绑 ──
    # 普通成员绝不可访问治理看板、自定义引擎管理或 OIDC 外部身份管理接口（403）
    assert member_client.get("/api/workbench/admin/overview", headers=same_origin).status_code == 403
    assert member_client.get("/api/workbench/custom-tools", headers=same_origin).status_code == 403
    assert member_client.post(
        "/api/workbench/custom-tools",
        headers=same_origin,
        json={"toolId": "evil-sh", "name": "Evil", "protocol": "cli_text", "binaryName": "sh"},
    ).status_code == 403
    assert member_client.get("/api/auth/oidc/admin/identities", headers=same_origin).status_code == 403
    assert member_client.delete(f"/api/auth/oidc/admin/identities/{mid}", headers=same_origin).status_code == 403

    # 所有者读取治理看板：包含 owner 与 pm@corp.example 的纯元数据统计（绝不含源码/Prompt 原文）
    overview_res = owner_client.get("/api/workbench/admin/overview?days=30", headers=owner_headers)
    assert overview_res.status_code == 200
    assert overview_res.headers["cache-control"] == "no-store"
    ov = overview_res.json()
    assert ov["metadataOnly"] is True
    assert ov["totals"]["desks"] >= 2
    assert ov["totals"]["hostedDesks"] >= 1
    assert ov["totals"]["pushedBundles"] >= 1
    by_email = {row["email"]: row for row in ov["bySubject"] if row["email"]}
    assert "pm@corp.example" in by_email
    assert by_email["pm@corp.example"]["displayName"] == "PM Lin"
    assert by_email["pm@corp.example"]["hostedDeskCount"] >= 1
    assert by_email["pm@corp.example"]["pushedCount"] >= 1

    # 所有者查询已绑定企业 SSO 的成员列表
    ids_res = owner_client.get("/api/auth/oidc/admin/identities", headers=owner_headers)
    assert ids_res.status_code == 200
    identities = ids_res.json()["identities"]
    assert len(identities) == 1
    assert identities[0]["memberId"] == mid
    assert identities[0]["email"] == "pm@corp.example"
    assert identities[0]["authMode"] == "external_only"
    assert identities[0]["status"] == "active"
    assert identities[0]["activeExternalSessions"] == 1

    # 所有者一键强制解绑外部 SSO：立即吊销在线会话并写入元数据审计，成员 Cookie 立刻 401 失效！
    unbind_res = owner_client.delete(f"/api/auth/oidc/admin/identities/{mid}", headers=owner_headers)
    assert unbind_res.status_code == 200
    unbind_data = unbind_res.json()
    assert unbind_data["unbound"] is True
    assert unbind_data["revokedSessions"] == 1

    # 成员旧会话立刻失效（401）
    kicked = member_client.get("/api/workbench/desks", headers=same_origin)
    assert kicked.status_code == 401

    # 解绑后列表显示为 revoked 且在线会话归零，审计流记录 oidc_identity_unbound
    ids_after = owner_client.get("/api/auth/oidc/admin/identities", headers=owner_headers).json()["identities"]
    assert ids_after[0]["status"] == "revoked"
    assert ids_after[0]["activeExternalSessions"] == 0
    audit_res = owner_client.get("/api/workbench/audit?limit=20", headers=owner_headers)
    assert any(item["action"] == "oidc_identity_unbound" for item in audit_res.json()["items"])


def test_phase5_sidecar_cors_allowlist_and_managed_worktree_prune(
    tmp_path: Path, monkeypatch, isolated_personal_codex_git
):
    """验证 Phase 5：
    1. 受控本机 Sidecar CORS 中间件仅精确放行 VORTOONE_SIDECAR_ALLOWED_ORIGINS 中的 https/回环源，
       拒绝 '*' 通配符、普通远程 http 源与未授权陌生源；
    2. 代码工作桌的受管 Worktree 清单准确标注关联/孤立与脏状态，prune 仅清理干净的孤立工作树；
    3. server_hosted 工作桌不触碰宿主机 Worktree。
    """
    import subprocess

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("src.sandbox.policy.shell_enabled", lambda: True)
    monkeypatch.setenv(
        "VORTOONE_SIDECAR_ALLOWED_ORIGINS",
        "https://workspace.acme.example,*,http://evil.remote,http://127.0.0.1:5173",
    )
    app = web_server.app
    if hasattr(app.state, "workbench_services"):
        app.state.workbench_services.clear()

    # 初始化本地 Git 仓库
    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@acme.example"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=tmp_path, check=True)
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, check=True, capture_output=True)

    client = TestClient(app)

    # 1. 受信任企业 HTTPS 源站：OPTIONS 预检与 GET 均获精确 CORS 头
    pre_ok = client.options(
        "/api/workbench/desks",
        headers={"Origin": "https://workspace.acme.example"},
    )
    assert pre_ok.status_code == 204
    assert pre_ok.headers["access-control-allow-origin"] == "https://workspace.acme.example"
    assert pre_ok.headers["access-control-allow-credentials"] == "true"
    assert "Origin" in pre_ok.headers["vary"]

    health_ok = client.get(
        "/api/health",
        headers={"Origin": "https://workspace.acme.example"},
    )
    assert health_ok.status_code == 200
    assert health_ok.headers["access-control-allow-origin"] == "https://workspace.acme.example"

    # 恶意源与被忽略的明文远程 HTTP 源均不得拿到 Access-Control-Allow-Origin
    for bad_origin in ("https://evil.example", "http://evil.remote"):
        bad_res = client.get("/api/health", headers={"Origin": bad_origin})
        assert "access-control-allow-origin" not in bad_res.headers

    # 2. 创建代码工作桌与 2 个隔离 Worktree 会话；删除会话 2（不删目录）使其成为孤立工作树
    desk_res = client.post(
        "/api/workbench/desks",
        json={"title": "Compare Repo", "kind": "code", "workingDir": str(tmp_path)},
    )
    assert desk_res.status_code == 200, desk_res.text
    desk = desk_res.json()["desk"]

    def create_session():
        response = client.post(
            f"/api/workbench/desks/{desk['id']}/sessions",
            json={"toolId": "builtin", "createWorktree": True},
        )
        assert response.status_code == 200, response.text
        return response.json()["session"]

    s1 = create_session()
    s2 = create_session()
    assert s1["worktree_path"] and s2["worktree_path"]
    assert s1["worktree_path"] != s2["worktree_path"]

    # 仅保留 s1 并在 s1 中写入未提交改动；删除 s2 但保留其干净目录形成孤立 Worktree
    (Path(s1["worktree_path"]) / "notes.txt").write_text("wip\n", encoding="utf-8")
    del_s2 = client.delete(f"/api/workbench/sessions/{s2['id']}?cleanupWorktree=false")
    assert del_s2.status_code == 204

    listed = client.get(f"/api/workbench/desks/{desk['id']}/worktrees")
    assert listed.status_code == 200
    wts = listed.json()["worktrees"]
    assert len(wts) == 2
    orphans = [w for w in wts if w["orphaned"]]
    attached = [w for w in wts if not w["orphaned"]]
    assert len(orphans) == 1 and orphans[0]["dirty"] is False
    assert len(attached) == 1 and attached[0]["dirty"] is True

    pruned = client.post(
        f"/api/workbench/desks/{desk['id']}/worktrees/prune",
        json={"deleteBranches": True, "force": False},
    )
    assert pruned.status_code == 200
    assert pruned.json()["removed"] == [orphans[0]["worktree_id"]]
    assert pruned.json()["skippedDirty"] == []

    # 清理后仅剩仍在使用的 s1 工作树
    after = client.get(f"/api/workbench/desks/{desk['id']}/worktrees").json()["worktrees"]
    assert len(after) == 1
    assert after[0]["orphaned"] is False

    # 3. server_hosted 工作桌永远返回空 Worktree 清单
    hosted_res = client.post(
        "/api/workbench/desks",
        json={"title": "Hosted Desk", "kind": "general", "executionHost": "server_hosted"},
    )
    assert hosted_res.status_code == 200, hosted_res.text
    hosted = hosted_res.json()["desk"]
    assert client.get(f"/api/workbench/desks/{hosted['id']}/worktrees").json()["worktrees"] == []
    assert client.post(
        f"/api/workbench/desks/{hosted['id']}/worktrees/prune",
        json={},
    ).json() == {"removed": [], "skippedDirty": []}

    # 4. Phase 7：多平台引擎目录含 Antigravity/Claude/Codex/Gemini/DeepSeek，并支持自定义引擎注册与删除
    tools_list = client.get("/api/workbench/tools?executionHost=local_sidecar").json()["tools"]
    tool_ids = {t["tool_id"] for t in tools_list}
    assert {"claude-code", "codex", "gemini-cli", "antigravity", "deepseek-harness", "cursor-agent", "pi", "aider", "goose"}.issubset(tool_ids)

    reg_res = client.post(
        "/api/workbench/custom-tools",
        json={
            "toolId": "kiro-custom",
            "name": "Kiro ACP",
            "vendor": "Kiro",
            "protocol": "acp",
            "binaryName": "kiro",
            "extraArgs": ["acp"],
        },
    )
    assert reg_res.status_code == 201
    assert reg_res.json()["tool"]["toolId"] == "kiro-custom"
    # 拒绝覆盖内置保留引擎 ID
    bad_override = client.post(
        "/api/workbench/custom-tools",
        json={"toolId": "antigravity", "name": "Hijack", "protocol": "acp", "binaryName": "sh"},
    )
    assert bad_override.status_code == 400
    assert any(t["toolId"] == "kiro-custom" for t in client.get("/api/workbench/custom-tools").json()["tools"])
    assert client.delete("/api/workbench/custom-tools/kiro-custom").status_code == 204
