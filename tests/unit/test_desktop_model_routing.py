import asyncio
import json
import os

import httpx
import openai
import pytest
from fastapi import FastAPI

from src.agents.agent_loop import MainAgent
from src.llm import client as llm_client, desktop_models, endpoints
from src.llm.client import LLMClient
from src.llm.providers import chat_target
from src.sandbox.policy import child_env
from src.web import app_credentials
from src.web.routers import ops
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
    headers = primary.get("custom_headers")
    extra = f"OPENAI_CUSTOM_HEADERS={quoted(headers)}\n" if headers is not None else ""
    path.write_text(f"# VortoOne model profiles: {json.dumps(metadata, ensure_ascii=False)}\n"
                    f'OPENAI_API_BASE={quoted(primary["base_url"])}\n'
                    f'OPENAI_API_KEY={quoted(primary["api_key"])}\n'
                    f'DEFAULT_MODEL={quoted(primary["model"])}\n' + extra, encoding="utf-8")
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


async def test_native_refresh_switches_new_requests_without_interrupting_an_active_turn(tmp_path, monkeypatch):
    path = tmp_path / "model.env"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_BUNDLED_DESKTOP", "1")
    monkeypatch.setenv("VORTOONE_API_TOKEN", "fixture-native-owner")
    monkeypatch.setenv(_FILE_ENV, _native_settings(path, _PRO, _OTHER))
    monkeypatch.setattr(desktop_models, "_refreshed", None)
    monkeypatch.setattr(app_credentials, "_SERVER_ENV", None)
    monkeypatch.setattr(endpoints, "_generation", 0)
    monkeypatch.setattr(endpoints, "_replaced", {})
    for name, value in zip(app_credentials._DEFAULT_KEYS, (_MIMO, _KEY, _PRO["model"], "fixture: keep")):
        monkeypatch.setenv(name, value)

    old_id = desktop_models.default_id()
    client = LLMClient()
    old_endpoint, model = chat_target(old_id)
    client.use_endpoint(old_endpoint.base_url, old_endpoint.api_key)
    client.config.model = model
    sdk = openai.AsyncOpenAI
    entered = asyncio.Event()
    finish = asyncio.Event()
    calls = []

    async def reply(request):
        model = json.loads(request.content)["model"]
        calls.append((request.url.host, request.headers["Authorization"], model))
        if request.url.host == "mimo.example":
            entered.set()
            await finish.wait()
        return httpx.Response(200, json={
            "id": "fixture", "created": 1, "model": model, "object": "chat.completion",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
        })

    def mocked_sdk(**kwargs):
        kwargs["http_client"] = httpx.AsyncClient(transport=httpx.MockTransport(reply))
        return sdk(**kwargs)

    monkeypatch.setattr(openai, "AsyncOpenAI", mocked_sdk)
    app = FastAPI()
    app.include_router(ops.router)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 43120))
    prompt = [{"role": "user", "content": "fixture"}]
    following = LLMClient()
    running = asyncio.create_task(client.chat(prompt))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        _native_settings(path, _OTHER, _PRO)
        url = "/api/desktop/model-settings/refresh"
        auth = {"Authorization": "Bearer fixture-native-owner"}
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:42001") as browser:
            assert (await browser.post(url)).status_code == 403
            assert (await browser.post(url, headers={**auth, "Origin": "http://127.0.0.1:42001"})).status_code == 403
            assert desktop_models.default_id() == old_id
            assert (await browser.post(url, headers=auth)).status_code == 204
            updated_id = desktop_models.default_id()
            assert updated_id != old_id
            assert not running.done()
            assert (await following.chat(prompt))["content"] == "ok"
            assert calls[-1] == ("other.example", f'Bearer {_OTHER["api_key"]}', _OTHER["model"])
            assert "OPENAI_CUSTOM_HEADERS" not in os.environ
            path.write_text("# unreadable fixture\n", encoding="utf-8")
            assert (await browser.post(url, headers=auth)).status_code == 409
            assert desktop_models.default_id() == updated_id
        finish.set()
        assert (await running)["content"] == "ok"
        assert calls[0] == ("mimo.example", f"Bearer {_KEY}", _PRO["model"])
    finally:
        finish.set()
        await asyncio.gather(running, return_exceptions=True)
        await asyncio.gather(client.close(), following.close())


@pytest.fixture
def live_model_file(tmp_path, monkeypatch):
    path = tmp_path / "model.env"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VORTOONE_BUNDLED_DESKTOP", "1")
    monkeypatch.setenv("VORTOONE_API_TOKEN", "fixture-native-owner")
    monkeypatch.setenv(_FILE_ENV, _native_settings(path, _PRO, _FLASH, _OTHER))
    monkeypatch.setattr(desktop_models, "_refreshed", None)
    monkeypatch.setattr(app_credentials, "_SERVER_ENV", None)
    monkeypatch.setattr(endpoints, "_generation", 0)
    monkeypatch.setattr(endpoints, "_replaced", {})
    for name, value in zip(app_credentials._DEFAULT_KEYS, (_MIMO, _KEY, _PRO["model"], "")):
        monkeypatch.setenv(name, value)
    return path


def _success(model):
    return httpx.Response(200, json={
        "id": "fixture", "created": 1, "model": model, "object": "chat.completion",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
    })


class _PausedAnswer(httpx.AsyncByteStream):
    def __init__(self, transport, finish):
        self.transport = transport
        self.finish = finish

    async def __aiter__(self):
        def event(text):
            chunk = {"id": "fixture", "created": 1, "model": _PRO["model"], "object": "chat.completion.chunk",
                     "choices": [{"index": 0, "delta": {"content": text}}]}
            return f"data: {json.dumps(chunk)}\n\n".encode()

        yield event("first")
        await self.finish.wait()
        if self.transport.is_closed:
            raise httpx.ReadError("The SDK transport dropped the active response")
        yield event("last")
        yield b"data: [DONE]\n\n"


