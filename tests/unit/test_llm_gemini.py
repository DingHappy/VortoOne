"""Offline tests for Gemini signatures at the OpenAI SDK transport boundary."""
import json
from copy import deepcopy

import httpx
import httpx2
import openai
import pytest

from src.agents.agent_loop import MainAgent
from src.agents.tool import Tool
from src.llm.client import LLMClient, LLMConfig, is_gemini_openai_base
from src.web.app_credentials import check_desktop_model, check_model

_GEMINI = "https://generativelanguage.googleapis.com/v1beta/openai/"
_SIGNATURE = "AA+/B=opaque"
_TOOLS = [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]


def _call(call_id, name, arguments, **metadata):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
        **metadata,
    }


def _completion(*, tool_calls):
    return {
        "id": "sample", "created": 0, "object": "chat.completion", "model": "gemini-example",
        "choices": [{"index": 0, "finish_reason": "tool_calls",
                     "message": {"role": "assistant", "content": None, "tool_calls": tool_calls}}],
    }


def _stream(*batches):
    events = [
        {"id": "sample", "created": 0, "object": "chat.completion.chunk", "model": "gemini-example",
         "choices": [{"index": 0, "delta": {"tool_calls": batch}}]}
        for batch in batches
    ]
    body = "".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n"
    return httpx2.Response(200, content=body, headers={"Content-Type": "text/event-stream"})


def _client(base_url, response):
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return response

    sdk = openai.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(respond))
    client = LLMClient(LLMConfig(base_url=base_url, api_key="fixture", model="gemini-example"))
    client._client = openai.AsyncOpenAI(base_url=base_url, api_key="fixture", http_client=sdk)
    return client, requests


@pytest.mark.parametrize("base_url, expected", [
    (_GEMINI, True),
    (_GEMINI.rstrip("/"), True),
    ("https://generativelanguage.googleapis.com:443/v1beta/openai/", True),
    ("http://generativelanguage.googleapis.com/v1beta/openai/", False),
    ("https://generativelanguage.googleapis.com.evil.invalid/v1beta/openai/", False),
    ("https://generativelanguage.googleapis.com@elsewhere.invalid/v1beta/openai/", False),
    ("https://user@generativelanguage.googleapis.com/v1beta/openai/", False),
    ("https://generativelanguage.googleapis.com/v1beta/openai/bad", False),
    (_GEMINI + "?other=1", False),
    ("https://[invalid/v1beta/openai/", False),
])
def test_only_the_documented_google_endpoint_receives_signatures(base_url, expected):
    assert is_gemini_openai_base(base_url) is expected


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("base_url", [_GEMINI, "https://another-provider.invalid/v1/"])
async def test_gemini_signature_survives_sdk_only_on_google_endpoint(stream, base_url):
    direct = base_url == _GEMINI
    metadata = {"google": {"thought_signature": _SIGNATURE, "other": True}, "other_provider": {"keep": 1}}
    calls = [_call("first", "lookup", "{}", extra_content=metadata),
             _call("second", "lookup", '{"other":true}')]
    messages = [
        {"role": "assistant", "content": None, "tool_calls": calls},
        {"role": "tool", "tool_call_id": "first", "content": "done"},
        {"role": "tool", "tool_call_id": "second", "content": "done"},
    ]
    original = deepcopy(messages)
    if stream:
        response = _stream([dict(call, index=i) for i, call in enumerate(calls)])
    else:
        response = httpx2.Response(200, json=_completion(tool_calls=calls))
    client, requests = _client(base_url, response)
    try:
        send = client.stream_chat if stream else client.chat
        result = await send(messages, tools=_TOOLS)
    finally:
        await client.close()

    [request] = requests
    returned_first, returned_second = result["tool_calls"]
    assert returned_first == {
        "id": "first", "name": "lookup", "arguments": "{}",
        **({"thought_signature": _SIGNATURE} if direct else {}),
    }
    assert returned_second == {"id": "second", "name": "lookup", "arguments": '{"other":true}'}
    outgoing = request["messages"][0]["tool_calls"][0]["extra_content"]
    assert outgoing == (metadata if direct else {"google": {"other": True}, "other_provider": {"keep": 1}})
    assert messages == original


