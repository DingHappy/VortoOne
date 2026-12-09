"""统一外部 Harness 注册表与 Owner API（Harness Hub）测试。"""
from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from src.agents import harness_registry
from src.agents.backends.acp import COMMANDS as ACP_COMMANDS, AcpResult
from src.agents.external_workers import WorkerRun


def test_acp_commands_include_gemini_and_qwen():
    assert ACP_COMMANDS["opencode"] == ["opencode", "acp"]
    assert ACP_COMMANDS["deepseek-harness"] == ["dsh", "--profile", "acp"]
    assert ACP_COMMANDS["gemini-cli"] == ["gemini", "--experimental-acp"]
    assert ACP_COMMANDS["qwen-code"] == ["qwen", "--experimental-acp"]


def test_inspect_all_harnesses_detects_codex_claude_gemini_and_qwen(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    (fake_home / ".codex").mkdir()
    (fake_home / ".codex" / "auth.json").write_text('{"tokens":{"access_token":"x"}}', encoding="utf-8")
    (fake_home / ".codex" / "config.toml").write_text('model = "gpt-5.4"\n', encoding="utf-8")
    (fake_home / ".claude").mkdir()
    (fake_home / ".claude" / ".credentials.json").write_text('{"oauth":"ok"}', encoding="utf-8")
    (fake_home / ".claude" / "settings.json").write_text('{"model":"claude-sonnet-4-5"}', encoding="utf-8")
    (fake_home / ".gemini").mkdir()
    (fake_home / ".gemini" / "oauth_creds.json").write_text('{"token":"ok"}', encoding="utf-8")

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("VORTOONE_WORKER_HOME", raising=False)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    installed_bins = {
        "codex": "/opt/homebrew/bin/codex",
        "claude": "/opt/homebrew/bin/claude",
        "gemini": "/opt/homebrew/bin/gemini",
        "qwen": "/opt/homebrew/bin/qwen",
    }
    monkeypatch.setattr(harness_registry, "worker_binary", lambda name: installed_bins.get(name))
    monkeypatch.setattr(harness_registry, "codex_home", lambda: fake_home / ".codex")
    monkeypatch.setattr(harness_registry, "claude_config_dir", lambda: fake_home / ".claude")
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: fake_home))

    async def _fake_anti():
        return "cli_missing"

    async def _fake_dsh():
        return {"status": "cli_missing"}

    async def _fake_pi():
        return {"status": "cli_missing"}

    monkeypatch.setattr("src.agents.backends.antigravity.personal_antigravity_status", _fake_anti)
    monkeypatch.setattr("src.agents.backends.deepseek_harness.personal_deepseek_harness_view", _fake_dsh)
    monkeypatch.setattr("src.agents.backends.pi.personal_pi_status", _fake_pi)
    monkeypatch.setattr("src.agents.personal_opencode.personal_opencode_status", lambda: "missing")

    data = asyncio.run(harness_registry.inspect_all_harnesses())
    by_id = {row["id"]: row for row in data["harnesses"]}

    assert len(data["harnesses"]) == 8
    assert by_id["codex"]["status"] == "ready" and by_id["codex"]["model"] == "gpt-5.4"
    assert by_id["claude-code"]["status"] == "ready" and by_id["claude-code"]["model"] == "claude-sonnet-4-5"
    assert by_id["gemini-cli"]["status"] == "ready" and by_id["gemini-cli"]["protocol"] == "acp"
    assert by_id["qwen-code"]["status"] == "login_required" and by_id["qwen-code"]["installed"] is True
    assert by_id["opencode"]["status"] == "cli_missing"
    assert data["summary"]["total"] == 8
    assert data["summary"]["installed"] == 4
    assert data["summary"]["ready"] == 3


def test_harness_owner_api_and_unified_run_dispatch(tmp_path, monkeypatch):
    from src.web import app_views as views
    from src.web.server import app

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "owner-harness-token")
    org_id = views.home_id(str(tmp_path))

    # Mock worker & ACP invocations
    called: list[tuple[str, str, bool]] = []

    def fake_run_worker(worker, prompt, *, cwd, write=False, timeout=120, model=""):
        called.append((worker, prompt, write))
        return WorkerRun(worker=worker, final_text=f"[{worker}] ok: {prompt}", exit_code=0, started=True)

    monkeypatch.setattr("src.agents.external_workers.run_worker", fake_run_worker)
    monkeypatch.setattr(harness_registry, "worker_binary", lambda name: f"/usr/local/bin/{name}")

    class FakeAcp:
        def __init__(self, argv, *, cwd, env):
            self.argv = argv

        async def run(self, prompt, *, timeout):
            called.append((self.argv[0], prompt, False))
            return AcpResult(text=f"[acp] ok: {prompt}")

    monkeypatch.setattr(harness_registry, "AcpSession", FakeAcp)

    client = TestClient(app)
    owner_h = {"Authorization": "Bearer owner-harness-token", "Origin": "http://testserver"}

    # 未认证拒绝
    assert client.get(f"/api/app/organizations/{org_id}/harnesses").status_code == 401

    # Owner 可列全量 Harness
    res = client.get(f"/api/app/organizations/{org_id}/harnesses", headers=owner_h)
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["summary"]["total"] == 8
    assert {item["id"] for item in payload["harnesses"]} >= {
        "codex", "claude-code", "gemini-cli", "antigravity", "opencode", "deepseek-harness", "pi", "qwen-code",
    }

    # 跨源 POST 被拒
    cross = client.post(
        f"/api/app/organizations/{org_id}/harnesses/claude-code/run",
        headers={"Authorization": "Bearer owner-harness-token", "Origin": "https://evil.example"},
        json={"prompt": "hi"},
    )
    assert cross.status_code == 403

    # 未知 harness 返回 404
    assert client.post(
        f"/api/app/organizations/{org_id}/harnesses/unknown-xyz/run",
        headers=owner_h,
        json={"prompt": "hi"},
    ).status_code == 404

    # 统一试跑 Claude Code（严格 write=False 只读）
    r_claude = client.post(
        f"/api/app/organizations/{org_id}/harnesses/claude-code/run",
        headers=owner_h,
        json={"prompt": "总结一下今日计划"},
    )
    assert r_claude.status_code == 200, r_claude.text
    assert r_claude.json()["ok"] is True
    assert "[claude] ok: 总结一下今日计划" in r_claude.json()["text"]
    assert called[-1] == ("claude", "总结一下今日计划", False)

    # 统一试跑 Gemini CLI（走 ACP）
    r_gemini = client.post(
        f"/api/app/organizations/{org_id}/harnesses/gemini-cli/run",
        headers=owner_h,
        json={"prompt": "hello gemini", "timeoutSeconds": 60},
    )
    assert r_gemini.status_code == 200, r_gemini.text
    assert r_gemini.json()["ok"] is True
    assert "[acp] ok: hello gemini" in r_gemini.json()["text"]


