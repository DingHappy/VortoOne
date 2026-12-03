"""Public model prices are imported offline and charged to the selected runtime endpoint."""
from datetime import date

import pytest

from src.llm import desktop_models, prices, spending_cap, usage_ledger
from src.llm.client import LLMConfig, _account
from src.web import app_credentials, app_pricing
from tests.unit.test_member_agents import _join, home  # noqa: F401
from src.workflow.staff.budgets import StaffBudgets
from tests.unit.test_usage_page import _member_task

MODEL = "same-model"
PROVIDER = "provider-a"
TARGET = "https://api-a.example.test/v1"


def _add(home, monkeypatch, *, base=TARGET, rates=None, key="synthetic-api-key"):
    async def check_model(*_):
        return {"check": "ok"}

    monkeypatch.setattr(app_credentials, "check_model", check_model)
    models = {"id": MODEL}
    if rates is not None:
        models["prices"] = rates
    response = home["owner"].post(home["base"] + "/credentials", json={
        "provider": "custom", "label": base, "apiKey": key,
        "endpoint": {"style": "openai", "baseURL": base, "models": [models]},
    })
    assert response.status_code == 200, response.text
    return response.json()["id"]


def test_prices_saved_through_settings_count_toward_member_limit(home, monkeypatch, tmp_path):
    monkeypatch.setenv("VORTOONE_USAGE_DIR", str(tmp_path / "usage"))
    _add(home, monkeypatch, rates={"input": 1.0, "output": 2.0})
    member = _join(home)
    task = _member_task(home, member)
    runtime = StaffBudgets(home["root"]).instance
    with usage_ledger.usage_source(f"staff:{runtime}:-:{home['staff']['id']}:{task.id}"):
        _account([{"content": "example", "role": "user"}], "",
                 {"prompt_tokens": 1_000_000, "completion_tokens": 0}, model=MODEL,
                 config=LLMConfig(base_url=TARGET, api_key="synthetic-api-key"))
    owner, base = home["owner"], home["base"]
    assert owner.get(base + "/usage/report").json()["totalUsd"] == 1
    assert owner.put(base + "/usage/limits", json={"defaultUsd": 0.5, "onLimit": "block"}).status_code == 200
    rejected = member.post(f"{base}/channels/{home['channel']}/messages", json={"body": "second task"})
    assert rejected.status_code >= 400 and "上限" in rejected.text


def test_cache_write_price_updates_usage_report_and_dollar_limit(home, monkeypatch, tmp_path):
    monkeypatch.setenv("VORTOONE_USAGE_DIR", str(tmp_path / "usage"))
    monkeypatch.setenv("VORTOONE_DAILY_USD_LIMIT", "20")
    profile = desktop_models.DesktopModel("custom", TARGET, MODEL, "synthetic-api-key")
    monkeypatch.setattr(desktop_models, "saved", lambda: (profile, (profile,)))
    owner, base, root = home["owner"], home["base"], home["root"]
    rate = {"input": 10, "output": 20, "cacheRead": 1, "cacheWrite": 12.5}
    request = {"id": profile.choice, "source": "manual", "rates": rate}
    assert owner.put(base + "/pricing", json=request).status_code == 200

    _account([], "", {
        "prompt_tokens": 1_000_000, "completion_tokens": 100_000,
        "prompt_tokens_details": {"cached_tokens": 200_000, "cache_write_tokens": 500_000},
    }, model=MODEL, config=LLMConfig(base_url=TARGET, api_key="synthetic-api-key"))

    assert owner.get(base + "/usage/report").json()["totalUsd"] == 11.45
    assert spending_cap.spending_status(root=root)["used"]["dailyTokens"] == 1_100_000
    spending_cap.check_spending_cap(root=root, base_url=TARGET)

    rate["cacheWrite"] = 40
    assert owner.put(base + "/pricing", json=request).status_code == 200
    assert owner.get(base + "/usage/report").json()["totalUsd"] == 25.20
    assert spending_cap.spending_status(root=root)["used"]["dailyUsd"] == 25.20
    with pytest.raises(spending_cap.SpendingCapExceeded) as blocked:
        spending_cap.check_spending_cap(root=root, base_url=TARGET)
    assert blocked.value.scope == "daily_usd"

    rate["cacheWrite"] = 0
    assert owner.put(base + "/pricing", json=request).status_code == 200
    assert owner.get(base + "/usage/report").json()["totalUsd"] == 5.2

    del rate["cacheWrite"]
    assert owner.put(base + "/pricing", json=request).status_code == 200
    assert owner.get(base + "/usage/report").json()["totalUsd"] == 10.2


