"""全局与后台模型花费总闸（Framework Review 6.1 / 11.3）行为测试。"""
from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from src.llm import spending_cap as cap
from src.llm import usage_ledger as ledger
from src.llm.client import LLMClient, LLMConfig
from src.utils.state_dir import state_dir

PRICED = "m-priced"
UNPRICED = "m-unpriced"
TODAY = date(2026, 11, 30)
CLOUD_URL = "https://api.example.com/v1"
LOCAL_URL = "http://127.0.0.1:11434/v1"


@pytest.fixture
def cap_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("VORTOONE_USAGE_DIR", str(tmp_path / "usage"))
    for name in (
        "VORTOONE_DAILY_TOKEN_LIMIT",
        "VORTOONE_DAILY_USD_LIMIT",
        "VORTOONE_MONTHLY_USD_LIMIT",
        "VORTOONE_BG_DAILY_TOKEN_LIMIT",
        "VORTOONE_BG_DAILY_USD_LIMIT",
    ):
        monkeypatch.delenv(name, raising=False)
    creds = state_dir(tmp_path) / "model_credentials.json"
    creds.parent.mkdir(parents=True, exist_ok=True)
    creds.write_text(
        json.dumps(
            {
                "credentials": [
                    {
                        "id": "cred-1",
                        "status": "active",
                        "models": [
                            {"id": PRICED, "prices": {"input": 1.0, "output": 2.0, "cacheRead": 0.5}},
                            {"id": UNPRICED},
                        ],
                    }
                ],
                "default": None,
            }
        ),
        encoding="utf-8",
    )
    cap.set_price_root(str(tmp_path))
    monkeypatch.setattr(cap, "date", type("FixedDate", (date,), {"today": classmethod(lambda cls: TODAY)}))
    yield tmp_path
    cap.set_price_root(None)


def test_unset_caps_allow_all_sources_without_reading_ledger(cap_env: Path, monkeypatch: pytest.MonkeyPatch):
    # 未配总闸时直接放行，即使台账路径异常也不影响默认调用。
    monkeypatch.setenv("VORTOONE_USAGE_DIR", str(cap_env / "not-a-dir"))
    (cap_env / "not-a-dir").write_text("file", encoding="utf-8")
    cap.check_spending_cap(source="对话", base_url=CLOUD_URL)
    cap.check_spending_cap(source="定时任务", base_url=CLOUD_URL)


