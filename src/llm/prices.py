"""Locally stored estimates in USD per million tokens."""
from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple
from urllib.parse import urlsplit

from src.utils.state_dir import state_dir

Price = Tuple[float, float, float, float]  # input, output, cache read, cache write
PRICE_LEDGER = "model_prices.json"
_ENDPOINT_PREFIX = "endpoint:"


def read_object(path: Path) -> Dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def rates(value: Any) -> Optional[Dict[str, float]]:
    if not isinstance(value, dict) or not {"input", "output"} <= value.keys():
        return None
    result = {}
    for name in ("input", "output", "cacheRead", "cacheWrite"):
        if name not in value:
            continue
        number = value[name]
        if type(number) not in (int, float) or not 0 <= number <= 10000 or not math.isfinite(number):
            return None
        result[name] = float(number)
    return result


def endpoint_model_key(base_url: str, model: str) -> str:
    """Separate calls to different endpoints without storing URLs or credentials in usage."""
    try:
        url = urlsplit(base_url)
        if not url.hostname or url.scheme not in ("https", "http") or not model:
            return model
        port = url.port or (443 if url.scheme == "https" else 80)
    except ValueError:
        return model
    canonical = f"{url.scheme}://{url.hostname}:{port}{url.path.rstrip('/')}"
    digest = hashlib.sha256(canonical.encode()).hexdigest()[:24]
    return f"{_ENDPOINT_PREFIX}{digest}:{model}"


def local_prices(root: str) -> Dict[str, Any]:
    rows = read_object(state_dir(root) / PRICE_LEDGER).get("entries")
    return rows if isinstance(rows, dict) else {}


def _credentials(root: str) -> Any:
    """装好的模型凭据里的列表（文件可能是加密的，见 docs/CREDENTIAL_ENCRYPTION.md）；读不出来当没有。"""
    from src.utils import secret_box
    try:
        data = secret_box.read_json(state_dir(root) / "model_credentials.json")
    except (OSError, ValueError, secret_box.SecretBoxError):
        return None
    return data.get("credentials") if isinstance(data, dict) else None


def price_table(root: str) -> Dict[str, Price]:
    """Read both installed credential shapes and the separate local pricing book."""
    table: Dict[str, Price] = {}
    manual: Dict[str, set[Price]] = defaultdict(set)
    legacy: Dict[str, set[Price]] = defaultdict(set)
    candidates: Dict[str, set[Price]] = defaultdict(set)
    credentials = _credentials(root)
    for item in credentials if isinstance(credentials, list) else []:
        if not isinstance(item, dict) or item.get("status", "active") != "active" or item.get("revokedAt"):
            continue
        endpoint = item.get("endpoint")
        endpoint = endpoint if isinstance(endpoint, dict) else {}
        models = endpoint.get("models", item.get("models"))
        base = endpoint.get("baseURL", "")
        for row in models if isinstance(models, list) else []:
            if not isinstance(row, dict) or not isinstance(model := row.get("id"), str):
                continue
            parsed = rates(row.get("prices"))
            if parsed is None:
                continue
            price = billing_rates(parsed)
            key = endpoint_model_key(base, model) if isinstance(base, str) else model
            if key == model:
                legacy[model].add(price)
            else:
                manual[key].add(price)
    for key, item in local_prices(root).items():
        if not key.startswith(_ENDPOINT_PREFIX) or len(key.split(":", 2)) != 3 or not isinstance(item, dict):
            continue
        parsed = rates(item.get("rates"))
        if parsed is None:
            continue
        # A reference rate never outranks a price already entered by the owner.
        if item.get("source") == "models.dev" and key in manual:
            continue
        price = billing_rates(parsed)
        table[key] = price
    for key, choices in manual.items():
        if len(choices) == 1:
            table.setdefault(key, next(iter(choices)))
    for key in table.keys() | manual.keys():
        model = key.split(":", 2)[2]
        candidates[model].update({table[key]} if key in table else manual[key])
    for model, choices in legacy.items():
        candidates[model].update(choices)
    # Legacy rows without an endpoint can still be estimated with one unambiguous rate.
    for model, choices in candidates.items():
        if len(choices) == 1:
            table[model] = next(iter(choices))
    for model, choices in legacy.items():
        if len(choices) == 1 and model in table:
            table[f"legacy:{model}"] = next(iter(choices))
    return table


def billing_rates(value: Dict[str, float]) -> Price:
    input_rate = value["input"]
    return input_rate, value["output"], value.get("cacheRead", input_rate), value.get("cacheWrite", input_rate)


def cost(table: Mapping[str, Price], model: str, prompt: int, completion: int,
         cached: int = 0, *, cache_write: int = 0) -> Optional[float]:
    """Estimate a charge from prompt tokens inclusive of cache reads and writes."""
    price = table.get(model)
    if price is None and model.startswith(_ENDPOINT_PREFIX):
        _prefix, _sep, rest = model.partition(":")
        _endpoint, sep, name = rest.partition(":")
        if sep:
            price = table.get("legacy:" + name)
    if price is None:
        return None
    cached = max(0, min(cached, prompt))
    cache_write = max(0, min(cache_write, prompt - cached))
    uncached = prompt - cached - cache_write
    input_rate, output_rate, cache_read_rate, cache_write_rate = price
    return (uncached * input_rate + completion * output_rate + cached * cache_read_rate
            + cache_write * cache_write_rate) / 1_000_000


def bucket_cost(bucket: Mapping[str, Any], prices: Mapping[str, Price]) -> Tuple[float, int, int]:
    """Return estimated dollars and usage with no available price."""
    models = bucket.get("models")
    models = models if isinstance(models, dict) else {}
    spent = 0.0
    unpriced_tokens = int(bucket.get("prompt", 0) or 0) + int(bucket.get("completion", 0) or 0)
    unpriced_calls = int(bucket.get("calls", 0) or 0)
    for model, row in models.items():
        if not isinstance(row, dict):
            continue
        prompt = int(row.get("prompt", 0) or 0)
        completion = int(row.get("completion", 0) or 0)
        usd = cost(prices, str(model), prompt, completion, int(row.get("cached", 0) or 0),
                   cache_write=int(row.get("cache_write", 0) or 0))
        if usd is not None:
            spent += usd
            unpriced_tokens -= prompt + completion
            unpriced_calls -= int(row.get("calls", 0) or 0)
    return spent, max(0, unpriced_tokens), max(0, unpriced_calls)