@pytest.mark.parametrize("method", ["stream", "stream_chat", "raw"])
async def test_same_client_refresh_drains_active_stream_and_attributes_each_endpoint(live_model_file, monkeypatch, method):
    original = openai.AsyncOpenAI
    finish = asyncio.Event()
    transports = []
    accounted = []

    def sdk(**kwargs):
        async def reply(request):
            payload = json.loads(request.content)
            if payload["stream"]:
                return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                      stream=_PausedAnswer(transport, finish))
            assert request.url.host == "other.example" and payload["model"] == _OTHER["model"]
            return _success(payload["model"])

        transport = httpx.AsyncClient(transport=httpx.MockTransport(reply))
        transports.append(transport)
        return original(**{**kwargs, "http_client": transport})

    monkeypatch.setattr(openai, "AsyncOpenAI", sdk)
    monkeypatch.setattr(llm_client, "_account", lambda *_, model, config: accounted.append((model, config.base_url)))
    client = LLMClient()
    prompt = [{"role": "user", "content": "fixture"}]
    portions = []
    entered = asyncio.Event()

    def receive(text):
        portions.append(text)
        entered.set()

    async def consume():
        if method == "stream_chat":
            await client.stream_chat(prompt, on_content=receive)
        elif method == "raw":
            async with (await client.chat(prompt, stream=True))["stream"] as stream:
                async for chunk in stream:
                    receive(chunk.choices[0].delta.content)
        else:
            stream = client.stream(prompt)
            try:
                async for piece in stream:
                    receive(piece)
            finally:
                await stream.aclose()

    running = asyncio.create_task(consume())
    try:
        await asyncio.wait_for(entered.wait(), 3)
        assert portions == ["first"]
        _native_settings(live_model_file, _OTHER, _PRO)
        app_credentials.apply(os.getcwd(), refresh_desktop=True)
        assert (await client.chat(prompt))["content"] == "ok"
        assert not transports[0].is_closed
        finish.set()
        await running
        assert portions == ["first", "last"]
        assert transports[0].is_closed
        expected = [(_OTHER["model"], _OTHER["base_url"])]
        if method != "raw":
            expected.append((_PRO["model"], _PRO["base_url"]))
        assert accounted == expected
    finally:
        finish.set()
        await asyncio.gather(running, return_exceptions=True)
        await client.close()


async def test_header_only_refresh_and_explicit_profiles_keep_headers_with_their_origin(live_model_file, monkeypatch):
    original = openai.AsyncOpenAI
    received = []
    no_redirect = []
    b_headers = "X-B-Token: service-b"
    second = {**_OTHER, "custom_headers": b_headers}

    def reply(request):
        received.append((request.url.host, request.headers.get("x-a-token"), request.headers.get("x-b-token"),
                         request.headers.get("Authorization")))
        return _success(json.loads(request.content)["model"])

    def sdk(**kwargs):
        no_redirect.append(not kwargs["http_client"].follow_redirects)
        return original(**{**kwargs, "http_client": httpx.AsyncClient(transport=httpx.MockTransport(reply))})

    monkeypatch.setattr(openai, "AsyncOpenAI", sdk)
    _native_settings(live_model_file, {**_PRO, "custom_headers": "X-A-Token: before"}, second)
    app_credentials.apply(os.getcwd(), refresh_desktop=True)
    first_client = LLMClient()
    other_client = LLMClient()
    agent = MainAgent([], llm=other_client, auto_recall=False, env_context=False)
    prompt = [{"role": "user", "content": "fixture"}]
    try:
        await first_client.chat(prompt)
        _native_settings(live_model_file, {**_PRO, "custom_headers": "x-A-Token: after\nAuthorization: Bearer scoped-a"}, second)
        app_credentials.apply(os.getcwd(), refresh_desktop=True)
        await first_client.chat(prompt)
        other = desktop_models.saved()[1][1]
        agent.set_model(other.choice)
        await other_client.chat(prompt)
        assert received == [
            ("mimo.example", "before", None, f"Bearer {_KEY}"),
            ("mimo.example", "after", None, "Bearer scoped-a"),
            ("other.example", None, "service-b", f'Bearer {_OTHER["api_key"]}'),
        ]
        assert no_redirect == [True, True, True]
    finally:
        await asyncio.gather(first_client.close(), other_client.close())


@pytest.mark.parametrize("same_service_still_available", [False, True])
async def test_removed_desktop_profile_blocks_a_client_that_already_selected_it(
    live_model_file, monkeypatch, same_service_still_available,
):
    received = []
    original = openai.AsyncOpenAI

    def reply(request):
        received.append(request.url.host)
        return _success(json.loads(request.content)["model"])

    def sdk(**kwargs):
        return original(**{**kwargs, "http_client": httpx.AsyncClient(transport=httpx.MockTransport(reply))})

    monkeypatch.setattr(openai, "AsyncOpenAI", sdk)
    client = LLMClient()
    agent = MainAgent([], llm=client, auto_recall=False, env_context=False)
    selected = desktop_models.saved()[1][-1].choice
    prompt = [{"role": "user", "content": "fixture"}]
    try:
        agent.set_model(selected)
        await client.chat(prompt)
        kept = ({**_OTHER, "id": "separate-profile"},) if same_service_still_available else ()
        _native_settings(live_model_file, _PRO, *kept)
        app_credentials.apply(os.getcwd(), refresh_desktop=True)
        with pytest.raises(endpoints.EndpointUnavailable):
            await client.chat(prompt)
        assert received == ["other.example"]
    finally:
        await client.close()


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