def test_harness_specialist_lifecycle_api_and_execution(monkeypatch, tmp_path):
    """Step 2：一键将已就绪外部 Harness 绑定为团队专员（Slime），支持 API 创建、目录曝光及频道/私聊执行。"""
    import asyncio
    from fastapi.testclient import TestClient

    from src.agents import staff as staff_exec
    from src.agents import harness_registry as hr
    from src.web import app_views
    from src.web.server import app
    from src.workflow.staff.registry import StaffRegistry
    from src.workflow.staff.roles import harness_specialist_role
    from src.workflow.tasks.collaboration import CollaborationService

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "owner-harness-token")
    org_id = app_views.home_id(str(tmp_path))

    ready_gemini = {
        "id": "gemini-cli",
        "name": "Gemini CLI",
        "vendor": "Google",
        "protocol": "acp",
        "status": "ready",
        "installed": True,
        "ready": True,
        "binaryPath": "/usr/local/bin/gemini",
        "model": None,
        "capabilities": ["chat", "code", "acp"],
        "installUrl": "https://github.com/google-gemini/gemini-cli",
        "authCommand": "gemini",
        "summaryZh": "Google Gemini CLI",
        "summaryEn": "Google Gemini CLI",
    }
    missing_qwen = {**ready_gemini, "id": "qwen-code", "name": "Qwen Code", "status": "cli_missing", "installed": False, "ready": False}

    async def fake_inspect_harness(hid: str):
        if hid == "gemini-cli":
            return dict(ready_gemini)
        if hid == "qwen-code":
            return dict(missing_qwen)
        return None

    async def fake_inspect_all():
        return {
            "harnesses": [dict(ready_gemini), dict(missing_qwen)],
            "summary": {"total": 2, "installed": 1, "ready": 1},
        }

    monkeypatch.setattr(hr, "inspect_harness", fake_inspect_harness)
    monkeypatch.setattr(hr, "inspect_all_harnesses", fake_inspect_all)

    client = TestClient(app)
    owner_h = {"Authorization": "Bearer owner-harness-token", "Origin": "http://testserver"}

    # 未就绪 Harness 返回 409
    r_not_ready = client.post(
        f"/api/app/organizations/{org_id}/harnesses/qwen-code/agents",
        headers=owner_h,
        json={"name": "Qwen 专员", "handle": "qwen-helper"},
    )
    assert r_not_ready.status_code == 409

    # 未知 Harness 返回 404
    r_unknown = client.post(
        f"/api/app/organizations/{org_id}/harnesses/nope/agents",
        headers=owner_h,
        json={"name": "Nope", "handle": "nope-helper"},
    )
    assert r_unknown.status_code == 404

    # 跨源被拒
    r_cross = client.post(
        f"/api/app/organizations/{org_id}/harnesses/gemini-cli/agents",
        headers={"Authorization": "Bearer owner-harness-token", "Origin": "https://evil.example"},
        json={"name": "Gemini 专员", "handle": "gemini-helper"},
    )
    assert r_cross.status_code == 403

    # 正常一键绑定 Gemini CLI 团队专员
    r_create = client.post(
        f"/api/app/organizations/{org_id}/harnesses/gemini-cli/agents",
        headers=owner_h,
        json={
            "name": "Gemini 架构师",
            "handle": "gemini-arch",
            "title": "Gemini CLI 专员",
            "instructions": "专注架构评审与代码分析",
        },
    )
    assert r_create.status_code == 200, r_create.text
    created = r_create.json()
    assert created["handle"] == "gemini-arch"
    assert created["name"] == "Gemini 架构师"
    assert created["harnessId"] == "gemini-cli"
    assert created["hasCredential"] is True

    # GET /harnesses 返回已绑定的 boundAgents
    r_list = client.get(f"/api/app/organizations/{org_id}/harnesses", headers=owner_h)
    assert r_list.status_code == 200
    g_row = next(h for h in r_list.json()["harnesses"] if h["id"] == "gemini-cli")
    assert len(g_row["boundAgents"]) == 1
    assert g_row["boundAgents"][0]["handle"] == "gemini-arch"

    # 验证 StaffRegistry & 执行器（含频道 @ 协同与实时进度快照）
    reg = StaffRegistry(str(tmp_path))
    member = reg.member("gemini-arch")
    role = reg.role(member["role"])
    assert harness_specialist_role(role) is True
    assert member["engine"] == "gemini-cli"

    work = CollaborationService(str(tmp_path), "owner")
    task = work.create(
        "请帮我评审这段架构设计",
        "gemini-arch",
        dispatch={
            "source": "staff",
            "member": "gemini-arch",
            "role": role["id"],
            "channel": {"id": "ch_team", "name": "研发频道"},
        },
    )
    work.start(task.id, 1)

    seen_calls: list[tuple[str, str]] = []

    async def fake_run_harness_turn(hid: str, prompt: str, *, model: str = "", timeout: float = 120.0, decide=None, **_kw):
        seen_calls.append((hid, prompt))
        return {"harnessId": hid, "ok": True, "text": "架构设计清晰，无明显单点瓶颈。", "error": None, "model": None}

    monkeypatch.setattr(hr, "run_harness_turn", fake_run_harness_turn)

    reply = asyncio.run(
        staff_exec._execute_harness_specialist(
            str(tmp_path),
            work.get(task.id),
            work,
            role,
            member,
            lambda: None,
            None,
        )
    )
    assert reply == "架构设计清晰，无明显单点瓶颈。"
    assert seen_calls and seen_calls[0][0] == "gemini-cli"
    assert "专注架构评审与代码分析" in seen_calls[0][1]
    assert "请帮我评审这段架构设计" in seen_calls[0][1]

    # 实时执行快照已关闭为 finished
    final_task = work.get(task.id)
    exec_rec = final_task.collaboration.get("execution") or {}
    assert exec_rec.get("closed") is True
    assert exec_rec.get("snapshot", {}).get("state") == "finished"


def test_harness_permission_ask_bridges_to_unified_and_mobile_approval_inbox(monkeypatch, tmp_path):
    """Step 3：外部 Harness 的 ACP 权限询问桥接到 VortoOne 统一审批箱与 iOS 2.0 移动审批。"""
    import asyncio
    from contextlib import asynccontextmanager

    from src.agents import harness_registry as hr
    from src.agents import staff as staff_exec
    from src.agents.backends.acp import PermissionAsk
    from src.agents.principal import OWNER, Principal
    from src.web import app_views
    from src.workflow.staff.agent_lifecycle import create_harness_specialist
    from src.workflow.staff.owner_confirmation import owner_route
    from src.workflow.staff.registry import StaffRegistry
    from src.workflow.staff.service import StaffService, _ActiveBudget, _BUDGET
    from src.workflow.tasks.collaboration import CollaborationService

    monkeypatch.chdir(tmp_path)
    root = str(tmp_path)
    owner = Principal(OWNER, app_views.owner_id(root))

    staff_id = create_harness_specialist(
        root,
        owner,
        harness_id="gemini-cli",
        name="Gemini 审批测试专员",
        handle="gemini-approve",
        instructions="用于测试权限审批桥接",
    )
    reg = StaffRegistry(root)
    member = reg.member(staff_id)
    role = reg.role(member["role"])

    class DummyRunner:
        @asynccontextmanager
        async def waiting_for_owner(self, _task_id):
            yield

    service = StaffService(root, runner=DummyRunner(), execute=lambda *a, **kw: None)
    work = CollaborationService(root, owner.id)
    task = work.create(
        "请抓取公开文档并总结",
        staff_id,
        dispatch={"source": "staff", "member": staff_id, "role": role["id"]},
    )
    work.start(task.id, 1)

    observed: dict = {}

    async def fake_run_harness_turn(hid: str, prompt: str, *, model: str = "", timeout: float = 120.0, decide=None, **_kw):
        assert decide is not None
        # 1. 高危写/执行类权限询问立即 fail-closed 拒绝，不进入审批箱
        denied_exec = await decide(PermissionAsk(title="Run rm -rf", kind="execute", raw_input={"cmd": "rm -rf /"}))
        observed["denied_exec"] = denied_exec

        # 2. 只读类权限询问进入统一审批箱（Desktop + iOS 2.0 mobile_snapshot 均可审批）
        async def approve_from_mobile():
            for _ in range(50):
                snap = service.actions.mobile_snapshot()
                if snap["cards"]:
                    card = snap["cards"][0]
                    observed["mobile_card"] = card
                    with owner_route(root):
                        service.actions.decide(
                            card["task_id"],
                            card["id"],
                            approve=True,
                            expected_digest=card["digest"],
                            nonce=card["nonce"],
                            round=card["round"],
                            instance=card["instance"],
                            runtime=card["runtime"],
                        )
                    return
                await asyncio.sleep(0.01)
            raise AssertionError("approval card never appeared in mobile_snapshot")

        approver = asyncio.create_task(approve_from_mobile())
        approved_fetch = await decide(
            PermissionAsk(
                title="Fetch release notes",
                kind="fetch",
                raw_input={"url": "https://example.com/notes"},
                locations=["https://example.com/notes"],
            )
        )
        await approver
        observed["approved_fetch"] = approved_fetch
        return {"harnessId": hid, "ok": True, "text": "已按批准读取并完成总结。", "error": None, "model": None}

    monkeypatch.setattr(hr, "run_harness_turn", fake_run_harness_turn)

    async def run_all():
        budget = _ActiveBudget(task.id, 600)
        token = _BUDGET.set(budget)
        try:
            budget.resume()
            return await staff_exec._execute_harness_specialist(
                root,
                work.get(task.id),
                work,
                role,
                member,
                lambda: None,
                service,
            )
        finally:
            budget.pause()
            _BUDGET.reset(token)

    reply = asyncio.run(run_all())
    assert reply == "已按批准读取并完成总结。"
    assert observed["denied_exec"] is False
    assert observed["approved_fetch"] is True
    card = observed["mobile_card"]
    assert card["tool"] == "harness:gemini-cli:fetch"
    assert card["kind"] == "read"
    assert card["can_decide"] is True
    assert "Fetch release notes" in card["message"]


