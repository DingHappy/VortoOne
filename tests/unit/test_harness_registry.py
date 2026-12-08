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
        json={"prompt": "hello gemini"},
    )
    assert r_gemini.status_code == 200, r_gemini.text
    assert r_gemini.json()["ok"] is True
    assert "[acp] ok: hello gemini" in r_gemini.json()["text"]