async def test_gemini_stream_without_indices_associates_signature_and_arguments_by_id():
    response = _stream(
        [_call("first", "lookup", '{"value":'), _call("second", "lookup", "{}")],
        [{"id": "first", "function": {"arguments": "1}"},
          "extra_content": {"google": {"thought_signature": _SIGNATURE}}}],
    )
    client, _ = _client(_GEMINI, response)
    try:
        result = await client.stream_chat([{"role": "user", "content": "核对"}], tools=_TOOLS)
    finally:
        await client.close()
    assert result["tool_calls"] == [
        {"id": "first", "name": "lookup", "arguments": '{"value":1}', "thought_signature": _SIGNATURE},
        {"id": "second", "name": "lookup", "arguments": "{}"},
    ]


async def test_gemini_rejects_parallel_stream_delta_without_identity():
    response = _stream(
        [_call("first", "lookup", "{}"), _call("second", "lookup", "{}")],
        [{"extra_content": {"google": {"thought_signature": _SIGNATURE}}}],
    )
    client, _ = _client(_GEMINI, response)
    try:
        with pytest.raises(ValueError, match="缺少可确认的索引"):
            await client.stream_chat([{"role": "user", "content": "核对"}], tools=_TOOLS)
    finally:
        await client.close()


async def test_gemini_rejects_the_same_call_id_on_two_stream_indices():
    response = _stream(
        [_call("first", "lookup", "{}", index=0)],
        [_call("first", "lookup", "{}", index=1)],
    )
    client, _ = _client(_GEMINI, response)
    try:
        with pytest.raises(ValueError, match="调用标识对应了不同索引"):
            await client.stream_chat([{"role": "user", "content": "核对"}], tools=_TOOLS)
    finally:
        await client.close()


async def test_gemini_agent_submits_tool_receipt_with_original_signature():
    signature = {"google": {"thought_signature": _SIGNATURE}}
    original = _call("google-lookup", "lookup", '{"value":1}', extra_content=signature)
    requests = []

    def respond(request):
        assert request.url.path == "/v1beta/openai/chat/completions"
        assert request.headers["authorization"] == "Bearer fixture"
        body = json.loads(request.content)
        requests.append(body)
        response = _completion(tool_calls=[original])
        if len(requests) == 2:
            call_message = next(message for message in body["messages"] if message.get("tool_calls"))
            [call] = call_message["tool_calls"]
            assert call["id"] == original["id"] and call["extra_content"] == signature
            [result] = [message for message in body["messages"] if message["role"] == "tool"]
            assert result["tool_call_id"] == original["id"] and result["content"] == "value=1"
            response["choices"][0].update(finish_reason="stop", message={
                "role": "assistant", "content": "The lookup returned 1.",
            })
        return httpx2.Response(200, json=response)

    async def lookup(args):
        return f"value={args['value']}"

    sdk = openai.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(respond))
    client = LLMClient(LLMConfig(base_url=_GEMINI, api_key="fixture", model="gemini-example"))
    client._client = openai.AsyncOpenAI(base_url=_GEMINI, api_key="fixture", http_client=sdk)
    try:
        agent = MainAgent([Tool("lookup", "Look up a value", {"value": "Value"}, lookup, operation_kind="read")],
                          llm=client, native=True, env_context=False)
        assert await agent.run_turn("Look up value 1.") == "The lookup returned 1."
    finally:
        await client.close()
    assert len(requests) == 2
    assert _SIGNATURE not in json.dumps(agent.history)


async def test_gemini_configuration_probes_leave_room_for_thinking(monkeypatch):
    budgets = []

    def respond(request):
        body = json.loads(request.content)
        budgets.append(body["max_tokens"])
        assert request.url.path == "/v1beta/openai/chat/completions"
        assert request.headers["authorization"] == "Bearer fixture"
        message = {"content": "OK"}
        if body.get("tools"):
            message["tool_calls"] = [_call("probe", "report_ready", '{"ready":true}')]
        return httpx.Response(200, json={"choices": [{"message": message}]})

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **options: client(
        transport=httpx.MockTransport(respond), **options,
    ))
    base = _GEMINI.rstrip("/")
    assert await check_desktop_model(base, "fixture", "gemini-example") is None
    assert (await check_model(base, "fixture", "gemini-example"))["check"] == "ok"
    assert budgets == [2048, 2048]
