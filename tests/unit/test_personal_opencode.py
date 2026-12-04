import json
from pathlib import Path

import pytest

from src.agents import personal_opencode
from src.agents.backends.acp import AcpError


_NATIVE_ID = "ses_292ddfa78ffeefWY8ois"


@pytest.mark.parametrize("discovery", ["shared", "opencode_home"])
async def test_status_matches_user_install_and_saved_model_configuration(tmp_path, monkeypatch, discovery):
    home = tmp_path / "home"
    binary = home / (".local/bin/opencode" if discovery == "shared" else ".opencode/bin/opencode")
    binary.parent.mkdir(parents=True)
    binary.touch(mode=0o700)
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(personal_opencode.sys, "platform", "darwin")
    monkeypatch.setattr(personal_opencode, "worker_home", lambda: None)
    monkeypatch.setattr(personal_opencode, "worker_binary", lambda _worker: str(binary) if discovery == "shared" else None)
    monkeypatch.setattr(personal_opencode, "_BINARIES", ())
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    assert personal_opencode._binary() == binary
    assert personal_opencode.personal_opencode_status() == "unconfigured"
    folder = tmp_path / "config" / "opencode"
    folder.mkdir(parents=True)
    config = folder / "opencode.json"
    config.write_text("{", encoding="utf-8")
    assert personal_opencode.personal_opencode_status() == "unconfigured"
    refused = await personal_opencode.run_personal_opencode("hello", str(tmp_path))
    assert refused.failure_code == "unconfigured" and not refused.started
    config.write_text('{"model": "fixture/model"}', encoding="utf-8")
    assert personal_opencode.personal_opencode_status() == "ready"


def test_chat_profile_uses_native_identity_and_excludes_tools(tmp_path, monkeypatch):
    source = tmp_path / "source"
    native = source / "opencode"
    native.mkdir(parents=True)
    (native / "opencode.json").write_text(
        json.dumps({
            "model": "custom/model",
            "provider": {"custom": {"options": {"baseURL": "https://test.invalid", "apiKey": "{file:provider.key}"}}},
            "mcp": {"test": {"type": "local", "command": ["do-not-start"]}},
            "permission": {"*": "allow"},
        }),
        encoding="utf-8",
    )
    (native / "opencode.jsonc").write_text(
        '{"provider":{"custom":{"name":"Provider #1", /* valid JSONC */}}, // valid JSONC\n}',
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(source))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("VORTOONE_RELAY_TOKEN", "only-for-vortoone")
    monkeypatch.setenv("OPENCODE_CONFIG", "/unrelated/config.json")

    env = personal_opencode._chat_env(str(tmp_path / "isolated"), Path("/opt/homebrew/bin/opencode"))

    assert env["XDG_DATA_HOME"] == str(tmp_path / "data")
    assert env["XDG_CONFIG_HOME"] == str(tmp_path / "isolated")
    assert env["OPENCODE_PERMISSION"] == '{"*":"deny"}'
    assert "VORTOONE_RELAY_TOKEN" not in env
    assert "OPENCODE_CONFIG" not in env
    assert json.loads(env["OPENCODE_CONFIG_CONTENT"]) == {
        "model": "custom/model",
        "provider": {"custom": {
            "name": "Provider #1",
            "options": {"baseURL": "https://test.invalid", "apiKey": f"{{file:{native / 'provider.key'}}}"},
        }},
    }


@pytest.mark.parametrize(
    ("base", "selected", "models", "expected"),
    [
        ("https://token-plan-cn.xiaomimimo.com/v1", "mimo-v2.5-pro", {}, "mimo-v2.6-pro"),
        ("https://proxy.invalid/v1", "mimo-v2.5-pro", {}, "mimo-v2.5-pro"),
        ("http://token-plan-cn.xiaomimimo.com/v1", "mimo-v2.5-pro", {}, "mimo-v2.5-pro"),
        ("https://token-plan-cn.xiaomimimo.com/v1", "mimo-v2.6-pro",
         {"mimo-v2.6-pro": {"name": "My configured model"}}, "mimo-v2.6-pro"),
    ],
)
def test_only_official_legacy_mimo_profile_is_upgraded(tmp_path, monkeypatch, base, selected, models, expected):
    source = tmp_path / "config" / "opencode"
    source.mkdir(parents=True)
    config = source / "opencode.json"
    original = json.dumps({
        "model": f"xiaomi/{selected}",
        "provider": {
            "xiaomi": {"options": {"baseURL": base, "apiKey": "configured-key"},
                       "models": {"mimo-v2.5-pro": {"name": "old"}, **models}},
            "other": {"models": {"example": {"name": "Unrelated model"}}},
        },
    })
    config.write_text(original, encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(source.parent))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    env = personal_opencode._chat_env(str(tmp_path / "isolated"), Path("/opt/homebrew/bin/opencode"))

    runtime = json.loads(env["OPENCODE_CONFIG_CONTENT"])
    xiaomi = runtime["provider"]["xiaomi"]
    assert xiaomi["options"] == {"baseURL": base, "apiKey": "configured-key"}
    assert ("mimo-v2.6-pro" in xiaomi["models"]) == (expected == "mimo-v2.6-pro")
    if models:
        assert xiaomi["models"][expected] == models[expected]
    assert runtime["provider"]["other"] == json.loads(original)["provider"]["other"]
    assert personal_opencode._preferred_models(env) == [f"xiaomi/{expected}"]
    assert config.read_text(encoding="utf-8") == original