def test_daily_token_limit_blocks_both_owner_and_background(cap_env: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("VORTOONE_DAILY_TOKEN_LIMIT", "1000")
    ledger.record(600, 300, source="对话", model=UNPRICED, today=TODAY)
    cap.check_spending_cap(source="对话", base_url=CLOUD_URL)
    ledger.record(100, 0, source="定时任务", model=UNPRICED, today=TODAY)

    with pytest.raises(cap.SpendingCapExceeded) as owner_err:
        cap.check_spending_cap(source="对话", base_url=CLOUD_URL)
    assert owner_err.value.scope == "daily_tokens"
    assert owner_err.value.used == 1000.0
    assert owner_err.value.limit == 1000.0

    with pytest.raises(cap.SpendingCapExceeded) as bg_err:
        cap.check_spending_cap(source="定时任务", base_url=CLOUD_URL)
    assert bg_err.value.scope == "daily_tokens"


def test_background_token_cap_stops_background_but_keeps_foreground_chat_open(
    cap_env: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("VORTOONE_BG_DAILY_TOKEN_LIMIT", "500")
    # 前台交互用量很大，不计入后台上限
    ledger.record(50_000, 10_000, source="对话", model=PRICED, today=TODAY)
    ledger.record(5_000, 1_000, source="personal:mem_1234", model=PRICED, today=TODAY)
    cap.check_spending_cap(source="定时任务", base_url=CLOUD_URL)

    # 后台累计到上限后，所有后台来源被拦截，但前台对话与成员私人助理仍可照常排障
    ledger.record(400, 100, source="Codex 判断", model=PRICED, today=TODAY)
    for bg_source in ("定时任务", "早晚报", "推进目标", "自动审核", "staff:inst:-:ag:t1"):
        with pytest.raises(cap.SpendingCapExceeded) as err:
            cap.check_spending_cap(source=bg_source, base_url=CLOUD_URL)
        assert err.value.scope == "background_daily_tokens"

    cap.check_spending_cap(source="对话", base_url=CLOUD_URL)
    cap.check_spending_cap(source="对话摘要", base_url=CLOUD_URL)
    cap.check_spending_cap(source="personal:mem_1234", base_url=CLOUD_URL)


def test_daily_and_monthly_usd_caps_use_registered_prices_and_month_boundaries(
    cap_env: Path, monkeypatch: pytest.MonkeyPatch
):
    # 上个月的数据不计入本月月度上限
    prev_month = date(2026, 10, 31)
    ledger.record(5_000_000, 0, source="对话", model=PRICED, today=prev_month)
    # 本月较早一天 1.50 美元（1M input @ $1 + 250k output @ $2）
    ledger.record(1_000_000, 250_000, source="定时任务", model=PRICED, today=TODAY - timedelta(days=5))
    # 今天 0.75 美元（1M prompt 中 500k cache hit @ $0.5 + 500k fresh @ $1 = $0.75）
    ledger.record(1_000_000, 0, cached_tokens=500_000, source="早晚报", model=PRICED, today=TODAY)

    monkeypatch.setenv("VORTOONE_BG_DAILY_USD_LIMIT", "0.75")
    with pytest.raises(cap.SpendingCapExceeded) as bg_usd:
        cap.check_spending_cap(source="早晚报", base_url=CLOUD_URL)
    assert bg_usd.value.scope == "background_daily_usd"
    # 前台不受后台美元上限影响
    cap.check_spending_cap(source="对话", base_url=CLOUD_URL)

    monkeypatch.delenv("VORTOONE_BG_DAILY_USD_LIMIT")
    monkeypatch.setenv("VORTOONE_DAILY_USD_LIMIT", "1.0")
    cap.check_spending_cap(source="对话", base_url=CLOUD_URL)

    monkeypatch.setenv("VORTOONE_MONTHLY_USD_LIMIT", "2.25")
    with pytest.raises(cap.SpendingCapExceeded) as month_err:
        cap.check_spending_cap(source="对话", base_url=CLOUD_URL)
    assert month_err.value.scope == "monthly_usd"
    assert month_err.value.used == pytest.approx(2.25)

    status = cap.spending_status(root=str(cap_env), today=TODAY)
    assert status["used"]["dailyUsd"] == pytest.approx(0.75)
    assert status["used"]["monthlyUsd"] == pytest.approx(2.25)
    assert status["used"]["bgDailyUsd"] == pytest.approx(0.75)
    assert status["limits"]["monthlyUsd"] == pytest.approx(2.25)


def test_local_loopback_exempts_usd_caps_but_honors_token_caps(
    cap_env: Path, monkeypatch: pytest.MonkeyPatch
):
    ledger.record(2_000_000, 0, source="对话", model=PRICED, today=TODAY)  # $2.00
    monkeypatch.setenv("VORTOONE_DAILY_USD_LIMIT", "1.0")
    # 本机回环免费模型不触发美元上限
    cap.check_spending_cap(source="对话", base_url=LOCAL_URL)
    with pytest.raises(cap.SpendingCapExceeded):
        cap.check_spending_cap(source="对话", base_url=CLOUD_URL)

    # 但显式 token 上限仍保护本机算力避免死循环
    monkeypatch.setenv("VORTOONE_DAILY_TOKEN_LIMIT", "1000000")
    with pytest.raises(cap.SpendingCapExceeded) as tok_err:
        cap.check_spending_cap(source="对话", base_url=LOCAL_URL)
    assert tok_err.value.scope == "daily_tokens"


@pytest.mark.parametrize(
    ("env_name", "bad_value"),
    [
        ("VORTOONE_DAILY_TOKEN_LIMIT", "abc"),
        ("VORTOONE_DAILY_TOKEN_LIMIT", "-10"),
        ("VORTOONE_DAILY_USD_LIMIT", "not-a-number"),
        ("VORTOONE_DAILY_USD_LIMIT", "-0.5"),
        ("VORTOONE_MONTHLY_USD_LIMIT", "nan"),
        ("VORTOONE_BG_DAILY_USD_LIMIT", "inf"),
    ],
)
def test_invalid_cap_env_fails_closed(
    cap_env: Path, monkeypatch: pytest.MonkeyPatch, env_name: str, bad_value: str
):
    monkeypatch.setenv(env_name, bad_value)
    with pytest.raises(cap.SpendingCapConfigError):
        cap.check_spending_cap(source="对话", base_url=CLOUD_URL)


def test_zero_cap_acts_as_immediate_kill_switch_and_corrupt_ledger_fails_closed(
    cap_env: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("VORTOONE_BG_DAILY_TOKEN_LIMIT", "0")
    with pytest.raises(cap.SpendingCapExceeded) as kill:
        cap.check_spending_cap(source="定时任务", base_url=CLOUD_URL)
    assert kill.value.scope == "background_daily_tokens"
    cap.check_spending_cap(source="对话", base_url=CLOUD_URL)

    monkeypatch.setenv("VORTOONE_BG_DAILY_TOKEN_LIMIT", "1000")
    ledger_path = ledger._path()
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(cap.SpendingCapExceeded) as corrupt:
        cap.check_spending_cap(source="定时任务", base_url=CLOUD_URL)
    assert corrupt.value.scope == "ledger_unreadable"


def test_llm_client_blocks_before_http_and_allows_list_models(
    cap_env: Path, monkeypatch: pytest.MonkeyPatch
):
    ledger.record(200, 100, source="定时任务", model=PRICED, today=TODAY)
    monkeypatch.setenv("VORTOONE_BG_DAILY_TOKEN_LIMIT", "250")
    client = LLMClient(LLMConfig(base_url=CLOUD_URL, api_key="sk-test", model=PRICED))
    called = []

    async def fail_if_network():
        called.append("network")
        raise AssertionError("spending cap must block before creating HTTP client")

    monkeypatch.setattr(client, "_get_client", fail_if_network)

    async def run_checks():
        with ledger.usage_source("定时任务"):
            with pytest.raises(cap.SpendingCapExceeded):
                await client.chat([{"role": "user", "content": "hi"}])
            with pytest.raises(cap.SpendingCapExceeded):
                await client.stream_chat([{"role": "user", "content": "hi"}])
            with pytest.raises(cap.SpendingCapExceeded):
                async for _ in client.stream([{"role": "user", "content": "hi"}]):
                    pass

    asyncio.run(run_checks())
    assert called == []
    # list_models 传 check_cap=False：只查端点元数据不受花费总闸拦截
    with ledger.usage_source("定时任务"):
        client._prepare_request(check_cap=False)