def test_project_registry_and_multi_specialist_project_binding(monkeypatch, tmp_path):
    """本地 Git 项目管理 CRUD + 单 Harness 一对多专员 + 项目级隔离写代码专员绑定。"""
    import subprocess
    from fastapi.testclient import TestClient

    from src.agents import harness_registry as hr
    from src.web import app_views
    from src.web.server import app
    from src.workflow.staff.registry import StaffRegistry

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "owner-proj-token")
    projects_file = tmp_path / "resident_projects.json"
    monkeypatch.setenv("VORTOONE_RESIDENT_PROJECTS", str(projects_file))
    org_id = app_views.home_id(str(tmp_path))

    # 创建两个真实的本地 Git 仓库 + 一个非 Git 目录
    repo_web = tmp_path / "repo-web"
    repo_api = tmp_path / "repo-api"
    not_git = tmp_path / "plain-dir"
    for d in (repo_web, repo_api, not_git):
        d.mkdir()
    subprocess.run(["git", "init", str(repo_web)], check=True, capture_output=True)
    subprocess.run(["git", "init", str(repo_api)], check=True, capture_output=True)

    ready_claude = {
        "id": "claude-code",
        "name": "Claude Code",
        "vendor": "Anthropic",
        "protocol": "cli",
        "status": "ready",
        "installed": True,
        "ready": True,
        "binaryPath": "/usr/local/bin/claude",
        "model": None,
        "capabilities": ["chat", "code", "agent_engine", "confined_sandbox"],
        "installUrl": "https://docs.anthropic.com/en/docs/claude-code",
        "authCommand": "claude login",
        "summaryZh": "Claude Code",
        "summaryEn": "Claude Code",
    }
    ready_gemini = {**ready_claude, "id": "gemini-cli", "name": "Gemini CLI", "vendor": "Google", "protocol": "acp"}

    async def fake_inspect_harness(hid: str):
        if hid == "claude-code":
            return dict(ready_claude)
        if hid == "gemini-cli":
            return dict(ready_gemini)
        return None

    async def fake_inspect_all():
        return {
            "harnesses": [dict(ready_claude), dict(ready_gemini)],
            "summary": {"total": 2, "installed": 2, "ready": 2},
        }

    monkeypatch.setattr(hr, "inspect_harness", fake_inspect_harness)
    monkeypatch.setattr(hr, "inspect_all_harnesses", fake_inspect_all)

    client = TestClient(app)
    owner_h = {"Authorization": "Bearer owner-proj-token", "Origin": "http://testserver"}

    # 1. 非 Git 目录登记被拒
    r_bad = client.post(
        f"/api/app/organizations/{org_id}/projects",
        headers=owner_h,
        json={"name": "BadDir", "repoRoot": str(not_git)},
    )
    assert r_bad.status_code == 400

    # 2. 登记两个本地 Git 项目
    r_p1 = client.post(
        f"/api/app/organizations/{org_id}/projects",
        headers=owner_h,
        json={"name": "VortoWeb", "repoRoot": str(repo_web), "port": 8081},
    )
    assert r_p1.status_code == 200, r_p1.text
    r_p2 = client.post(
        f"/api/app/organizations/{org_id}/projects",
        headers=owner_h,
        json={"name": "VortoAPI", "repoRoot": str(repo_api), "port": 8082},
    )
    assert r_p2.status_code == 200, r_p2.text
    assert len(r_p2.json()["projects"]) == 2

    # 重复同名项目被拒
    r_dup = client.post(
        f"/api/app/organizations/{org_id}/projects",
        headers=owner_h,
        json={"name": "vortoweb", "repoRoot": str(repo_web)},
    )
    assert r_dup.status_code == 400

    # 3. 同一 Harness（Claude Code）绑定 3 个不同专员（2 个项目写代码 + 1 个纯对话）
    r_a1 = client.post(
        f"/api/app/organizations/{org_id}/harnesses/claude-code/agents",
        headers=owner_h,
        json={"name": "Claude 前端", "handle": "claude-web", "project": "VortoWeb"},
    )
    assert r_a1.status_code == 200, r_a1.text
    assert r_a1.json()["boundProject"] == "VortoWeb"
    assert r_a1.json()["harnessId"] == "claude-code"

    r_a2 = client.post(
        f"/api/app/organizations/{org_id}/harnesses/claude-code/agents",
        headers=owner_h,
        json={"name": "Claude 后端", "handle": "claude-api", "project": "VortoAPI"},
    )
    assert r_a2.status_code == 200, r_a2.text
    assert r_a2.json()["boundProject"] == "VortoAPI"

    r_a3 = client.post(
        f"/api/app/organizations/{org_id}/harnesses/claude-code/agents",
        headers=owner_h,
        json={"name": "Claude 顾问", "handle": "claude-chat"},
    )
    assert r_a3.status_code == 200, r_a3.text
    assert "boundProject" not in r_a3.json()

    # 只读 Harness（Gemini CLI）尝试绑定项目返回 400
    r_ro_proj = client.post(
        f"/api/app/organizations/{org_id}/harnesses/gemini-cli/agents",
        headers=owner_h,
        json={"name": "Gemini Dev", "handle": "gemini-dev", "project": "VortoWeb"},
    )
    assert r_ro_proj.status_code == 400

    # 4. GET /harnesses 返回 supportsProjectBinding、projects 以及全部 3 个 boundAgents
    r_list = client.get(f"/api/app/organizations/{org_id}/harnesses", headers=owner_h)
    assert r_list.status_code == 200
    body = r_list.json()
    assert {p["name"] for p in body["projects"]} == {"VortoWeb", "VortoAPI"}
    claude_row = next(h for h in body["harnesses"] if h["id"] == "claude-code")
    gemini_row = next(h for h in body["harnesses"] if h["id"] == "gemini-cli")
    assert claude_row["supportsProjectBinding"] is True
    assert gemini_row["supportsProjectBinding"] is False
    bound_map = {a["handle"]: a["project"] for a in claude_row["boundAgents"]}
    assert bound_map == {"claude-web": "VortoWeb", "claude-api": "VortoAPI", "claude-chat": None}

    # 验证 StaffRegistry 中项目开发专员具有正确的 project_binding 与 developer 权限
    reg = StaffRegistry(str(tmp_path))
    dev_member = reg.member("claude-web")
    dev_role = reg.role(dev_member["role"])
    assert dev_role["project"] == "VortoWeb"
    assert dev_role["project_binding"]["repo_root"] == str(repo_web.resolve())
    assert dev_role["grants"]["project"] is True
    assert "write" in dev_role["grants"]["operations"]

    # 5. 移除项目
    r_del = client.delete(f"/api/app/organizations/{org_id}/projects/VortoAPI", headers=owner_h)
    assert r_del.status_code == 200
    assert [p["name"] for p in r_del.json()["projects"]] == ["VortoWeb"]


