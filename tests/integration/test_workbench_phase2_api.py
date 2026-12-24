"""ADR-043 Phase 2 集成测试：策略配置、审计日志、企业 Work Pull 与暂存包 Push HTTP 接口。"""

from __future__ import annotations

import pytest
from pathlib import Path
import subprocess

from fastapi.testclient import TestClient

from src.web import server as web_server
from src.workflow.board.store import Board


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@vorto.local"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Vorto Test"], cwd=repo, check=True)
    (repo / "app.py").write_text("print('v1')\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


@pytest.mark.usefixtures("isolated_personal_codex_git")
def test_workbench_phase2_http_policy_pull_and_push_flow(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("src.sandbox.policy.shell_enabled", lambda: True)
    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)

    # 预先写入一条企业看板任务
    board = Board(str(tmp_path))
    issue = board.create(
        {"type": "person", "id": "owner"},
        {"title": "Implement Phase 2 Bridge", "description": "Pull and push verified bundle"},
        audience={"mode": "everyone", "userIds": [], "channelId": None},
    )

    app = web_server.app
    if hasattr(app.state, "workbench_services"):
        app.state.workbench_services.clear()

    client = TestClient(app)

    # 1. 读取并更新企业治理策略
    pol = client.get("/api/workbench/policy")
    assert pol.status_code == 200
    assert pol.json()["canEdit"] is True
    policy_doc = pol.json()["policy"]
    policy_doc["models"]["mode"] = "enterprise_or_byos"
    policy_doc["models"]["allowedProviders"] = ["corp-gateway"]
    upd = client.put("/api/workbench/policy", json={"policy": policy_doc, "orgId": "local"})
    assert upd.status_code == 200
    assert upd.json()["policy"]["revision"] == 1
    assert upd.json()["policy"]["models"]["mode"] == "enterprise_or_byos"

    # 2. 列出可认领的企业工作并一键 Pull
    work_res = client.get("/api/workbench/enterprise/work?orgId=local")
    assert work_res.status_code == 200
    assert len(work_res.json()["items"]) == 1
    assert work_res.json()["items"][0]["id"] == issue["id"]

    pull_res = client.post(
        "/api/workbench/enterprise/pull",
        json={"workId": issue["id"], "orgId": "local"},
    )
    assert pull_res.status_code == 201
    desk_id = pull_res.json()["desk"]["id"]

    links_res = client.get(f"/api/workbench/desks/{desk_id}/links")
    assert links_res.status_code == 200
    assert len(links_res.json()["links"]) == 1
    assert links_res.json()["links"][0]["resource_id"] == issue["id"]

    # 3. 修改代码 -> 生成验证通过的暂存包 -> 列出暂存包 -> Push 交付卡到企业 Work
    (tmp_path / "app.py").write_text("print('v2')\n", encoding="utf-8")
    stage_res = client.post(
        f"/api/workbench/desks/{desk_id}/staging",
        json={"summary": "Upgraded print to v2", "verifyCommand": "echo OK_V2"},
    )
    assert stage_res.status_code == 200
    bundle_id = stage_res.json()["bundle"]["id"]

    list_stage = client.get(f"/api/workbench/desks/{desk_id}/staging")
    assert list_stage.status_code == 200
    assert len(list_stage.json()["bundles"]) == 1

    push_res = client.post(
        f"/api/workbench/desks/{desk_id}/staging/{bundle_id}/push",
        json={"moveToReview": True},
    )
    assert push_res.status_code == 200
    assert push_res.json()["bundle"]["push_state"] == "pushed_enterprise"
    assert push_res.json()["movedToReview"] is True

    # 4. 审计日志包含策略更新、Pull 与 Push
    audit_res = client.get("/api/workbench/audit?limit=10")
    assert audit_res.status_code == 200
    actions = {item["action"] for item in audit_res.json()["items"]}
    assert {"policy_updated", "enterprise_pull", "enterprise_push"}.issubset(actions)
