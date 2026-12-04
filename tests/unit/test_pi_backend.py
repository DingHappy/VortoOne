import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from src.agents.backends import pi


@pytest.fixture
def local_pi(tmp_path, monkeypatch):
    binary = tmp_path / "pi-cli"
    binary.touch(mode=0o700)
    profile = tmp_path / "agent"
    profile.mkdir()
    (profile / "settings.json").write_text(json.dumps({
        "defaultProvider": "custom", "defaultModel": "test-model", "packages": ["fixture-plugin"],
    }))
    (profile / "models.json").write_text(json.dumps({
        "providers": {
            "custom": {"baseUrl": "http://127.0.0.1:12345/v1", "api": "openai-completions",
                       "apiKey": "fixture-key", "models": [{"id": "test-model"}, {"id": "unused"}]},
            "other": {"baseUrl": "https://example.invalid", "apiKey": "other-key"},
        },
    }))
    (profile / "auth.json").write_text(json.dumps({"other": {"type": "api_key", "key": "other-key"}}))
    monkeypatch.setattr(pi.sys, "platform", "darwin")
    monkeypatch.setattr(pi, "worker_binary", lambda _: str(binary))
    monkeypatch.setattr(pi, "worker_home", lambda: None)
    monkeypatch.setattr(pi, "resolve_sandbox", lambda **_: SimpleNamespace(isolated=True, backend="seatbelt"))
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(profile))
    return profile


async def test_pi_reuses_only_the_selected_model_and_blocks_stale_approval(local_pi, tmp_path):
    assert await pi.personal_pi_status() == {"status": "ready", "model": "test-model"}
    status, profile = pi._read_profile()
    assert status == "ready"
    config = pi._save_profile(tmp_path, profile)
    models = json.loads((config / "models.json").read_text())
    assert list(models["providers"]) == ["custom"]
    assert models["providers"]["custom"]["models"] == [{"id": "test-model"}]
    assert not (config / "auth.json").exists()
    assert "packages" not in json.loads((config / "settings.json").read_text())
    assert (config / "models.json").stat().st_mode & 0o777 == 0o600

    binding = await pi.personal_pi_binding()
    (local_pi / "auth.json").write_text(json.dumps({"custom": {"type": "api_key", "key": "changed-key"}}))
    assert "已变化" in (await pi.run_personal_pi("Test", credential_binding=binding)).error


async def test_pi_does_not_reuse_a_credential_that_runs_a_command(local_pi):
    (local_pi / "auth.json").write_text(json.dumps({"custom": {"type": "api_key", "key": "!secret-command"}}))
    assert await pi.personal_pi_status() == {"status": "pi_config_unsupported"}
    assert await pi.personal_pi_binding() is None


@pytest.mark.parametrize("missing", ["api_key", "model"])
async def test_pi_not_ready_when_saved_credential_or_selected_model_is_missing(local_pi, missing):
    path = local_pi / "models.json"
    settings = json.loads(path.read_text())
    custom = settings["providers"]["custom"]
    if missing == "api_key":
        del custom["apiKey"]
        (local_pi / "auth.json").write_text(json.dumps({"custom": {"type": "api_key"}}))
    else:
        custom["models"] = [{"id": "other-model"}]
    path.write_text(json.dumps(settings))
    assert await pi.personal_pi_status() == {"status": "pi_config_missing"}
    assert await pi.personal_pi_binding() is None


async def test_pi_uses_an_active_oauth_session_without_copying_its_refresh_token(local_pi, tmp_path):
    credentials = local_pi / "auth.json"
    credentials.write_text(json.dumps({"custom": {"type": "oauth", "access": "fixture-access",
                                                   "refresh": "fixture-refresh", "expires": (time.time() + 300) * 1000}}))
    _, profile = pi._read_profile()
    config = pi._save_profile(tmp_path, profile)
    saved = json.loads((config / "auth.json").read_text())["custom"]
    assert saved["access"] == "fixture-access" and saved["refresh"] == ""
    assert json.loads(credentials.read_text())["custom"]["refresh"] == "fixture-refresh"


@pytest.mark.parametrize("model, completed", [("test-model", True), ("wrong-model", False)])
async def test_pi_requires_the_configured_model_and_a_complete_reply(local_pi, model, completed):
    _, profile = pi._read_profile()
    records = [
        {"type": "response", "id": "get_state", "success": True,
         "data": {"model": {"provider": "custom", "id": model, "baseUrl": "http://127.0.0.1:12345/v1"}}},
        {"type": "response", "id": "prompt", "success": True, "data": {"disposition": "started"}},
        {"type": "message_end", "message": {"role": "assistant", "stopReason": "stop",
                                          "content": [{"type": "text", "text": "PI OK"}]}},
        {"type": "agent_settled", "aborted": False},
    ]
    stream = asyncio.StreamReader()
    stream.feed_data(b"".join(json.dumps(record).encode() + b"\n" for record in records))
    stream.feed_eof()
    requests = []

    async def drain():
        pass

    process = SimpleNamespace(
        stdin=SimpleNamespace(write=lambda data: requests.append(json.loads(data)), drain=drain),
        stdout=stream,
    )
    result = await pi._text_turn(process, profile, "Test")
    assert (result.stop_reason == "end_turn" and result.text == "PI OK") is completed
    assert [record["type"] for record in requests] == (["get_state", "prompt"] if completed else ["get_state"])