def test_main_assistant_harness_switching_api_and_views(monkeypatch, tmp_path):
    """主助理支持切换到任意已就绪外部 Harness，并可随时切回 VortoOne 原生引擎。"""
    from fastapi.testclient import TestClient

    from src.agents import harness_registry as hr
    from src.memory.assistant_profile import harness_override
    from src.web import app_views
    from src.web.server import app

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "owner-main-h-token")
    org_id = app_views.home_id(str(tmp_path))

    ready_codex = {
        "id": "codex",
        "name": "ChatGPT (Codex)",
        "vendor": "OpenAI / ChatGPT",
        "protocol": "cli",
        "status": "ready",
        "installed": True,
        "ready": True,
        "binaryPath": "/usr/local/bin/codex",
        "model": None,
        "capabilities": ["chat", "code"],
        "installUrl": "https://developers.openai.com/codex/cli/",
        "authCommand": "codex login",
        "summaryZh": "Codex",
        "summaryEn": "Codex",
    }
    ready_claude = {**ready_codex, "id": "claude-code", "name": "Claude Code", "vendor": "Anthropic"}
    missing_qwen = {**ready_codex, "id": "qwen-code", "name": "Qwen Code", "status": "cli_missing", "installed": False, "ready": False}

    async def fake_inspect_harness(hid: str):
        return {"codex": dict(ready_codex), "claude-code": dict(ready_claude), "qwen-code": dict(missing_qwen)}.get(hid)

    async def fake_inspect_all():
        return {
            "harnesses": [dict(ready_codex), dict(ready_claude), dict(missing_qwen)],
            "summary": {"total": 3, "installed": 2, "ready": 2},
        }

    monkeypatch.setattr(hr, "inspect_harness", fake_inspect_harness)
    monkeypatch.setattr(hr, "inspect_all_harnesses", fake_inspect_all)

    client = TestClient(app)
    owner_h = {"Authorization": "Bearer owner-main-h-token", "Origin": "http://testserver"}

    # 默认是 vortocode
    r0 = client.get(f"/api/app/organizations/{org_id}/harnesses", headers=owner_h)
    assert r0.status_code == 200
    assert r0.json()["mainHarness"] == "vortocode"
    assert harness_override(str(tmp_path)) == ""

    # 跨源、未知、未就绪均被拒绝
    assert client.put(
        f"/api/app/organizations/{org_id}/main-harness",
        headers={"Authorization": "Bearer owner-main-h-token", "Origin": "https://evil.example"},
        json={"harnessId": "codex"},
    ).status_code == 403
    assert client.put(
        f"/api/app/organizations/{org_id}/main-harness",
        headers=owner_h,
        json={"harnessId": "unknown-xyz"},
    ).status_code == 404
    assert client.put(
        f"/api/app/organizations/{org_id}/main-harness",
        headers=owner_h,
        json={"harnessId": "qwen-code"},
    ).status_code == 409

    # 切换主助理到 ChatGPT (Codex)
    r_codex = client.put(
        f"/api/app/organizations/{org_id}/main-harness",
        headers=owner_h,
        json={"harnessId": "codex"},
    )
    assert r_codex.status_code == 200, r_codex.text
    assert r_codex.json()["mainHarness"] == "codex"
    assert harness_override(str(tmp_path)) == "codex"

    # 主助理目录项自动暴露 harnessId 与 hasCredential=True
    main_row = app_views.agents(str(tmp_path))[0]
    assert main_row["harnessId"] == "codex"
    assert main_row["hasCredential"] is True

    # 再切换到 Claude Code
    r_claude = client.put(
        f"/api/app/organizations/{org_id}/main-harness",
        headers=owner_h,
        json={"harnessId": "claude-code"},
    )
    assert r_claude.status_code == 200
    assert r_claude.json()["mainHarness"] == "claude-code"

    # 切回 VortoOne 原生引擎
    r_back = client.put(
        f"/api/app/organizations/{org_id}/main-harness",
        headers=owner_h,
        json={"harnessId": "vortocode"},
    )
    assert r_back.status_code == 200
    assert r_back.json()["mainHarness"] == "vortocode"
    assert harness_override(str(tmp_path)) == ""
    assert "harnessId" not in app_views.agents(str(tmp_path))[0]


