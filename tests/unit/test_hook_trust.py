"""Project hook trust is user-owned, explicit, reloadable, and non-executing by default."""
from __future__ import annotations

import json



def _repo(tmp_path):
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    (root / ".vortoone").mkdir()
    (root / ".vortoone" / "hooks.yaml").write_text(
        "hooks:\n"
        "  - name: format\n"
        "    type: command\n"
        "    event_types: [post_tool_use]\n"
        "    matcher: write_file|edit_file\n"
        "    command: ruff format .\n"
        "  - name: notify\n"
        "    type: http\n"
        "    event_types: [agent_end]\n"
        "    url: https://hooks.example.test/done?token=secret\n",
        encoding="utf-8",
    )
    return root


def test_project_cannot_commit_its_own_hook_trust(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    store = tmp_path / "user-owned" / "trusted.json"
    monkeypatch.setenv("VORTOONE_HOOK_TRUST_STORE", str(store))
    from src.hooks.trust import hook_config_status, is_project_trusted, set_project_trusted

    assert not is_project_trusted(str(root))
    preview = hook_config_status(str(root))
    assert preview["configured"] and not preview["active"] and len(preview["hooks"]) == 2
    assert "token=secret" not in json.dumps(preview)  # URL query credentials never reach Desktop review UI
    assert preview["hooks"][0]["capabilities"] == [
        "emit_annotation", "observe_event", "run_command",
    ]
    assert preview["hooks"][1]["capabilities"] == [
        "emit_annotation", "observe_event", "send_http",
    ]
    assert set_project_trusted(str(root), True)
    assert is_project_trusted(str(root)) and store.is_file()
    assert not (root / ".vortoone" / "trusted-folders.json").exists()
    assert set_project_trusted(str(root), False)
    assert not is_project_trusted(str(root))


def test_agent_session_loads_project_hooks_only_after_trust(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    monkeypatch.setenv("VORTOONE_HOOK_TRUST_STORE", str(tmp_path / "trust.json"))
    from src.gateway.agent_session import load_project_hook_system
    from src.hooks.trust import set_project_trusted

    assert load_project_hook_system(str(root)) is None
    preview = load_project_hook_system(str(root), require_trust=False)
    assert preview is not None and preview.registry.get("format") is not None
    assert set_project_trusted(str(root), True)
    active = load_project_hook_system(str(root))
    assert active is not None and active.registry.get("notify") is not None


def test_broken_hook_config_disables_hooks_loudly(tmp_path, monkeypatch, caplog):
    """钩子含信任门：加载失败可以降级成"本会话不启用"，但不许静默——否则没人知道安全钩子没生效。"""
    root = _repo(tmp_path)
    monkeypatch.setenv("VORTOONE_HOOK_TRUST_STORE", str(tmp_path / "trust.json"))
    from src.gateway.agent_session import load_project_hook_system
    from src.hooks.trust import set_project_trusted

    assert set_project_trusted(str(root), True)

    def broken(*_args, **_kwargs):
        raise ValueError("bad hooks.yaml")

    monkeypatch.setattr("src.hooks.HookSystem", broken)
    with caplog.at_level("WARNING", logger="src.gateway.agent_session"):
        assert load_project_hook_system(str(root)) is None
    assert "Hook 配置加载失败" in caplog.text and "bad hooks.yaml" in caplog.text


def test_hook_preview_normalizes_single_event_and_invalid_timeout(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    monkeypatch.setenv("VORTOONE_HOOK_TRUST_STORE", str(tmp_path / "trust.json"))
    (root / ".vortoone" / "hooks.yaml").write_text(
        "hooks:\n  - name: one\n    event_types: post_tool_use\n"
        "    command: true\n    timeout: not-a-number\n",
        encoding="utf-8",
    )
    from src.hooks.trust import hook_config_status

    preview = hook_config_status(str(root))
    assert preview["error"] == ""
    assert preview["hooks"][0]["events"] == ["post_tool_use"]
    assert preview["hooks"][0]["timeout"] == 5


