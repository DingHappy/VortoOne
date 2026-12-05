from src.gateway.workspace_scope import (
    GENERAL,
    PROJECT,
    SCRATCH,
    current_workspace_scope,
    http_workspace_requirement,
    normalize_workspace_scope,
    workspace_scope_snapshot,
)


def test_scope_normalization_fails_closed_to_project():
    assert normalize_workspace_scope(" general ") == GENERAL
    assert normalize_workspace_scope("scratch") == SCRATCH
    assert normalize_workspace_scope("not-a-scope") == PROJECT


def test_current_scope_is_explicit_but_keeps_cli_compatibility(monkeypatch):
    monkeypatch.delenv("VORTOONE_WORKSPACE_SCOPE", raising=False)
    assert current_workspace_scope() == PROJECT
    monkeypatch.setenv("VORTOONE_WORKSPACE_SCOPE", "general")
    assert current_workspace_scope() == GENERAL


def test_general_snapshot_does_not_expose_managed_directory(monkeypatch):
    monkeypatch.setenv("VORTOONE_WORKSPACE_SCOPE", "general")
    snapshot = workspace_scope_snapshot("/private/app-data/general")
    assert snapshot == {
        "scope": GENERAL,
        "workdir": None,
        "has_workspace": False,
        "is_project": False,
    }


def test_general_http_surface_cannot_bypass_agent_tool_boundary():
    assert http_workspace_requirement("/api/artifacts", GENERAL) is None
    assert http_workspace_requirement("/api/agent/sessions", GENERAL) is None
    assert http_workspace_requirement("/api/agent/activity", GENERAL) is None   # 助理模式动态（真机曾 409）
    assert http_workspace_requirement("/api/agent/activity/chat/turn", GENERAL) is None
    # 常驻助理持有 Telegram：同机服务转发通知、查桥状态都走这里（真机 2026-10-11 曾被挡成 workspace_required）
    assert http_workspace_requirement("/api/im/notify", GENERAL) is None
    assert http_workspace_requirement("/api/im/status", GENERAL) is None
    assert http_workspace_requirement("/api/runtime-inbox", GENERAL) is None
    assert http_workspace_requirement("/api/git/review", GENERAL) == PROJECT
    assert http_workspace_requirement("/api/repo-memory", GENERAL) == PROJECT
    assert http_workspace_requirement("/api/extensions/inspect", GENERAL) == PROJECT
    assert http_workspace_requirement("/api/runs", GENERAL) == SCRATCH
    assert http_workspace_requirement("/api/terminals", GENERAL) == SCRATCH
    assert http_workspace_requirement("/api/tasks", GENERAL) == SCRATCH
    assert http_workspace_requirement("/api/runs", SCRATCH) is None
    assert http_workspace_requirement("/api/git/review", PROJECT) is None


def test_general_allows_only_schedule_card_cron_endpoints():
    """助理「定时」页在常驻助理（General）上启停作业、看执行历史（真机曾 409）；其余 cron 面仍要工作区。"""
    assert http_workspace_requirement("/api/cron/morning-brief/enabled", GENERAL) is None
    assert http_workspace_requirement("/api/cron/morning-brief/history", GENERAL) is None
    assert http_workspace_requirement("/api/cron/morning-brief/run", GENERAL) == SCRATCH
    assert http_workspace_requirement("/api/cron", GENERAL) == SCRATCH
    assert http_workspace_requirement("/api/cron/a/b/history", GENERAL) == SCRATCH
    assert http_workspace_requirement("/api/cron/x/history/extra", GENERAL) == SCRATCH


def test_general_allows_only_exact_native_model_writes():
    for operation in ("probe", "refresh"):
        path = f"/api/desktop/model-settings/{operation}"
        assert http_workspace_requirement(path, GENERAL, method="POST") is None
        assert http_workspace_requirement(path, GENERAL, method="GET") == SCRATCH
        assert http_workspace_requirement(path, GENERAL, method="PATCH") == SCRATCH
        assert http_workspace_requirement(f"{path}/extra", GENERAL, method="POST") == SCRATCH
    assert http_workspace_requirement("/api/desktop/model-settings", GENERAL, method="POST") == SCRATCH


def test_general_native_model_writes_still_require_local_shell_owner(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from src.web.server import app

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_WORKSPACE_SCOPE", GENERAL)
    monkeypatch.setenv("VORTOONE_BUNDLED_DESKTOP", "1")
    monkeypatch.setenv("VORTOONE_DESKTOP_MODEL_SETTINGS_FILE", str(tmp_path / "model.env"))
    monkeypatch.setenv("VORTOONE_API_TOKEN", "fixture-native-owner")
    url = "http://127.0.0.1:9381"
    client = TestClient(app, base_url=url, client=("127.0.0.1", 8012))
    bearer = {"Authorization": "Bearer fixture-native-owner"}
    for operation in ("probe", "refresh"):
        path = f"/api/desktop/model-settings/{operation}"
        assert client.post(path, headers={**bearer, "Origin": url}).status_code == 403
        wrong_method = client.get(path, headers=bearer)
        assert wrong_method.status_code == 409
        assert wrong_method.json()["error"]["code"] == "workspace_required"
