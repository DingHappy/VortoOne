"""LLM 用量观测 + 客户端韧性（src/llm/client.py）单元测试。"""

import asyncio
from datetime import date
from types import SimpleNamespace

import pytest

from src.llm import usage_ledger
from src.llm.client import (LLMClient, LLMConfig, _account, add_usage, estimate_tokens,
                            get_usage, reset_usage)


def test_estimate_tokens_cjk_vs_ascii():
    assert estimate_tokens("") == 0
    assert estimate_tokens("你好世界") == 4              # CJK ~1 token/字
    assert estimate_tokens("hello world " * 4) == 12      # ASCII ~1 token/4 字符
    assert estimate_tokens("a") == 1                      # 非空至少 1


def test_usage_scope_isolation():
    """按会话隔离用量：两个 scope 各记各的，互不串扰；未绑定则回退进程全局。"""
    import contextvars

    from src.llm.client import add_usage, bind_usage, get_usage, new_usage, reset_usage

    reset_usage()                                    # 清全局（当前上下文未绑定 → 操作全局）
    s1, s2 = new_usage(), new_usage()

    def _in_scope(scope, pt, ct):
        def _f():
            bind_usage(scope)
            add_usage(pt, ct)
            return get_usage()
        return contextvars.copy_context().run(_f)    # 每个"会话"在独立 context 里，绑定不外泄

    r1 = _in_scope(s1, 100, 50)
    r2 = _in_scope(s2, 7, 3)
    assert r1["prompt_tokens"] == 100 and r1["calls"] == 1
    assert r2["prompt_tokens"] == 7 and r2["calls"] == 1        # 第二会话不含第一会话的量
    assert s1["total_tokens"] == 150 and s2["total_tokens"] == 10
    assert get_usage()["prompt_tokens"] == 0                    # 全局未被两会话污染


def test_estimate_tokens_covers_wide_scripts():
    # 旧版只覆盖基本汉字；扩展区/假名/谚文此前被当 ASCII 低估，现应 ~1 token/字
    assert estimate_tokens("こんにちは") == 5            # 平假名 5 字
    assert estimate_tokens("안녕하세요") == 5            # 谚文 5 字
    assert estimate_tokens("𠀀𠀁𠀂") == 3               # CJK 扩展 B（星平面）3 字


def test_add_get_reset_usage():
    reset_usage()
    add_usage(100, 50)
    add_usage(10, 5, cached_tokens=80)         # 第二次命中 80 输入缓存
    assert get_usage() == {"calls": 2, "prompt_tokens": 110, "completion_tokens": 55,
                           "total_tokens": 165, "cached_tokens": 80, "by_model": {}}
    reset_usage()
    assert get_usage() == {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                           "total_tokens": 0, "cached_tokens": 0, "by_model": {}}


def test_usage_by_model_buckets():
    """按模型分桶：同名累计、不同模型各记各的；reset 一并清空；get_usage 返回拷贝不泄内部态。"""
    reset_usage()
    add_usage(100, 50, model="mimo-v2.5")
    add_usage(10, 5, cached_tokens=80, model="mimo-v2.5")
    add_usage(7, 3, model="gpt-4o")
    u = get_usage()
    assert u["by_model"]["mimo-v2.5"] == {"calls": 2, "prompt_tokens": 110,
                                          "completion_tokens": 55, "cached_tokens": 80}
    assert u["by_model"]["gpt-4o"] == {"calls": 1, "prompt_tokens": 7,
                                       "completion_tokens": 3, "cached_tokens": 0}
    u["by_model"]["gpt-4o"]["calls"] = 999                     # 改返回值不得影响内部累计
    assert get_usage()["by_model"]["gpt-4o"]["calls"] == 1
    reset_usage()
    assert get_usage()["by_model"] == {}


def test_account_passes_model_dimension():
    reset_usage()
    _account([{"content": "x"}], "y",
             {"prompt_tokens": 100, "completion_tokens": 5,
              "prompt_tokens_details": {"cached_tokens": 64}}, model="mimo-v2.5")
    u = get_usage()
    assert u["by_model"]["mimo-v2.5"]["cached_tokens"] == 64
    assert u["by_model"]["mimo-v2.5"]["prompt_tokens"] == 100


def test_account_extracts_cached_tokens():
    from src.llm.client import _extract_cached_tokens
    reset_usage()
    # OpenAI 形状：usage.prompt_tokens_details.cached_tokens
    _account([{"content": "x"}], "y", {"prompt_tokens": 100, "completion_tokens": 5,
                                       "prompt_tokens_details": {"cached_tokens": 64}})
    assert get_usage()["cached_tokens"] == 64
    # DeepSeek 形状：prompt_cache_hit_tokens
    assert _extract_cached_tokens({"prompt_cache_hit_tokens": 42}) == 42
    assert _extract_cached_tokens({"prompt_tokens": 10}) == 0        # 没缓存字段 → 0
    assert _extract_cached_tokens(None) == 0