def test_catalog_is_cached_offline_and_does_not_overwrite_applied_or_manual_prices(home, monkeypatch, tmp_path):
    monkeypatch.setenv("VORTOONE_USAGE_DIR", str(tmp_path / "usage"))
    cid = _add(home, monkeypatch)
    price = {"input": 2, "output": 6, "cache_read": 0.5, "cache_write": 2.5}

    async def fetch():
        return {PROVIDER: {"name": "Provider A", "models": {MODEL: {"name": "Test model", "cost": price}}},
                "example-token-plan": {"models": {MODEL: {"cost": price}}}}

    monkeypatch.setattr(app_pricing, "_fetch_catalog", fetch)
    owner = home["owner"]
    path = home["base"] + "/pricing"
    assert owner.post(path + "/catalog/sync").json()["count"] == 1
    catalogue = owner.get(path + "/catalog", params={"model": MODEL}).json()
    row = catalogue["rows"][0]
    assert row["rates"] == {"input": 2, "output": 6, "cacheRead": 0.5, "cacheWrite": 2.5}
    request = {"id": f"{cid}:{MODEL}", "source": "models.dev", "provider": PROVIDER, "model": MODEL, "catalogAt": catalogue["catalog"]["updatedAt"]}
    applied = owner.put(path, json=request)
    assert applied.status_code == 200, applied.text
    model = applied.json()["models"][0]
    assert model["price"]["catalogAt"] == catalogue["catalog"]["updatedAt"]
    assert "synthetic-api-key" not in applied.text
    usage_ledger.record(1_000_000, 0, 500_000, model=prices.endpoint_model_key(TARGET, MODEL), today=date.today())
    assert owner.get(home["base"] + "/usage/report").json()["totalUsd"] == 1.25

    price["input"] = 10
    assert owner.post(path + "/catalog/sync").status_code == 200
    assert owner.get(path + "/catalog", params={"model": MODEL}).json()["rows"][0]["rates"]["input"] == 10
    assert owner.put(path, json=request).status_code == 409
    assert owner.get(path).json()["models"][0]["price"]["rates"]["input"] == 2
    manual = {"id": request["id"], "source": "manual", "rates": {"input": 1, "output": 5}}
    assert owner.put(path, json=manual).json()["models"][0]["price"]["source"] == "manual"
    assert owner.put(path, json=request).status_code == 400
    assert owner.get(path).json()["models"][0]["price"]["rates"]["input"] == 1

    async def offline():
        raise app_credentials.CredentialError("pricing.sync_failed", "offline", 502)

    monkeypatch.setattr(app_pricing, "_fetch_catalog", offline)
    assert owner.post(path + "/catalog/sync").status_code == 502
    assert owner.get(path + "/catalog", params={"model": MODEL}).json()["rows"][0]["rates"]["input"] == 10
    assert owner.get(path).json()["models"][0]["price"]["rates"]["input"] == 1
    assert _join(home).put(path, json=manual).status_code in (403, 404)


def test_same_model_different_endpoints_and_ambiguous_old_rows(home, monkeypatch):
    other = "https://api-b.example.test/v1"
    _add(home, monkeypatch, rates={"input": 1, "output": 2})
    _add(home, monkeypatch, base=other, rates={"input": 3, "output": 4})
    table = prices.price_table(home["root"])
    assert prices.cost(table, prices.endpoint_model_key(TARGET, MODEL), 1_000_000, 0) == 1
    assert prices.cost(table, prices.endpoint_model_key(other, MODEL), 1_000_000, 0) == 3
    assert prices.cost(table, MODEL, 1_000_000, 0) is None


def test_duplicate_connections_share_the_price_and_disclose_conflicting_rates(home, monkeypatch):
    owner, path = home["owner"], home["base"] + "/pricing"
    first = _add(home, monkeypatch, rates={"input": 1, "output": 2})
    second = _add(home, monkeypatch, key="second-synthetic-key")
    left, right = f"{first}:{MODEL}", f"{second}:{MODEL}"
    usage_key = prices.endpoint_model_key(TARGET, MODEL)

    def models():
        return {item["id"]: item for item in owner.get(path).json()["models"]}

    assert models()[right]["price"] == {"source": "endpoint", "rates": {"input": 1, "output": 2}}
    attempted = owner.put(path, json={"id": right, "source": "models.dev", "provider": PROVIDER, "model": MODEL})
    assert attempted.status_code == 400 and attempted.json()["error"]["code"] == "pricing.manual_override"

    edited = owner.put(f"{home['base']}/credentials/{second}/models", json={
        "models": [{"id": MODEL, "prices": {"input": 9, "output": 10}}],
    })
    assert edited.status_code == 200, edited.text
    conflicted = models()
    assert all(conflicted[key]["priceConflict"] and conflicted[key]["price"] is None for key in (left, right))
    assert prices.cost(prices.price_table(home["root"]), usage_key, 1_000_000, 0) is None

    saved = owner.put(path, json={"id": right, "source": "manual", "rates": {"input": 3, "output": 4}})
    assert saved.status_code == 200, saved.text
    assert all(not row["priceConflict"] and row["price"]["rates"]["input"] == 3 for row in saved.json()["models"])
    assert prices.cost(prices.price_table(home["root"]), usage_key, 1_000_000, 0) == 3


def test_desktop_mimo_subscription_does_not_take_public_dollar_rates(home, monkeypatch):
    profile = desktop_models.DesktopModel(
        "mimo", "https://token-plan-cn.xiaomimimo.com/v1", "mimo-v2.6-flash", "test-key"
    )
    monkeypatch.setattr(desktop_models, "saved", lambda: (profile, (profile,)))
    owner, path = home["owner"], home["base"] + "/pricing"
    [model] = owner.get(path).json()["models"]
    assert model["referenceAllowed"] is False
    attempt = owner.put(path, json={
        "id": model["id"], "provider": "xiaomi", "model": model["model"], "source": "models.dev",
    })
    assert attempt.status_code == 400 and attempt.json()["error"]["code"] == "pricing.token_plan"