def test_project_delivery_branch_diff_cross_harness_review_and_safe_merge(monkeypatch, tmp_path):
    """方向 #2：交付分支列表、Diff 预览、跨 Harness 交叉 Code Review 与安全合入（脏工作区自动拦截）。"""
    import subprocess
    from fastapi.testclient import TestClient

    from src.agents import harness_registry as hr
    from src.agents import harness_review as hrev
    from src.web import app_views
    from src.web.server import app

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "owner-review-token")
    monkeypatch.setenv("VORTOONE_RESIDENT_PROJECTS", str(tmp_path / "resident_projects.json"))
    org_id = app_views.home_id(str(tmp_path))

    # 初始化带基线提交和交付分支的真实 Git 仓库
    repo = tmp_path / "demo-repo"
    repo.mkdir()
    git = lambda *args: subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
    git("init", "-b", "main")
    git("config", "user.email", "test@vortoone.local")
    git("config", "user.name", "VortoOne Test")
    (repo / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    git("add", "app.py")
    git("commit", "-m", "initial commit")

    # 模拟 Codex 交付分支
    git("checkout", "-b", "vorto/team-codex-r1")
    (repo / "app.py").write_text("def greet(name='world'):\n    return f'hello {name}'\n", encoding="utf-8")
    git("add", "app.py")
    git("commit", "-m", "feat: add name param to greet")
    git("checkout", "main")

    ready_claude = {
        "id": "claude-code",
        "name": "Claude Code",
        "vendor": "Anthropic",
        "protocol": "cli",
        "status": "ready",
        "installed": True,
        "ready": True,
        "binaryPath": "/usr/local/bin/claude",
        "model": None,
        "capabilities": ["chat", "code"],
        "installUrl": "https://docs.anthropic.com/en/docs/claude-code",
        "authCommand": "claude login",
        "summaryZh": "Claude Code",
        "summaryEn": "Claude Code",
    }

    async def fake_inspect_harness(hid: str):
        return dict(ready_claude) if hid == "claude-code" else None

    captured_prompts: list[str] = []

    async def fake_run_harness_turn(hid: str, prompt: str, *, model: str = "", timeout: float = 120.0, decide=None, **_kw):
        captured_prompts.append(prompt)
        return {
            "harnessId": hid,
            "ok": True,
            "text": "1. 总体结论：推荐合入\n2. 未发现明显 Bug\n3. 建议补充类型标注",
            "error": None,
            "model": None,
        }

    monkeypatch.setattr(hr, "inspect_harness", fake_inspect_harness)
    monkeypatch.setattr(hrev, "run_harness_turn", fake_run_harness_turn)

    client = TestClient(app)
    owner_h = {"Authorization": "Bearer owner-review-token", "Origin": "http://testserver"}

    # 登记项目
    assert client.post(
        f"/api/app/organizations/{org_id}/projects",
        headers=owner_h,
        json={"name": "DemoRepo", "repoRoot": str(repo)},
    ).status_code == 200

    # 1. 列出分支：vorto/team-codex-r1 置顶为交付分支
    r_branches = client.get(f"/api/app/organizations/{org_id}/projects/DemoRepo/branches", headers=owner_h)
    assert r_branches.status_code == 200, r_branches.text
    b_data = r_branches.json()
    assert b_data["currentBranch"] == "main"
    assert b_data["branches"][0]["name"] == "vorto/team-codex-r1"
    assert b_data["branches"][0]["isDelivery"] is True

    # 2. 查看 Diff
    r_diff = client.get(
        f"/api/app/organizations/{org_id}/projects/DemoRepo/diff",
        headers=owner_h,
        params={"branch": "vorto/team-codex-r1"},
    )
    assert r_diff.status_code == 200, r_diff.text
    d_data = r_diff.json()
    assert d_data["filesCount"] == 1
    assert d_data["files"][0]["path"] == "app.py"
    assert "+def greet(name='world'):" in d_data["diff"]

    # 3. 发起 Claude Code 交叉 Review
    r_rev = client.post(
        f"/api/app/organizations/{org_id}/projects/DemoRepo/cross-review",
        headers=owner_h,
        json={
            "branch": "vorto/team-codex-r1",
            "reviewerHarnessId": "claude-code",
            "focus": "检查默认参数兼容性",
        },
    )
    assert r_rev.status_code == 200, r_rev.text
    rev_data = r_rev.json()
    assert rev_data["ok"] is True
    assert rev_data["reviewerName"] == "Claude Code"
    assert "推荐合入" in rev_data["review"]
    assert captured_prompts and "检查默认参数兼容性" in captured_prompts[0]

    # 4. 工作区有未提交改动时拒绝合入（409）
    (repo / "dirty.txt").write_text("uncommitted", encoding="utf-8")
    r_dirty = client.post(
        f"/api/app/organizations/{org_id}/projects/DemoRepo/merge",
        headers=owner_h,
        json={"branch": "vorto/team-codex-r1"},
    )
    assert r_dirty.status_code == 409
    (repo / "dirty.txt").unlink()

    # 5. 没有远端的仓库也不在本地直接合进默认分支 main
    r_main = client.post(
        f"/api/app/organizations/{org_id}/projects/DemoRepo/merge",
        headers=owner_h,
        json={"branch": "vorto/team-codex-r1"},
    )
    assert r_main.status_code == 409, r_main.text
    assert "PR" in r_main.json()["error"]["message"]
    assert "hello {name}" not in (repo / "app.py").read_text(encoding="utf-8")

    # 6. 当前在非默认分支上：没有远端时本地合入
    git("checkout", "-b", "develop")
    r_merge = client.post(
        f"/api/app/organizations/{org_id}/projects/DemoRepo/merge",
        headers=owner_h,
        json={"branch": "vorto/team-codex-r1"},
    )
    assert r_merge.status_code == 200, r_merge.text
    assert r_merge.json()["ok"] is True
    assert r_merge.json()["mode"] == "local_merge"
    assert r_merge.json()["intoBranch"] == "develop"
    assert "hello {name}" in (repo / "app.py").read_text(encoding="utf-8")


def test_harness_streaming_chunks_async_worker_and_live_snapshots(monkeypatch, tmp_path):
    """方向 #3：ACP 流式分片回调、async run_worker 正确 await 以及实时快照透传。"""
    import asyncio

    from src.agents import harness_registry as hr
    from src.agents.backends.acp import AcpResult, AcpSession
    from src.agents.backends.execution import (
        ExecutionProgress,
        ExecutionRef,
        ExecutionSnapshot,
        ExecutionState,
        new_run_id,
        process_instance,
    )
    from src.agents.external_workers import WorkerRun

    # 1. AcpSession._on_update 实时触发 on_text_chunk
    chunks: list[str] = []
    sess = AcpSession(["gemini", "--experimental-acp"], cwd=str(tmp_path), on_text_chunk=chunks.append)
    sess._on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "你好，"}})
    sess._on_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "VortoOne！"}})
    assert chunks == ["你好，", "VortoOne！"]
    assert sess.result.text == "你好，VortoOne！"

    # 2. run_harness_turn 正确 await async def run_worker 并透传 execution_ref & on_snapshot
    snaps: list[str] = []
    ref = ExecutionRef("claude-code", process_instance("test"), new_run_id())

    async def fake_async_run_worker(worker, prompt, *, cwd, write=False, timeout=120, model="", execution_ref=None, on_snapshot=None):
        assert execution_ref == ref
        assert on_snapshot is not None
        on_snapshot(
            ExecutionSnapshot(
                ref,
                ExecutionState.RUNNING,
                1.0,
                progress=ExecutionProgress(summary="正在分析代码…"),
            )
        )
        return WorkerRun(worker=worker, final_text="async worker ok", exit_code=0, started=True)

    monkeypatch.setattr("src.agents.external_workers.run_worker", fake_async_run_worker)
    res_cli = asyncio.run(
        hr.run_harness_turn(
            "claude-code",
            "hello",
            execution_ref=ref,
            on_snapshot=lambda s: snaps.append(s.progress.summary),
        )
    )
    assert res_cli["ok"] is True
    assert res_cli["text"] == "async worker ok"
    assert snaps == ["正在分析代码…"]

    # 3. ACP harness 透传 on_text_chunk 与 on_snapshot
    acp_chunks: list[str] = []

    class StreamingFakeAcp:
        def __init__(self, argv, *, cwd, env, decide=None, execution_ref=None, on_snapshot=None, on_text_chunk=None):
            self._on_text_chunk = on_text_chunk

        async def run(self, prompt, *, timeout):
            if self._on_text_chunk is not None:
                self._on_text_chunk("part-1 ")
                self._on_text_chunk("part-2")
            return AcpResult(text="part-1 part-2")

    monkeypatch.setattr(hr, "worker_binary", lambda name: f"/usr/local/bin/{name}")
    monkeypatch.setattr(hr, "AcpSession", StreamingFakeAcp)
    res_acp = asyncio.run(hr.run_harness_turn("gemini-cli", "stream please", on_text_chunk=acp_chunks.append))
    assert res_acp["ok"] is True
    assert acp_chunks == ["part-1 ", "part-2"]