@pytest.mark.parametrize("usage", [
    {"input_tokens": 30, "output_tokens": 5,
     "cache_read_input_tokens": 20, "cache_creation_input_tokens": 50},
    {"prompt_tokens": 100, "completion_tokens": 5,
     "input_tokens": 30, "output_tokens": 5,
     "cache_read_input_tokens": 20, "cache_creation_input_tokens": 50},
    SimpleNamespace(prompt_tokens=100, completion_tokens=5,
                    prompt_tokens_details=SimpleNamespace(cached_tokens=20, cache_creation_tokens=50)),
])
def test_account_keeps_cache_reads_and_writes_within_total_prompt(usage):
    with usage_ledger.usage_source("cache-accounting"):
        _account([], "", usage, model="test-model")
        _account([], "", {"prompt_tokens": 100, "completion_tokens": 5}, model="test-model")

    bucket = usage_ledger.day_usage(date.today(), strict=True)["cache-accounting"]
    expected = {"calls": 2, "prompt": 200, "completion": 10, "cached": 20, "cache_write": 50}
    assert bucket == {**expected, "models": {"test-model": expected}}


def test_account_prefers_exact_usage():
    reset_usage()
    _account([{"content": "嗨"}], "回复内容", {"prompt_tokens": 7, "completion_tokens": 3})
    u = get_usage()
    assert u["total_tokens"] == 10 and u["calls"] == 1     # 用了 API 精确值


def test_account_estimates_when_no_usage():
    reset_usage()
    _account([{"content": "你好世界"}], "你好", None)        # 估算：prompt=4, completion=2
    u = get_usage()
    assert u["prompt_tokens"] == 4 and u["completion_tokens"] == 2 and u["calls"] == 1


# ---- 客户端韧性：可调重试 + aiohttp 降级路径的退避重试 ----

def test_max_retries_from_env(monkeypatch):
    from src.llm.client import LLMConfig, _int_env
    monkeypatch.setenv("OPENAI_MAX_RETRIES", "7")
    assert LLMConfig().max_retries == 7
    monkeypatch.setenv("OPENAI_MAX_RETRIES", "garbage")
    assert LLMConfig().max_retries == 0                        # 坏值 → 交互默认不静默重发
    monkeypatch.delenv("OPENAI_MAX_RETRIES")
    assert LLMConfig().max_retries == 0                        # 缺省 → 默认 0
    assert _int_env("DEFINITELY_UNSET_VAR", 9) == 9


class _FakeResp:
    """伪 aiohttp 响应；既当 session.post(...) 返回的 async-cm，又当 response 本体。"""

    def __init__(self, status, body):
        self.status = status
        self._body = body

    async def json(self):
        return self._body

    async def text(self):
        return str(self._body)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _RaisingCM:
    """session.post(...) 的 async-cm，进入时抛异常（模拟连接/超时）。"""

    def __init__(self, exc):
        self.exc = exc

    async def __aenter__(self):
        raise self.exc

    async def __aexit__(self, *a):
        return False


class _FakeSession:
    """伪 aiohttp.ClientSession：按序吐预设响应/异常，记录 post 次数。"""

    def __init__(self, items):
        self._items = list(items)
        self.posts = 0

    def post(self, url, json=None, headers=None, *, allow_redirects=True):
        assert not allow_redirects
        item = self._items[min(self.posts, len(self._items) - 1)]
        self.posts += 1
        return _RaisingCM(item) if isinstance(item, BaseException) else item

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def _client(max_retries):
    from src.llm.client import LLMClient, LLMConfig
    return LLMClient(LLMConfig(api_key="x", max_retries=max_retries, retry_base_delay=0))


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [{"reasoning_content": "thinking"}, {"content": None}])
async def test_fallback_missing_or_null_content_is_not_a_keyerror(monkeypatch, message):
    import aiohttp
    session = _FakeSession([_FakeResp(200, {"choices": [{"message": message}]})])
    monkeypatch.setattr(aiohttp, "ClientSession", lambda **kw: session)
    out = await _client(3)._chat_with_requests([{"role": "user", "content": "latest models"}])
    assert out["content"] == ""
    assert session.posts == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [[], {}, {"choices": []}, {"choices": [{"message": None}]},
                                 {"choices": [{"message": {"content": {"wrong": "shape"}}}]}])
