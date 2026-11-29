import asyncio
import json

import httpx
import openai
import pytest

from src.agents.agent_loop import MainAgent
from src.llm import desktop_models, endpoints
from src.llm.client import LLMClient
from src.llm.providers import chat_target
from src.sandbox.policy import child_env
from src.web import app_credentials
from tests.unit.test_member_agents import _join, home  # noqa: F401 - pytest fixture

_FILE_ENV = "VORTOONE_DESKTOP_MODEL_SETTINGS_FILE"
_MIMO = "https://mimo.example/v1"
_KEY = 'synthetic-mimo-key-$-quote"-slash\\'
_PRO = {"id": "pro-id", "base_url": _MIMO, "model": "mimo-v2.6-pro", "api_key": _KEY}
_FLASH = {**_PRO, "id": "flash-id", "model": "mimo-v2.6-flash"}
_OTHER = {**_FLASH, "id": "other-id", "base_url": "https://other.example/v1", "api_key": "synthetic-second-key"}


def _native_settings(path, primary, *additional):
    def quoted(value):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$") + '"'

    metadata = {"version": 1, "default_id": primary["id"], "additional": additional}
    path.write_text(f"# VortoOne model profiles: {json.dumps(metadata, ensure_ascii=False)}\n"
                    f'OPENAI_API_BASE={quoted(primary["base_url"])}\n'
                    f'OPENAI_API_KEY={quoted(primary["api_key"])}\n'
                    f'DEFAULT_MODEL={quoted(primary["model"])}\n', encoding="utf-8")
    return str(path)


def test_catalog_reuses_saved_services_without_exposing_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv(_FILE_ENV, _native_settings(tmp_path / "model.env", _PRO, _FLASH, _OTHER))
    assert app_credentials.models(str(tmp_path)) == {"models": [], "defaultModel": ""}
    monkeypatch.setenv("VORTOONE_BUNDLED_DESKTOP", "1")
    catalog = app_credentials.models(str(tmp_path))
    entries = catalog["models"]
    assert [entry["source"] for entry in entries] == ["desktop"] * 3
    assert [entry["label"] for entry in entries] == ["mimo-v2.6-pro", "mimo-v2.6-flash", "mimo-v2.6-flash"]
    assert [entry["endpoint"]["name"] for entry in entries] == ["mimo.example", "mimo.example", "other.example"]
    assert catalog["defaultModel"] == desktop_models.assigned("auto") == entries[0]["id"]
    assert len({entry["id"] for entry in entries}) == 3
    assert all(entry["available"] and entry["unpriced"] for entry in entries)
    assert _KEY not in str(catalog) and _OTHER["api_key"] not in str(catalog)
    assert _FILE_ENV not in child_env()
    assert not app_credentials._path(str(tmp_path)).exists()
    assert [chat_target(entry["id"])[0].api_key for entry in entries] == [_KEY, _KEY, _OTHER["api_key"]]


def test_specialist_can_save_a_desktop_choice_or_return_to_auto(home, tmp_path, monkeypatch):
    monkeypatch.setenv("VORTOONE_BUNDLED_DESKTOP", "1")
    monkeypatch.setenv(_FILE_ENV, _native_settings(tmp_path / "model.env", _PRO, _FLASH))
    owner = home["owner"]
    models = owner.get("/api/app/models").json()
    flash = models["models"][1]["id"]
    url = f"{home['base']}/agents/{home['agent']['id']}"
    saved = owner.patch(url, json={"model": flash})
    assert saved.status_code == 200 and saved.json()["model"] == flash
    assert owner.get(url).json()["model"] == flash
    assert _join(home).get("/api/app/models").json() == {"models": [], "defaultModel": ""}

    automatic = owner.patch(url, json={"model": "auto"})
    assert automatic.status_code == 200 and automatic.json()["model"] == ""
    assert desktop_models.assigned(automatic.json()["model"]) == models["defaultModel"]


async def test_models_route_each_agent_and_expired_choice_sends_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("VORTOONE_BUNDLED_DESKTOP", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-unrelated-default")
    monkeypatch.setenv("OPENAI_API_BASE", "https://unrelated.example/v1")
    monkeypatch.setenv("DEFAULT_MODEL", "unrelated-default")
    monkeypatch.setenv(_FILE_ENV, _native_settings(tmp_path / "model.env", _PRO, _FLASH, _OTHER))
    pro, flash, other = [row["id"] for row in app_credentials.models(str(tmp_path))["models"]]
    calls = []
    sdk = openai.AsyncOpenAI

    def reply(request):
        model = json.loads(request.content)["model"]
        calls.append((request.url.host, request.headers.get("Authorization"), model))
        return httpx.Response(200, json={
            "id": "fixture", "created": 1, "model": model, "object": "chat.completion",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
        })

    def mocked_sdk(**kwargs):
        kwargs["http_client"] = httpx.AsyncClient(transport=httpx.MockTransport(reply))
        return sdk(**kwargs)

    monkeypatch.setattr(openai, "AsyncOpenAI", mocked_sdk)
    monkeypatch.chdir(tmp_path)
    clients = [LLMClient() for _ in range(3)]
    automatic, specialist, second_service = [
        MainAgent([], llm=client, auto_recall=False, env_context=False) for client in clients
    ]
    prompt = [{"role": "user", "content": "synthetic probe"}]
    try:
        automatic.set_model(desktop_models.assigned(""))
        specialist.set_model(flash)
        second_service.set_model(other)
        await asyncio.gather(*(client.chat(prompt) for client in clients))
        assert sorted(calls) == sorted([
            ("mimo.example", f"Bearer {_KEY}", _PRO["model"]),
            ("mimo.example", f"Bearer {_KEY}", _FLASH["model"]),
            ("other.example", f'Bearer {_OTHER["api_key"]}', _OTHER["model"]),
        ])

        monkeypatch.setenv(_FILE_ENV, _native_settings(tmp_path / "changed.env", _FLASH, _PRO, _OTHER))
        assert desktop_models.assigned("auto") == flash
        assert desktop_models.assigned(pro) == pro
        automatic.set_model(desktop_models.assigned("auto"))
        await clients[0].chat(prompt)
        assert calls[-1] == ("mimo.example", f"Bearer {_KEY}", _FLASH["model"])

        monkeypatch.setenv(_FILE_ENV, _native_settings(tmp_path / "removed.env", _PRO, _OTHER))
        specialist.set_model(flash)
        size = len(calls)
        with pytest.raises(endpoints.EndpointUnavailable):
            await clients[1].chat(prompt)
        assert len(calls) == size
    finally:
        await asyncio.gather(*(client.close() for client in clients))