def test_main_harness_persistent_sessions_resume_recover_and_reset(monkeypatch, tmp_path):
    """主助理外部 Harness 原生持久会话复用（Claude Code --resume + 丢会话自动重建、Codex thread 续聊与重置 API）。"""
    import asyncio
    from fastapi.testclient import TestClient

    from src.agents import harness_registry as hr
    from src.agents.external_workers import WorkerRun
    from src.agents.harness_sessions import MainHarnessSessions
    from src.web import app_views
    from src.web.server import app

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "owner-sess-token")
    root = str(tmp_path)
    org_id = app_views.home_id(root)

    # 1. Claude Code：第 1 轮新建会话，第 2 轮自动 resume，第 3 轮模拟会话丢失自动重建重试
    claude_calls: list[tuple[str, bool]] = []
    fail_once = {"flag": False}

    async def fake_run_worker(worker, prompt, *, cwd, write=False, timeout=120, model="", system="", session=None, **_kw):
        assert session is not None
        sid, resumed = session
        claude_calls.append((sid, resumed))
        if fail_once["flag"] and resumed:
            fail_once["flag"] = False
            return WorkerRun(worker=worker, error="No conversation found for session", exit_code=1, started=True)
        return WorkerRun(worker=worker, final_text=f"claude reply (resumed={resumed})", exit_code=0, started=True, session_id=sid)

    monkeypatch.setattr("src.agents.external_workers.run_worker", fake_run_worker)

    r1 = asyncio.run(hr.run_harness_turn("claude-code", "第一轮", session_root=root, system="你是主助理"))
    assert r1["ok"] is True and r1["sessionReused"] is False
    r2 = asyncio.run(hr.run_harness_turn("claude-code", "第二轮", session_root=root, system="你是主助理"))
    assert r2["ok"] is True and r2["sessionReused"] is True
    assert claude_calls[0][0] == claude_calls[1][0]
    assert claude_calls[0][1] is False and claude_calls[1][1] is True

    # 模拟本地会话缓存丢失：自动重置并用新 UUID 重试成功
    fail_once["flag"] = True
    r3 = asyncio.run(hr.run_harness_turn("claude-code", "第三轮", session_root=root, system="你是主助理"))
    assert r3["ok"] is True and r3["sessionReused"] is False
    assert claude_calls[-1][0] != claude_calls[0][0]
    assert claude_calls[-1][1] is False

    # 2. Codex：第 1 轮记录返回的 thread_id，第 2 轮自动 resume_session_id
    codex_resumes: list[str | None] = []

    async def fake_run_personal_codex(prompt, cwd, *, write=False, system="", model="", timeout=120, persist_session=False, resume_session_id=None, **_kw):
        assert persist_session is True
        codex_resumes.append(resume_session_id)
        return WorkerRun(worker="codex", final_text="codex ok", exit_code=0, started=True, session_id="11111111-2222-3333-4444-555555555555")

    monkeypatch.setattr("src.agents.external_workers.run_personal_codex", fake_run_personal_codex)

    c1 = asyncio.run(hr.run_harness_turn("codex", "hi codex", session_root=root))
    assert c1["ok"] is True and c1["sessionReused"] is False
    c2 = asyncio.run(hr.run_harness_turn("codex", "next turn", session_root=root))
    assert c2["ok"] is True and c2["sessionReused"] is True
    assert codex_resumes == [None, "11111111-2222-3333-4444-555555555555"]

    # 3. Reset API 清空指定 Harness 会话
    summary = MainHarnessSessions(root).summary()
    assert summary["claude-code"]["active"] is True
    assert summary["codex"]["active"] is True

    client = TestClient(app)
    owner_h = {"Authorization": "Bearer owner-sess-token", "Origin": "http://testserver"}
    r_reset = client.post(
        f"/api/app/organizations/{org_id}/main-harness/reset",
        headers=owner_h,
        json={"harnessId": "codex"},
    )
    assert r_reset.status_code == 200, r_reset.text
    assert r_reset.json()["reset"] == ["codex"]
    assert "codex" not in r_reset.json()["mainHarnessSessions"]
    assert r_reset.json()["mainHarnessSessions"]["claude-code"]["active"] is True


