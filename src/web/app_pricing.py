"""Owner-controlled local pricing and a public models.dev reference snapshot."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import threading
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict
from urllib.parse import urlsplit

import aiohttp

from src.llm import desktop_models, prices
from src.utils.state_dir import state_dir
from src.web import app_credentials

_CATALOG = "models_dev_prices.json"
_SOURCE = "https://models.dev/api.json"
_MAX_BYTES = 16 * 1024 * 1024
_LOCK = threading.Lock()
_Error = app_credentials.CredentialError


def _write(path: Path, body: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
        try:
            json.dump(body, output, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            output.close()
            os.replace(output.name, path)
        finally:
            Path(output.name).unlink(missing_ok=True)


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_catalog(payload: Any) -> Dict[str, Any]:
    """Keep only model identifiers and regular USD text-token rates."""
    providers = {}
    if isinstance(payload, dict):
        for provider, service in payload.items():
            if not isinstance(provider, str) or not provider or len(provider) > 128 or not isinstance(service, dict):
                continue
            if "token-plan" in provider or not isinstance(models := service.get("models"), dict):
                continue
            rows = {}
            for model, item in models.items():
                if (not isinstance(model, str) or not model or len(model) > 160 or not isinstance(item, dict)
                        or not isinstance(cost := item.get("cost"), dict)):
                    continue
                modalities = item.get("modalities")
                outputs = modalities.get("output") if isinstance(modalities, dict) else None
                if outputs is not None and (not isinstance(outputs, list) or "text" not in outputs):
                    continue
                mapped = {key: cost[field] for field, key in (
                    ("input", "input"), ("output", "output"), ("cache_read", "cacheRead"),
                    ("cache_write", "cacheWrite"),
                ) if field in cost}
                price = prices.rates(mapped)
                if price is not None:
                    name = item.get("name")
                    rows[model] = {"label": name[:160] if isinstance(name, str) else model, "rates": price}
            if rows:
                name = service.get("name")
                providers[provider] = {"label": name[:120] if isinstance(name, str) else provider, "models": rows}
    if not providers:
        raise _Error("pricing.catalog_empty", "价格来源没有返回有效的模型定价", 502)
    return providers


async def _fetch_catalog() -> Any:
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as session:
            async with session.get(_SOURCE, allow_redirects=False) as response:
                if response.status != 200:
                    raise _Error("pricing.sync_failed", "暂时无法获取参考价格，已保存的价格仍可使用", 502)
                body = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    body.extend(chunk)
                    if len(body) > _MAX_BYTES:
                        raise _Error("pricing.catalog_size", "价格目录超过大小限制", 502)
                return json.loads(body)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
        if isinstance(error, _Error):
            raise
        raise _Error("pricing.sync_failed", "暂时无法获取参考价格，已保存的价格仍可使用", 502) from error


def _catalog(root: str) -> dict:
    return prices.read_object(state_dir(root) / _CATALOG)


def _summary(snapshot: dict) -> Dict[str, Any]:
    providers = snapshot.get("providers") or {}
    return {"updatedAt": snapshot.get("updatedAt"),
            "count": sum(len(service["models"]) for service in providers.values())}


async def sync(root: str) -> Dict[str, Any]:
    providers = await asyncio.to_thread(normalize_catalog, await _fetch_catalog())
    snapshot = {"updatedAt": _timestamp(), "providers": providers}
    try:
        await asyncio.to_thread(_write, state_dir(root) / _CATALOG, snapshot)
    except OSError as error:
        raise _Error("pricing.storage", "无法在这台机器保存价格目录", 409) from error
    return _summary(snapshot)


def catalog_search(root: str, query: str, model_id: str = "") -> Dict[str, Any]:
    needle = query.strip().casefold()
    snapshot = _catalog(root)
    if not needle and not model_id:
        return {"rows": [], "catalog": _summary(snapshot)}
    matches = []
    for provider, service in (snapshot.get("providers") or {}).items():
        for model, row in service["models"].items():
            if needle:
                if needle not in f"{provider} {model} {row['label']}".casefold():
                    continue
            elif model != model_id:
                continue
            matches.append({"provider": provider, "providerLabel": service["label"], "model": model, **row})
    matches.sort(key=lambda row: (row["model"] != model_id, row["provider"], row["model"]))
    return {"rows": matches[:80], "catalog": _summary(snapshot)}


def _targets(root: str) -> Dict[str, dict]:
    targets: Dict[str, dict] = {}
    for profile in desktop_models.saved()[1]:
        targets[profile.choice] = {"model": profile.model, "label": profile.model, "base": profile.base_url}
    for item in app_credentials.listing(root):
        if item.get("revokedAt") or not isinstance(endpoint := item.get("endpoint"), dict):
            continue
        for row in endpoint["models"]:
            identity = f"{item['id']}:{row['id']}"
            targets[identity] = {"model": row["id"], "label": row.get("label") or row["id"],
                                 "base": endpoint["baseURL"], "manual": prices.rates(row.get("prices"))}
    for target in targets.values():
        target["key"] = prices.endpoint_model_key(target["base"], target["model"])
    return targets


def _endpoint_rates(targets: Dict[str, dict]) -> dict[str, dict[prices.Price, dict]]:
    grouped: dict[str, dict[prices.Price, dict]] = defaultdict(dict)
    for target in targets.values():
        if rate := target.get("manual"):
            grouped[target["key"]][prices.billing_rates(rate)] = rate
    return grouped


def _is_token_plan(base: str) -> bool:
    return (urlsplit(base).hostname or "").startswith("token-plan-")


def _entries(root: str) -> dict:
    path = state_dir(root) / prices.PRICE_LEDGER
    if not path.exists():
        return {}
    data = prices.read_object(path)
    if not isinstance(entries := data.get("entries"), dict):
        raise _Error("pricing.storage", "本地定价记录读不出来，未修改现有价格", 409)
    return entries


def view(root: str) -> Dict[str, Any]:
    entries = _entries(root)
    targets = _targets(root)
    endpoint_rates = _endpoint_rates(targets)
    models = []
    for identity, target in targets.items():
        entry = entries.get(target["key"]) or {}
        rates = endpoint_rates.get(target["key"], {})
        conflict = False
        if rates and entry.get("source") != "manual":
            conflict = len(rates) > 1
            entry = {} if conflict else {"source": "endpoint", "rates": target.get("manual") or next(iter(rates.values()))}
        models.append({"id": identity, "model": target["model"], "label": target["label"],
                       "host": urlsplit(target["base"]).hostname or "",
                       "referenceAllowed": not _is_token_plan(target["base"]),
                       "priceConflict": conflict, "price": entry or None})
    return {"models": models, "catalog": _summary(_catalog(root))}


def save(root: str, body: Any) -> Dict[str, Any]:
    if not isinstance(body, dict) or set(body) - {"id", "source", "provider", "model", "rates", "catalogAt"}:
        raise _Error("invalid", "定价配置包含无效字段")
    identity = body.get("id")
    targets = _targets(root)
    target = targets.get(identity) if isinstance(identity, str) else None
    if target is None:
        raise _Error("pricing.model_missing", "该连接或模型已变更，请刷新后再试", 409)
    key = target["key"]
    if key == target["model"]:
        raise _Error("invalid", "连接地址无效")
    source = body.get("source")
    with _LOCK:
        entries = _entries(root)
        if source == "clear":
            entries.pop(key, None)
        elif source == "manual":
            rate = prices.rates(body.get("rates"))
            if rate is None:
                raise _Error("pricing.invalid_rate", "请输入有效的输入和输出价格")
            entries[key] = {"source": "manual", "rates": rate, "updatedAt": _timestamp()}
        elif source == "models.dev":
            provider, model = body.get("provider"), body.get("model")
            if not isinstance(provider, str) or not isinstance(model, str):
                raise _Error("invalid", "请选择参考价格的提供商和模型")
            if _is_token_plan(target["base"]):
                raise _Error("pricing.token_plan", "套餐额度单独计量，不能导入按量美元价格")
            if (entries.get(key) or {}).get("source") == "manual" or key in _endpoint_rates(targets):
                raise _Error("pricing.manual_override", "当前有手动价格，请先移除手动价格")
            snapshot = _catalog(root)
            if not snapshot.get("updatedAt") or snapshot["updatedAt"] != body.get("catalogAt"):
                raise _Error("pricing.catalog_changed", "目录已更新，请重新选择参考价", 409)
            row = ((snapshot.get("providers") or {}).get(provider, {}).get("models") or {}).get(model)
            if row is None:
                raise _Error("pricing.reference_missing", "本地目录没有这个参考价格", 409)
            entries[key] = {"source": "models.dev", "provider": provider, "model": model,
                            "catalogAt": snapshot.get("updatedAt"), "rates": row["rates"], "updatedAt": _timestamp()}
        else:
            raise _Error("invalid", "请选择手动价格或目录参考价")
        try:
            _write(state_dir(root) / prices.PRICE_LEDGER, {"entries": entries})
        except OSError as error:
            raise _Error("pricing.storage", "无法在这台机器保存模型价格", 409) from error
    return view(root)