async def test_fallback_invalid_response_has_actionable_error_without_retry(monkeypatch, body):
    import aiohttp
    session = _FakeSession([_FakeResp(200, body)])
    monkeypatch.setattr(aiohttp, "ClientSession", lambda **kw: session)
    with pytest.raises(RuntimeError, match="模型响应格式无效"):
        await _client(3)._chat_with_requests([{"content": "hi"}])
    assert session.posts == 1


@pytest.mark.asyncio
async def test_fallback_unsolicited_tools_are_not_silently_discarded(monkeypatch):
    import aiohttp
    body = {"choices": [{"message": {"tool_calls": [{"id": "x"}]}}]}
    session = _FakeSession([_FakeResp(200, body)])
    monkeypatch.setattr(aiohttp, "ClientSession", lambda **kw: session)
    with pytest.raises(RuntimeError, match="SDK 降级路径不支持"):
        await _client(3)._chat_with_requests([{"content": "hi"}])
    assert session.posts == 1


@pytest.mark.asyncio
async def test_fallback_retries_transient_then_succeeds(monkeypatch):
    import aiohttp
    reset_usage()
    ok = {"choices": [{"message": {"content": "hi"}}],
          "usage": {"prompt_tokens": 1, "completion_tokens": 1}, "model": "m"}
    session = _FakeSession([_FakeResp(503, "bad gw"), _FakeResp(502, "bad gw"), _FakeResp(200, ok)])
    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: session)
    out = await _client(3)._chat_with_requests([{"content": "yo"}])
    assert out["content"] == "hi"
    assert session.posts == 3                                  # 两次暂时性 + 第三次成功


@pytest.mark.asyncio
async def test_fallback_permanent_error_no_retry(monkeypatch):
    import aiohttp
    session = _FakeSession([_FakeResp(401, "unauthorized")])
    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: session)
    with pytest.raises(Exception) as ei:
        await _client(3)._chat_with_requests([{"content": "yo"}])
    assert "401" in str(ei.value)
    assert session.posts == 1                                  # 永久性 → 一次就抛、不重试


@pytest.mark.asyncio
async def test_fallback_exhausts_retries_then_raises(monkeypatch):
    import aiohttp
    session = _FakeSession([_FakeResp(502, "bad")])            # 永远 502
    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: session)
    with pytest.raises(Exception) as ei:
        await _client(2)._chat_with_requests([{"content": "yo"}])
    assert "502" in str(ei.value)
    assert session.posts == 3                                  # 1 初始 + 2 重试


@pytest.mark.asyncio
async def test_fallback_retries_on_timeout(monkeypatch):
    import aiohttp
    ok = {"choices": [{"message": {"content": "ok"}}], "usage": {}, "model": "m"}
    session = _FakeSession([asyncio.TimeoutError(), _FakeResp(200, ok)])
    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: session)
    out = await _client(2)._chat_with_requests([{"content": "yo"}])
    assert out["content"] == "ok"
    assert session.posts == 2                                  # 超时也算暂时性 → 重试后成功


# ---- 原生流式（stream_chat）：正文流式回显 + tool_calls 跨 chunk 累积 ----



class _FakeStreamResp:
    """伪流式响应：async-for 逐个吐预设 chunk。"""

    def __init__(self, chunks):
        self._chunks = chunks

    def __aiter__(self):
        async def _gen():
            for c in self._chunks:
                yield c
        return _gen()


class _FakeOpenAI:
    """伪 AsyncOpenAI：chat.completions.create(**k) 返回预设流式响应（忽略 kwargs）。"""

    def __init__(self, chunks):
        async def _create(**k):
            return _FakeStreamResp(chunks)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=_create))


def _delta(content=None, reasoning=None, tool_calls=None):
    return SimpleNamespace(content=content, reasoning_content=reasoning,
                           reasoning=None, tool_calls=tool_calls)


def _chunk(delta=None, usage=None):
    choices = [SimpleNamespace(delta=delta)] if delta is not None else []
    return SimpleNamespace(choices=choices, usage=usage)


def _tc(index, id=None, name=None, arguments=None):
    return SimpleNamespace(index=index, id=id,
                           function=SimpleNamespace(name=name, arguments=arguments))


@pytest.mark.asyncio
async def test_stream_chat_streams_content_and_no_tools(monkeypatch):
    reset_usage()
    chunks = [_chunk(_delta(content="你")), _chunk(_delta(content="好")),
              _chunk(_delta(content="呀"))]
    c = _client(3)

    async def _fake_get(_config):
        return _FakeOpenAI(chunks)
    monkeypatch.setattr(c, "_get_client", _fake_get)
    seen = []
    out = await c.stream_chat([{"role": "user", "content": "hi"}],
                              on_content=lambda d: seen.append(d))
    assert seen == ["你", "好", "呀"]                # 正文增量走 on_content
    assert out["content"] == "你好呀"
    assert out["tool_calls"] is None