def test_dual_harness_build_and_cross_review_pipeline(monkeypatch, tmp_path, isolated_personal_codex_git):
    """一键双引擎协作流（Build + Cross-Review）：隔离副本写代码 → 落交付分支 → 自动交叉审查 → 一键安全合入。"""
    from pathlib import Path
    import subprocess
    from fastapi.testclient import TestClient

    from src.agents import harness_registry as hr
    from src.agents import harness_review as hrev
    from src.agents import team_engines
    from src.agents.backends.acp import AcpResult
    from src.web import app_views
    from src.web.server import app

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "owner-dual-token")
    monkeypatch.setenv("VORTOONE_RESIDENT_PROJECTS", str(tmp_path / "resident_projects.json"))
    org_id = app_views.home_id(str(tmp_path))

    repo = tmp_path / "dual-repo"
    repo.mkdir()
    git = lambda *args: subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
    git("init", "-b", "main")
    git("config", "user.email", "test@vortoone.local")
    git("config", "user.name", "VortoOne Test")
    (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    git("add", "calc.py")
    git("commit", "-m", "initial")

    ready_codex = {
        "id": "codex",
        "name": "ChatGPT (Codex)",
        "vendor": "OpenAI / ChatGPT",
        "protocol": "cli",
        "status": "ready",
        "installed": True,
        "ready": True,
        "binaryPath": "/usr/local/bin/codex",
        "model": None,
        "capabilities": ["chat", "code"],
        "installUrl": "https://developers.openai.com/codex/cli/",
        "authCommand": "codex login",
        "summaryZh": "Codex",
        "summaryEn": "Codex",
    }
    ready_claude = {**ready_codex, "id": "claude-code", "name": "Claude Code", "vendor": "Anthropic"}
    ready_gemini = {**ready_codex, "id": "gemini-cli", "name": "Gemini CLI", "vendor": "Google", "protocol": "acp"}

    async def fake_inspect_harness(hid: str):
        return {"codex": dict(ready_codex), "claude-code": dict(ready_claude), "gemini-cli": dict(ready_gemini)}.get(hid)

    async def fake_run_developer(engine, model, prompt, *, timeout, child_id, workdir, check, **_kw):
        assert engine == "codex"
        assert callable(check)
        check()
        target_file = Path(workdir) / "calc.py"
        target_file.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
        return AcpResult(text="已为 add 函数补充类型标注。")

    async def fake_run_harness_turn(hid: str, prompt: str, *, model: str = "", timeout: float = 120.0, **_kw):
        assert hid == "claude-code"
        assert "+def add(a: int, b: int) -> int:" in prompt
        return {
            "harnessId": hid,
            "ok": True,
            "text": "1. 总体结论：推荐合入\n2. 类型标注准确无回归",
            "error": None,
            "model": None,
        }

    monkeypatch.setattr(hr, "inspect_harness", fake_inspect_harness)
    monkeypatch.setattr(team_engines, "run_developer", fake_run_developer)
    monkeypatch.setattr(hrev, "run_harness_turn", fake_run_harness_turn)

    client = TestClient(app)
    owner_h = {"Authorization": "Bearer owner-dual-token", "Origin": "http://testserver"}

    assert client.post(
        f"/api/app/organizations/{org_id}/projects",
        headers=owner_h,
        json={"name": "DualRepo", "repoRoot": str(repo)},
    ).status_code == 200

    # 只读引擎作为 builder 被拒绝（400）
    r_bad_builder = client.post(
        f"/api/app/organizations/{org_id}/projects/DualRepo/dual-pipeline",
        headers=owner_h,
        json={"task": "补充类型标注", "builderHarnessId": "gemini-cli", "reviewerHarnessId": "claude-code"},
    )
    assert r_bad_builder.status_code == 400

    # Codex 写代码 → Claude Code 自动交叉 Review
    r_pipe = client.post(
        f"/api/app/organizations/{org_id}/projects/DualRepo/dual-pipeline",
        headers=owner_h,
        json={
            "task": "给 calc.py 里的 add 函数补充类型标注",
            "builderHarnessId": "codex",
            "reviewerHarnessId": "claude-code",
            "focus": "检查签名兼容性",
        },
    )
    assert r_pipe.status_code == 200, r_pipe.text
    data = r_pipe.json()
    assert data["ok"] is True
    assert data["branch"].startswith("vorto/team-dual-")
    assert data["filesCount"] == 1
    assert data["reviewOk"] is True
    assert "推荐合入" in data["review"]
    # 主分支尚未被改动（隔离 worktree 保护）
    assert "-> int:" not in (repo / "calc.py").read_text(encoding="utf-8")

    # 没有远端：切到非默认分支后才能本地合入交付分支
    git("checkout", "-b", "develop")
    r_merge = client.post(
        f"/api/app/organizations/{org_id}/projects/DualRepo/merge",
        headers=owner_h,
        json={"branch": data["branch"]},
    )
    assert r_merge.status_code == 200, r_merge.text
    assert "-> int:" in (repo / "calc.py").read_text(encoding="utf-8")


def test_mobile_v2_reset_session_and_dual_pipeline_proxy(monkeypatch, tmp_path):
    """Mobile V2 代理路由：Owner 可重置主助手持久会话并发起双引擎协作流，非 Owner 被拒绝（403）。"""
    from fastapi.testclient import TestClient
    from src.web.routers import mobile_v2
    from src.web.server import app

    monkeypatch.chdir(tmp_path)
    calls: list[tuple[str, str, dict | None, float]] = []

    async def fake_proxy_app(request, session, method, app_path, *, params=None, json_body=None, timeout=20.0):
        calls.append((method, app_path, json_body, timeout))
        if app_path.endswith("/main-harness/reset"):
            return 200, {"ok": True, "reset": ["claude-code"], "mainHarnessSessions": {}}
        if app_path.endswith("/dual-pipeline"):
            return 200, {
                "ok": True,
                "project": "DualRepo",
                "branch": "vorto/team-dual-abc123-r1",
                "baseBranch": "main",
                "builderHarnessId": "codex",
                "reviewerHarnessId": "claude-code",
                "buildSummary": "done",
                "diff": "+pass",
                "diffStat": "1 file changed",
                "filesCount": 1,
                "truncated": False,
                "reviewOk": True,
                "review": "LGTM",
                "reviewError": None,
                "error": None,
            }
        return 404, {"error": "not_found"}

    monkeypatch.setattr(mobile_v2, "_proxy_app", fake_proxy_app)
    client = TestClient(app)

    # 非 Owner 拒绝 403
    monkeypatch.setattr(mobile_v2, "_authenticate", lambda _req: {"role": "member", "user_id": "m1"})
    assert client.post("/api/mobile/v2/main-harness/reset", json={"harnessId": "claude-code"}).status_code == 403
    assert client.post(
        "/api/mobile/v2/projects/DualRepo/dual-pipeline",
        json={"builderHarnessId": "codex", "reviewerHarnessId": "claude-code", "task": "test"},
    ).status_code == 403

    # Owner 放行并正确透传长超时
    monkeypatch.setattr(mobile_v2, "_authenticate", lambda _req: {"role": "owner", "user_id": "owner"})
    r_rst = client.post("/api/mobile/v2/main-harness/reset", json={"harnessId": "claude-code"})
    assert r_rst.status_code == 200, r_rst.text
    assert r_rst.json()["reset"] == ["claude-code"]

    r_pipe = client.post(
        "/api/mobile/v2/projects/DualRepo/dual-pipeline",
        json={"builderHarnessId": "codex", "reviewerHarnessId": "claude-code", "task": "补充类型标注", "focus": "回归"},
    )
    assert r_pipe.status_code == 200, r_pipe.text
    assert r_pipe.json()["branch"] == "vorto/team-dual-abc123-r1"
    assert calls[-1][0] == "POST"
    assert calls[-1][1].endswith("/projects/DualRepo/dual-pipeline")
    assert calls[-1][3] == 300.0


def test_smart_harness_routing_and_pipeline_run_history(monkeypatch, tmp_path, isolated_personal_codex_git):
    """智能路由策略（GET/PUT /harness-routing）+ 省略引擎自动路由 + 双引擎运行历史持久化与合入标记。"""
    from pathlib import Path
    import subprocess
    from fastapi.testclient import TestClient

    from src.agents import harness_registry as hr
    from src.agents import harness_review as hrev
    from src.agents import team_engines
    from src.agents.backends.acp import AcpResult
    from src.web import app_views
    from src.web.server import app

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "owner-route-token")
    monkeypatch.setenv("VORTOONE_RESIDENT_PROJECTS", str(tmp_path / "resident_projects.json"))
    org_id = app_views.home_id(str(tmp_path))

    repo = tmp_path / "route-repo"
    repo.mkdir()
    git = lambda *args: subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
    git("init", "-b", "main")
    git("config", "user.email", "test@vortoone.local")
    git("config", "user.name", "VortoOne Test")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    git("add", "app.py")
    git("commit", "-m", "init")

    ready_codex = {"id": "codex", "name": "ChatGPT (Codex)", "ready": True, "status": "ready"}
    ready_claude = {"id": "claude-code", "name": "Claude Code", "ready": True, "status": "ready"}

    async def fake_all():
        return {"harnesses": [dict(ready_codex), dict(ready_claude)]}

    async def fake_one(hid: str):
        return {"codex": dict(ready_codex), "claude-code": dict(ready_claude)}.get(hid)

    async def fake_dev(engine, model, prompt, *, timeout, child_id, workdir, check, **_kw):
        assert engine == "codex"
        check()
        (Path(workdir) / "app.py").write_text("x: int = 2\n", encoding="utf-8")
        return AcpResult(text="updated x")

    async def fake_turn(hid: str, prompt: str, *, model: str = "", timeout: float = 120.0, **_kw):
        assert hid == "claude-code"
        return {"harnessId": hid, "ok": True, "text": "LGTM", "error": None, "model": None}

    monkeypatch.setattr(hr, "inspect_all_harnesses", fake_all)
    monkeypatch.setattr(hr, "inspect_harness", fake_one)
    monkeypatch.setattr(team_engines, "run_developer", fake_dev)
    monkeypatch.setattr(hrev, "run_harness_turn", fake_turn)

    client = TestClient(app)
    owner_h = {"Authorization": "Bearer owner-route-token", "Origin": "http://testserver"}
    assert client.post(
        f"/api/app/organizations/{org_id}/projects",
        headers=owner_h,
        json={"name": "RouteRepo", "repoRoot": str(repo)},
    ).status_code == 200

    # 读取默认智能路由推荐（codex 编码 + claude-code 审查）
    r_get = client.get(f"/api/app/organizations/{org_id}/harness-routing", headers=owner_h)
    assert r_get.status_code == 200, r_get.text
    assert r_get.json()["buildHarness"] == "codex"
    assert r_get.json()["reviewHarness"] == "claude-code"

    # 更新路由策略
    r_put = client.put(
        f"/api/app/organizations/{org_id}/harness-routing",
        headers=owner_h,
        json={"enabled": True, "buildHarness": "codex", "reviewHarness": "claude-code"},
    )
    assert r_put.status_code == 200, r_put.text
    assert r_put.json()["enabled"] is True

    # 省略 builder/reviewer 启动双引擎协作流 → 自动按智能路由分配 codex + claude-code
    r_pipe = client.post(
        f"/api/app/organizations/{org_id}/projects/RouteRepo/dual-pipeline",
        headers=owner_h,
        json={"task": "update x to 2"},
    )
    assert r_pipe.status_code == 200, r_pipe.text
    pipe = r_pipe.json()
    assert pipe["ok"] is True
    assert pipe["runId"]
    assert pipe["stage"] == "done"
    assert pipe["builderHarnessId"] == "codex"
    assert pipe["reviewerHarnessId"] == "claude-code"

    # 查询历史记录：应持久化且处于 done 状态
    r_hist = client.get(f"/api/app/organizations/{org_id}/projects/RouteRepo/dual-pipelines", headers=owner_h)
    assert r_hist.status_code == 200, r_hist.text
    runs = r_hist.json()["runs"]
    assert len(runs) == 1
    assert runs[0]["id"] == pipe["runId"]
    assert runs[0]["stage"] == "done"
    assert runs[0]["merged"] is False

    # 合入后历史记录自动更新为 merged（没有远端，在非默认分支上本地合入）
    git("checkout", "-b", "develop")
    r_merge = client.post(
        f"/api/app/organizations/{org_id}/projects/RouteRepo/merge",
        headers=owner_h,
        json={"branch": pipe["branch"]},
    )
    assert r_merge.status_code == 200, r_merge.text
    r_hist2 = client.get(f"/api/app/organizations/{org_id}/projects/RouteRepo/dual-pipelines", headers=owner_h)
    assert r_hist2.json()["runs"][0]["merged"] is True
    assert r_hist2.json()["runs"][0]["stage"] == "merged"
    assert r_hist2.json()["runs"][0]["commitSha"] == r_merge.json()["commitSha"]


