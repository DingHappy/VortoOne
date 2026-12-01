"""模型备用中转与故障熔断切换（src/llm/failover.py）单测。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from src.gateway import host_health
from src.llm import failover
from src.llm.client import LLMClient, NativeToolsUnavailable, ProviderContentFiltered, ProviderHTTPError
from src.llm.spending_cap import SpendingCapExceeded
from src.sandbox import policy as sandbox_policy


@pytest.fixture(autouse=True)
def _clean_failover(monkeypatch):
    failover.reset()
    for key in (
        failover.ENV_FALLBACK_URL,
        failover.ENV_FALLBACK_KEY,
        failover.ENV_FALLBACK_MODEL,
        failover.ENV_THRESHOLD,
        failover.ENV_COOLDOWN_SEC,
    ):
        monkeypatch.delenv(key, raising=False)
    yield
    failover.reset()


def test_error_classification_and_secret_stripping(monkeypatch):
    # 可切换故障：5xx / 429 / 连接超时
    assert failover.is_failover_eligible(ProviderHTTPError(502, "bad gateway")) is True
    assert failover.is_failover_eligible(ProviderHTTPError(429, "rate limit")) is True
    assert failover.is_failover_eligible(ConnectionError("refused")) is True
    assert failover.is_failover_eligible(asyncio.TimeoutError()) is True

    # 不可切换：400/401/403/404、花费总闸、内容过滤、SDK 缺失、取消
    for non_failover in (
        ProviderHTTPError(400, "bad request"),
        ProviderHTTPError(401, "unauthorized"),
        ProviderHTTPError(403, "forbidden"),
        ProviderHTTPError(404, "not found"),
        SpendingCapExceeded("cap", scope="daily_tokens", used=10, limit=5, source="对话"),
        ProviderContentFiltered("mimo-v2.6-pro"),
        NativeToolsUnavailable("no sdk"),
        asyncio.CancelledError(),
    ):
        assert failover.is_failover_eligible(non_failover) is False

    # 备用密钥必须在沙箱子进程环境剥离清单内
    monkeypatch.setenv("VORTOONE_LLM_FALLBACK_KEY", "sk-fallback-secret-999")
    assert sandbox_policy.is_stripped_env("VORTOONE_LLM_FALLBACK_KEY") is True
    assert "VORTOONE_LLM_FALLBACK_KEY" not in sandbox_policy.child_env()


def test_circuit_opens_after_threshold_and_surfaces_in_host_health_without_leaking_key(tmp_path, monkeypatch):
    monkeypatch.setenv("VORTOONE_USAGE_DIR", str(tmp_path / "usage"))
    monkeypatch.setenv(failover.ENV_FALLBACK_URL, "https://backup.example.test/v1")
    monkeypatch.setenv(failover.ENV_FALLBACK_KEY, "sk-super-secret-backup")
    monkeypatch.setenv(failover.ENV_FALLBACK_MODEL, "backup-model")
    monkeypatch.setenv(failover.ENV_THRESHOLD, "2")
    monkeypatch.setenv(failover.ENV_COOLDOWN_SEC, "60")

    t0 = 1000.0
    target1, opened1 = failover.record_primary_failure("https://primary.example.test/v1", ProviderHTTPError(503, "down"), now=t0)
    assert target1 is not None and target1.base_url == "https://backup.example.test/v1"
    assert target1.model == "backup-model"
    assert opened1 is False
    assert failover.should_use_fallback("https://primary.example.test/v1", now=t0 + 1) is None

    target2, opened2 = failover.record_primary_failure("https://primary.example.test/v1", ProviderHTTPError(502, "down"), now=t0 + 2)
    assert target2 is not None and opened2 is True
    assert failover.should_use_fallback("https://primary.example.test/v1", now=t0 + 10) == target2
    # 冷却期满后回到探测主端点
    assert failover.should_use_fallback("https://primary.example.test/v1", now=t0 + 65) is None

    status = failover.failover_status(now=t0 + 12)
    assert status["configured"] is True
    assert status["circuitOpen"] is True
    assert status["fallbackHost"] == "https://backup.example.test"
    assert status["consecutiveFailures"] == 2
    assert status["failoverCount"] == 2
    assert "sk-super-secret-backup" not in str(status)

    # 主机健康快照标为 degraded，且同样不泄漏密钥
    monkeypatch.setattr(failover.time, "monotonic", lambda: t0 + 12)
    snap = host_health.snapshot(str(tmp_path))
    assert snap["status"] == "degraded"
    assert snap["llmFailover"]["circuitOpen"] is True
    assert any("切至备用端点" in w for w in snap["warnings"])
    assert "sk-super-secret-backup" not in str(snap)

    # 主端点恢复后熔断清零
    assert failover.record_primary_success() is True
    assert failover.failover_status(now=t0 + 13)["circuitOpen"] is False


@pytest.mark.asyncio
async def test_llm_client_chat_fails_over_on_503_and_skips_primary_while_circuit_open(monkeypatch):
    monkeypatch.setenv("OPENAI_API_BASE", "https://primary.example.test/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-primary")
    monkeypatch.setenv(failover.ENV_FALLBACK_URL, "https://backup.example.test/v1")
    monkeypatch.setenv(failover.ENV_FALLBACK_KEY, "sk-backup")
    monkeypatch.setenv(failover.ENV_FALLBACK_MODEL, "backup-pro")
    monkeypatch.setenv(failover.ENV_THRESHOLD, "1")
    monkeypatch.setenv(failover.ENV_COOLDOWN_SEC, "120")

    calls: list[tuple[str, str]] = []

    async def fake_chat_once(self, messages, model=None, temperature=None, max_tokens=None, stream=False, tools=None):
        calls.append((self.config.base_url, model or self.config.model))
        if "primary.example.test" in self.config.base_url:
            raise ProviderHTTPError(503, "primary overloaded")
        return {"content": "from-backup", "reasoning": None, "tool_calls": None, "model": model or self.config.model, "usage": {}}

    monkeypatch.setattr(LLMClient, "_chat_once", fake_chat_once)

    client = LLMClient()
    # 第一次：打主端点 503 → 立刻切备用成功，且因 threshold=1 打开熔断
    res1 = await client.chat([{"role": "user", "content": "hi"}])
    assert res1["content"] == "from-backup"
    assert calls == [
        ("https://primary.example.test/v1", client.config.model),
        ("https://backup.example.test/v1", "backup-pro"),
    ]

    # 第二次：熔断已打开 → 不再白撞主端点，直接走备用
    calls.clear()
    res2 = await client.chat([{"role": "user", "content": "hi2"}])
    assert res2["content"] == "from-backup"
    assert calls == [("https://backup.example.test/v1", "backup-pro")]


@pytest.mark.asyncio
async def test_llm_client_does_not_fail_over_on_401_or_pinned_endpoint(monkeypatch):
    monkeypatch.setenv("OPENAI_API_BASE", "https://primary.example.test/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-primary")
    monkeypatch.setenv(failover.ENV_FALLBACK_URL, "https://backup.example.test/v1")
    monkeypatch.setenv(failover.ENV_FALLBACK_KEY, "sk-backup")

    calls: list[str] = []

    async def fake_chat_once(self, messages, model=None, temperature=None, max_tokens=None, stream=False, tools=None):
        calls.append(self.config.base_url)
        if "pinned.example.test" in self.config.base_url:
            raise ProviderHTTPError(503, "pinned down")
        raise ProviderHTTPError(401, "bad key")

    monkeypatch.setattr(LLMClient, "_chat_once", fake_chat_once)

    # 1. 401 鉴权错误不切备用
    client = LLMClient()
    with pytest.raises(ProviderHTTPError):
        await client.chat([{"role": "user", "content": "hi"}])
    assert calls == ["https://primary.example.test/v1"]

    # 2. 显式点名的端点（use_endpoint）即使 503 也不被改路由到默认备用
    calls.clear()
    client.use_endpoint("https://pinned.example.test/v1", "sk-pinned")
    with pytest.raises(ProviderHTTPError):
        await client.chat([{"role": "user", "content": "hi"}])
    assert calls == ["https://pinned.example.test/v1"]


@pytest.mark.asyncio
async def test_stream_chat_fails_over_before_output_but_not_after_partial_chunks(monkeypatch):
    monkeypatch.setenv("OPENAI_API_BASE", "https://primary.example.test/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-primary")
    monkeypatch.setenv(failover.ENV_FALLBACK_URL, "https://backup.example.test/v1")
    monkeypatch.setenv(failover.ENV_FALLBACK_KEY, "sk-backup")

    state = SimpleNamespace(emit_first=False)

    async def fake_stream_once(self, messages, model=None, temperature=None, tools=None, on_content=None, on_reasoning=None):
        if "primary.example.test" in self.config.base_url:
            if state.emit_first and on_content is not None:
                on_content("partial-")
            raise ConnectionError("socket dropped")
        if on_content is not None:
            on_content("backup-stream")
        return {"content": "backup-stream", "reasoning": None, "reasoning_content": None, "tool_calls": None, "model": "m"}

    monkeypatch.setattr(LLMClient, "_stream_chat_once", fake_stream_once)

    # 尚未吐出任何增量就断连 → 自动切备用成功
    client = LLMClient()
    seen: list[str] = []
    res = await client.stream_chat([{"role": "user", "content": "hi"}], on_content=seen.append)
    assert res["content"] == "backup-stream"
    assert seen == ["backup-stream"]

    # 已经吐出正文增量后断连 → 不重发备用，防止正文重复错乱
    failover.reset()
    state.emit_first = True
    seen.clear()
    with pytest.raises(ConnectionError, match="socket dropped"):
        await client.stream_chat([{"role": "user", "content": "hi"}], on_content=seen.append)
    assert seen == ["partial-"]


@pytest.mark.asyncio
async def test_stream_aclose_deterministically_closes_inner_generator(monkeypatch):
    """外层 stream() 提前 aclose() 时，必须立刻关闭内层主/备流而不是等 GC。"""
    monkeypatch.setenv("OPENAI_API_BASE", "https://primary.example.test/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-primary")
    monkeypatch.setenv(failover.ENV_FALLBACK_URL, "https://backup.example.test/v1")
    monkeypatch.setenv(failover.ENV_FALLBACK_KEY, "sk-backup")

    closed: list[str] = []

    async def fake_stream_once(self, messages, model=None, temperature=None, on_reasoning=None):
        if "primary.example.test" in self.config.base_url and failover.should_use_fallback(self.config.base_url) is None:
            try:
                yield "p1"
                yield "p2"
            finally:
                closed.append("primary")
            return
        try:
            yield "b1"
            yield "b2"
        finally:
            closed.append("backup")

    monkeypatch.setattr(LLMClient, "_stream_once", fake_stream_once)

    client = LLMClient()
    gen = client.stream([{"role": "user", "content": "hi"}])
    assert await gen.__anext__() == "p1"
    await gen.aclose()
    assert closed == ["primary"]

    # 熔断打开后走备用流，提前 aclose() 同样必须立刻关闭备用内层流
    monkeypatch.setenv(failover.ENV_THRESHOLD, "1")
    failover.record_primary_failure("https://primary.example.test/v1", ConnectionError("down"))
    gen_fb = client.stream([{"role": "user", "content": "hi"}])
    assert await gen_fb.__anext__() == "b1"
    await gen_fb.aclose()
    assert closed == ["primary", "backup"]