@pytest.mark.asyncio
async def test_custom_relay_stream_does_not_probe_stream_usage_twice(monkeypatch):
    """兼容中转默认不发 stream_options，避免不兼容请求超时后整次生成重发。"""
    monkeypatch.delenv("VORTOONE_STREAM_USAGE", raising=False)
    chunks = [_chunk(_delta(content="好"))]
    calls = []

    class RecordingOpenAI:
        def __init__(self):
            async def _create(**kwargs):
                calls.append(kwargs)
                return _FakeStreamResp(chunks)
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=_create))

    c = LLMClient(LLMConfig(base_url="https://api.example.com/v1", api_key="x"))

    async def _fake_get(_config):
        return RecordingOpenAI()

    monkeypatch.setattr(c, "_get_client", _fake_get)
    out = await c.stream_chat([{"role": "user", "content": "hi"}], tools=[{"x": 1}])
    assert out["content"] == "好"
    assert len(calls) == 1
    assert "stream_options" not in calls[0]


@pytest.mark.asyncio
async def test_stream_chat_returns_reasoning_for_tool_history(monkeypatch):
    chunks = [
        _chunk(_delta(reasoning="先搜索")),
        _chunk(_delta(tool_calls=[_tc(0, id="1", name="web_search", arguments='{"query":"x"}')]))
    ]
    c = _client(1)

    async def _fake_get(_config):
        return _FakeOpenAI(chunks)

    monkeypatch.setattr(c, "_get_client", _fake_get)
    out = await c.stream_chat([{"role": "user", "content": "行情"}], tools=[{"x": 1}])
    assert out["reasoning_content"] == "先搜索"


@pytest.mark.asyncio
async def test_stream_chat_assembles_tool_calls_and_suppresses_content(monkeypatch):
    reset_usage()
    chunks = [
        _chunk(_delta(tool_calls=[_tc(0, id="1", name="read_file", arguments='{"pa')])),
        _chunk(_delta(tool_calls=[_tc(0, arguments='th": "a.py"}')])),   # arguments 跨 chunk 分片
        _chunk(_delta(content="附带碎语")),          # tool_call 之后的正文——应被抑制、不回显
    ]
    c = _client(3)

    async def _fake_get(_config):
        return _FakeOpenAI(chunks)
    monkeypatch.setattr(c, "_get_client", _fake_get)
    seen = []
    out = await c.stream_chat([{"role": "user", "content": "读 a"}], tools=[{"x": 1}],
                              on_content=lambda d: seen.append(d))
    assert seen == []                                # 出现 tool_call 后正文不回显
    assert out["tool_calls"] == [
        {"id": "1", "name": "read_file", "arguments": '{"path": "a.py"}'}]  # 分片被拼回完整


@pytest.mark.asyncio
@pytest.mark.parametrize('backend', ['sdk', 'fallback'])
@pytest.mark.parametrize('usage', [None, {'prompt_tokens': 7, 'completion_tokens': 0, 'total_tokens': 7}])
async def test_content_filter_blocks_text_and_tools_without_retry(monkeypatch, backend, usage):
    from src.llm.client import ProviderContentFiltered

    client = _client(3)
    calls = []
    message = {'content': 'blocked private content', 'tool_calls': [{'unsafe': True}]}
    if backend == 'sdk':
        async def create(**kwargs):
            calls.append(kwargs)
            return SimpleNamespace(model='mimo-response', usage=usage,
                                   choices=[SimpleNamespace(finish_reason='content_filter', message=message)])
        async def get_client(_config):
            return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(client, '_get_client', get_client)
        run = client.chat
    else:
        import aiohttp
        session = _FakeSession([_FakeResp(200, {'model': 'mimo-response', 'usage': usage,
                                              'choices': [{'finish_reason': 'content_filter', 'message': message}]})])
        monkeypatch.setattr(aiohttp, 'ClientSession', lambda **kwargs: session)
        run = client._chat_with_requests
    reset_usage()
    with pytest.raises(ProviderContentFiltered) as caught:
        await run([{'role': 'user', 'content': 'original question'}])
    error = caught.value
    assert error.response_model == 'mimo-response'
    assert error.usage == (usage or {})
    assert 'private' not in str(error)
    assert (len(calls) if backend == 'sdk' else session.posts) == 1
    assert get_usage()['calls'] == (1 if usage else 0)
    assert get_usage()['total_tokens'] == (7 if usage else 0)  # Never estimate filtered usage.