def test_owner_harness_quotas_and_permission_isolation(monkeypatch, tmp_path):
    """Owner 专属订阅额度看板：Codex 官方实时窗口 + Claude Code 流事件限流窗口 + 非 Owner 严格拒绝 403。"""
    import time
    from fastapi.testclient import TestClient

    from src.agents import harness_quotas as hq
    from src.agents import harness_registry as hr
    from src.agents import personal_codex_usage as pcu
    from src.web import app_views
    from src.web.routers import mobile_v2
    from src.web.server import app

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_API_TOKEN", "owner-quota-token")
    org_id = app_views.home_id(str(tmp_path))

    async def fake_all():
        return {
            "harnesses": [
                {"id": "codex", "name": "ChatGPT (Codex)", "vendor": "OpenAI / ChatGPT", "ready": True},
                {"id": "claude-code", "name": "Claude Code", "vendor": "Anthropic", "ready": True},
                {"id": "deepseek-harness", "name": "DeepSeek Harness", "vendor": "DeepSeek", "ready": True},
                {"id": "gemini-cli", "name": "Gemini CLI", "vendor": "Google", "ready": False},
            ]
        }

    future_ts = int(time.time()) + 7200
    monkeypatch.setattr(hr, "inspect_all_harnesses", fake_all)
    monkeypatch.setattr(hq, "_resolve_deepseek_api_key", lambda: "sk-test-deepseek")

    async def fake_ds_balance(api_key: str = ""):
        assert api_key == "sk-test-deepseek"
        return {
            "isAvailable": True,
            "entries": [
                {"currency": "CNY", "totalBalance": "42.50", "grantedBalance": "10.00", "toppedUpBalance": "32.50"}
            ],
        }

    monkeypatch.setattr(hq, "fetch_deepseek_balance", fake_ds_balance)
    monkeypatch.setattr(
        hq,
        "_resolve_api_provider_credentials",
        lambda: {
            "openrouter": ("sk-or-test", "openrouter.ai"),
            "moonshot": ("sk-ms-test", "api.moonshot.cn"),
        },
    )

    async def fake_provider_balance(provider_id: str, api_key: str, host: str):
        if provider_id == "openrouter":
            return {
                "isAvailable": True,
                "entries": [{"currency": "USD", "totalBalance": "0.40", "grantedBalance": "0.00", "toppedUpBalance": "0.40"}],
            }
        if provider_id == "moonshot":
            return {
                "isAvailable": True,
                "entries": [{"currency": "CNY", "totalBalance": "88.00", "grantedBalance": "0.00", "toppedUpBalance": "88.00"}],
            }
        return None

    monkeypatch.setattr(hq, "fetch_provider_balance", fake_provider_balance)
    monkeypatch.setattr(
        pcu,
        "personal_codex_usage",
        lambda: {
            "windows": [
                {"durationMinutes": 300, "remainingPercent": 78, "resetsAt": future_ts},
                {"durationMinutes": 10080, "remainingPercent": 64, "resetsAt": future_ts + 86400},
            ]
        },
    )

    # 模拟 Claude Code 记录一次带 rate_limit_info 的真实调用（已用 85% → 剩余 15% warning）
    hq.record_harness_usage(
        str(tmp_path),
        "claude-code",
        ok=True,
        usage={"input_tokens": 1200, "output_tokens": 350},
        cost_usd=0.012,
        rate_limit_info={"status": "allowed_warning", "rateLimitType": "five_hour", "utilization": 0.85, "resetsAt": future_ts},
    )

    client = TestClient(app)
    owner_h = {"Authorization": "Bearer owner-quota-token", "Origin": "http://testserver"}

    # 未认证/非 Owner 拒绝（401/403）
    assert client.get(f"/api/app/organizations/{org_id}/harnesses/quotas").status_code in (401, 403)
    monkeypatch.setattr(mobile_v2, "_authenticate", lambda _req: {"role": "member", "user_id": "m1"})
    assert client.get("/api/mobile/v2/harnesses/quotas", headers=owner_h).status_code == 403

    # Owner 读取成功，返回已关联/就绪的 codex + claude-code + deepseek-harness + openrouter + moonshot（不返回未就绪的 gemini-cli）
    r = client.get(f"/api/app/organizations/{org_id}/harnesses/quotas?refresh=1", headers=owner_h)
    assert r.status_code == 200, r.text
    payload = r.json()
    items = {item["harnessId"]: item for item in payload["items"]}
    assert set(items.keys()) == {"codex", "claude-code", "deepseek-harness", "openrouter", "moonshot"}

    assert items["openrouter"]["status"] == "warning"
    assert items["openrouter"]["balance"]["entries"][0]["totalBalance"] == "0.40"
    assert items["moonshot"]["status"] == "ok"
    assert items["moonshot"]["balance"]["entries"][0]["currency"] == "CNY"

    alerts = {a["harnessId"]: a for a in payload["alerts"]}
    assert set(alerts.keys()) == {"claude-code", "openrouter"}
    assert alerts["claude-code"]["severity"] == "warning"
    assert alerts["openrouter"]["severity"] == "warning"
    assert "0.40" in alerts["openrouter"]["messageZh"]

    # 模拟 claude-code 触发限流且已过刷新时间 → 自动解除限流并产出 recovered 恢复提醒
    hq.record_harness_usage(
        str(tmp_path),
        "claude-code",
        ok=False,
        rate_limited=True,
        rate_limit_info={"status": "rejected", "rateLimitType": "five_hour", "resetsAt": int(time.time()) + 60},
    )
    # 强行把 rateLimitedResetsAt 拨到过去模拟刷新时间到达
    store_path = tmp_path / ".vortoone" / "harness_quotas.json"
    import json
    raw_store = json.loads(store_path.read_text(encoding="utf-8"))
    raw_store["claude-code"]["rateLimitedResetsAt"] = int(time.time()) - 5
    raw_store["claude-code"]["windows"][0]["resetsAt"] = int(time.time()) - 5
    store_path.write_text(json.dumps(raw_store), encoding="utf-8")

    r_rec = client.get(f"/api/app/organizations/{org_id}/harnesses/quotas", headers=owner_h)
    assert r_rec.status_code == 200, r_rec.text
    rec_payload = r_rec.json()
    rec_items = {item["harnessId"]: item for item in rec_payload["items"]}
    assert rec_items["claude-code"]["status"] == "ok"
    assert any(ev["harnessId"] == "claude-code" for ev in rec_payload["recovered"])

    ds = items["deepseek-harness"]
    assert ds["source"] == "official_balance"
    assert ds["status"] == "ok"
    assert ds["balance"]["isAvailable"] is True
    assert ds["balance"]["entries"][0]["currency"] == "CNY"
    assert ds["balance"]["entries"][0]["totalBalance"] == "42.50"

    codex = items["codex"]
    assert codex["source"] == "official_live"
    assert codex["status"] == "ok"
    assert len(codex["windows"]) == 2
    assert codex["windows"][0]["remainingPercent"] == 78
    assert codex["windows"][0]["label"] == "5 小时窗口"

    claude = items["claude-code"]
    assert claude["source"] == "stream_observed"
    assert claude["status"] == "warning"
    assert claude["turnsToday"] == 1
    assert claude["inputTokensToday"] == 1200
    assert claude["windows"][0]["remainingPercent"] == 15.0