async def test_opencode_prompt_is_bound_before_send_and_resume_never_creates(tmp_path, monkeypatch):
    requests = []
    bound_ids = []
    available = "profile/recent"
    state = tmp_path / "opencode"
    state.mkdir()
    (state / "model.json").write_text(
        json.dumps({"recent": [{"providerID": "profile", "modelID": "recent"}]}), encoding="utf-8",
    )
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))

    def model_option(current):
        return {"configOptions": [{"id": "model", "currentValue": current, "options": [
            {"value": "opencode/big-pickle"}, {"value": available},
        ]}]}

    async def request(self, method, params):
        requests.append((method, params))
        if method == "initialize":
            assert params["clientCapabilities"] == {
                "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False,
            }
            return {"protocolVersion": 1}
        if method == "session/new":
            return {"sessionId": _NATIVE_ID, **model_option("opencode/big-pickle")}
        if method == "session/resume":
            assert params == {"sessionId": _NATIVE_ID, "cwd": str(tmp_path.resolve()), "mcpServers": []}
            return {"configOptions": []}
        if method == "session/set_config_option":
            assert bound_ids == [_NATIVE_ID]
            if params["value"] == "stale/default":
                raise AcpError("unknown model")
            assert params == {"sessionId": _NATIVE_ID, "configId": "model", "value": available}
            return model_option(available)
        assert method == "session/prompt"
        assert bound_ids == [_NATIVE_ID]
        assert params["sessionId"] == _NATIVE_ID
        self.result.text = "same native chat"
        return {"stopReason": "end_turn"}

    async def noop(_self):
        pass

    monkeypatch.setattr(personal_opencode, "personal_opencode_status", lambda: "ready")
    monkeypatch.setattr(personal_opencode, "_binary", lambda: Path("/opt/homebrew/bin/opencode"))
    monkeypatch.setattr(personal_opencode, "_read_model_profile", lambda: {"model": "stale/default"})
    monkeypatch.setattr(personal_opencode._OpenCodeSession, "_start", noop)
    monkeypatch.setattr(personal_opencode._OpenCodeSession, "_close", noop)
    monkeypatch.setattr(personal_opencode._OpenCodeSession, "_request", request)

    for native_id, expected in [(None, "session/new"), (_NATIVE_ID, "session/resume")]:
        requests.clear()
        bound_ids.clear()
        result = await personal_opencode.run_personal_opencode(
            "hello", str(tmp_path), resume_session_id=native_id, on_session=bound_ids.append,
        )
        assert result.session_id == _NATIVE_ID
        assert result.final_text == "same native chat"
        model_requests = ["session/set_config_option"] if native_id is None else ["session/set_config_option"] * 2
        assert [method for method, _ in requests] == ["initialize", expected, *model_requests, "session/prompt"]

    (state / "model.json").unlink()
    requests.clear()
    result = await personal_opencode.run_personal_opencode("hello", str(tmp_path))
    assert result.failure_code == "model_unavailable"
    assert [method for method, _ in requests] == ["initialize", "session/new"]

    async def cannot_resume(self, method, params):
        if method == "session/resume":
            raise AcpError("provider error contains secret credentials")
        assert method == "initialize"
        return await request(self, method, params)

    monkeypatch.setattr(personal_opencode._OpenCodeSession, "_request", cannot_resume)
    bound_ids.clear()
    result = await personal_opencode.run_personal_opencode(
        "hello", str(tmp_path), resume_session_id=_NATIVE_ID, on_session=bound_ids.append,
    )
    assert bound_ids == []
    assert result.failure_code == "resume_failed"
    assert "secret credentials" not in result.error
