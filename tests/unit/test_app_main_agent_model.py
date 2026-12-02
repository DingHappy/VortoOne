"""A bundled desktop owner can pin the main assistant independently of the default."""

import json

from fastapi.testclient import TestClient
import pytest

from src.memory import assistant_profile
from tests.unit.test_member_agents import home  # noqa: F401  - pytest fixture


@pytest.fixture
def local_models(home, tmp_path, monkeypatch):
    local_base = "http://127.0.0.1:11434/v1"
    secondary_base = "https://secondary.example/v1"
    settings = {
        "version": 1,
        "default_id": "primary",
        "additional": [
            {"id": "secondary", "base_url": secondary_base, "model": "same", "api_key": "fixture-secondary"},
        ],
    }
    profile = tmp_path / "model.env"
    profile.write_text(
        "# VortoOne model profiles: " + json.dumps(settings) + "\n"
        f'OPENAI_API_BASE="{local_base}"\nDEFAULT_MODEL="same"\nOPENAI_API_KEY=""\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("VORTOONE_BUNDLED_DESKTOP", "1")
    monkeypatch.setenv("VORTOONE_DESKTOP_MODEL_SETTINGS_FILE", str(profile))
    monkeypatch.setenv("OPENAI_API_BASE", local_base)
    monkeypatch.setenv("DEFAULT_MODEL", "same")
    monkeypatch.delenv("OPENAI_CUSTOM_HEADERS", raising=False)
    monkeypatch.setenv("VORTOONE_TURN_DIGEST", "0")
    monkeypatch.setenv("VORTOONE_WEB_MCP", "0")
    catalog = home["owner"].get("/api/app/models").json()
    primary = catalog["defaultModel"]
    secondary, = [row["id"] for row in catalog["models"] if row["id"] != primary]
    return primary, secondary, local_base, secondary_base


def test_main_model_pin_keeps_profile_and_requires_the_owner(home, local_models, monkeypatch):
    primary, secondary, _, _ = local_models
    owner, root = home["owner"], home["root"]
    route = f"{home['base']}/agents/{home['main']['id']}"
    assistant_profile.save_profile(root, name="小 V")

    anonymous = TestClient(home["app"])
    assert anonymous.patch(route, json={"model": secondary}).status_code in {401, 403}
    assert owner.patch(route, json={"model": "unknown-model"}).status_code == 422
    look = {"color": "teal", "eyes": "sleepy", "accessory": "flower"}
    saved = owner.patch(route, json={"model": secondary, "appearance": look})
    assert saved.status_code == 200
    assert saved.json()["model"] == secondary
    assert saved.json()["appearance"] == look
    assert owner.get(route).json()["model"] == secondary
    brain = owner.get(route + "/brain").json()
    assert (brain["model"], brain["effectiveModel"], brain["canEdit"]) == (secondary, secondary, True)
    assert brain["options"][0]["defaultModel"] == primary
    assert {model["value"] for model in brain["options"][0]["models"]} == {primary, secondary}

    assistant_profile.save_profile(root, name="小 V 的新名字")
    assert assistant_profile.model_override(root) == secondary
    assert assistant_profile.load_profile(root)["name"] == "小 V 的新名字"
    assert owner.get("/api/app/models").json()["defaultModel"] == primary

    monkeypatch.delenv("VORTOONE_BUNDLED_DESKTOP")
    assert owner.get(route).json()["model"] == ""
    assert owner.get(route).json()["appearance"] == look
    assert owner.patch(route, json={"model": secondary}).status_code == 404
    monkeypatch.setenv("VORTOONE_BUNDLED_DESKTOP", "1")
    assert owner.patch(route, json={"model": "auto"}).json()["model"] == ""
    assert owner.get(route).json()["appearance"] == look
    brain = owner.get(route + "/brain").json()
    assert (brain["model"], brain["effectiveModel"]) == (None, primary)
    assert assistant_profile.load_profile(root)["name"] == "小 V 的新名字"


async def test_open_main_chat_routes_saved_pin_then_returns_to_desktop_default(home, local_models, monkeypatch):
    from src.agents.main_agent import MainAgent
    from src.llm.providers import LOCAL_MODEL_PLACEHOLDER
    from src.web.routers import realtime
    from tests.unit.test_web_agent import _FakeWS, _cleanup, _drain, _inject_session

    primary, secondary, local_base, secondary_base = local_models
    owner = home["owner"]
    route = f"{home['base']}/agents/{home['main']['id']}"
    targets = []

    async def record_turn(agent, _text, *, emit, **_kwargs):
        client = agent._client()
        client._prepare_request()
        config = client.config
        targets.append((config.base_url, config.api_key, config.model))
        emit("已收到")

    monkeypatch.setattr(MainAgent, "run_turn", record_turn)
    agent = realtime._new_agent()
    ws = _FakeWS(sid="owner")
    _inject_session(ws, agent)
    try:
        assert owner.patch(route, json={"model": secondary}).status_code == 200
        for rid, model in (("main-pinned", "auto"), ("main-override", primary), ("main-pinned-again", None)):
            await realtime.handle_agent_message(ws, {"type": "agent", "text": "测试", "rid": rid, "model": model})
            await _drain(ws)
        with monkeypatch.context() as missing_endpoint:
            missing_endpoint.delenv("VORTOONE_DESKTOP_MODEL_SETTINGS_FILE")
            brain = owner.get(route + "/brain").json()
            assert brain["effectiveModel"] is None and brain["options"][0]["available"] is False
            await realtime.handle_agent_message(ws, {"type": "agent", "text": "测试", "rid": "main-stale"})
            await _drain(ws)
            assert len(targets) == 3
            assert any(event.get("type") == "agent_error" and event.get("rid") == "main-stale" for event in ws.sent)
        assert owner.patch(route, json={"model": "auto"}).status_code == 200
        await realtime.handle_agent_message(ws, {"type": "agent", "text": "测试", "rid": "main-cleared"})
        await _drain(ws)
        assert targets == [
            (secondary_base, "fixture-secondary", "same"),
            (local_base, LOCAL_MODEL_PLACEHOLDER, "same"),
            (secondary_base, "fixture-secondary", "same"),
            (local_base, LOCAL_MODEL_PLACEHOLDER, "same"),
        ]
    finally:
        _cleanup(ws)
        await agent._client().close()
