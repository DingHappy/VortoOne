"""多 Harness 订阅额度与刷新状态汇总（仅面向当前空间 Owner 本人）。

数据分级如实展示（绝不编造百分比）：
1. ``codex``：通过官方 ``personal_codex_usage()`` 实时读取 5 小时 / 周窗口剩余百分比与精确 ``resetsAt``；
2. ``claude-code``：捕获官方 CLI 流事件中的 ``rate_limit_event``（窗口状态 / ``resetsAt`` / 利用率）与每轮 Token/费用；
3. 其它已关联 Harness（OpenCode / Pi / Gemini CLI / Qwen Code / Antigravity / DeepSeek）：统计本机每日调用轮数、
   最近活跃时间以及是否触发 429/限流冷却状态。
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.utils.state_dir import state_dir

_QUOTAS_FILENAME = "harness_quotas.json"
_LIVE_CACHE_TTL_SECONDS = 60.0


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _load_store(workspace_root: str) -> Dict[str, Any]:
    path = state_dir(workspace_root) / _QUOTAS_FILENAME
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_store(workspace_root: str, store: Dict[str, Any]) -> None:
    _atomic_write_json(state_dir(workspace_root) / _QUOTAS_FILENAME, store)


def _window_label(duration_minutes: Optional[int], fallback: str = "") -> str:
    if duration_minutes:
        if duration_minutes >= 24 * 60:
            days = max(1, round(duration_minutes / (24 * 60)))
            return f"{days} 天窗口"
        if duration_minutes >= 60:
            hours = max(1, round(duration_minutes / 60))
            return f"{hours} 小时窗口"
        return f"{duration_minutes} 分钟窗口"
    if fallback == "five_hour":
        return "5 小时窗口"
    if fallback == "seven_day":
        return "7 天窗口"
    return fallback or "订阅窗口"


def _parse_claude_rate_limit_windows(info: Dict[str, Any]) -> List[Dict[str, Any]]:
    """将 Claude Code 的 rate_limit_info 规整为统一 QuotaWindow 列表。"""
    if not isinstance(info, dict) or not info:
        return []
    rate_type = str(info.get("rateLimitType") or info.get("rate_limit_type") or "").strip()
    duration: Optional[int] = None
    if rate_type == "five_hour":
        duration = 300
    elif rate_type == "seven_day":
        duration = 10080

    resets_raw = info.get("resetsAt") or info.get("resets_at")
    resets_at: Optional[int] = None
    if isinstance(resets_raw, (int, float)) and resets_raw > 0:
        resets_at = int(resets_raw)

    remaining: Optional[float] = None
    util = info.get("utilization")
    if isinstance(util, (int, float)) and 0 <= util <= 1:
        remaining = round(max(0.0, (1.0 - float(util)) * 100.0), 1)
    elif isinstance(util, (int, float)) and 1 < util <= 100:
        remaining = round(max(0.0, 100.0 - float(util)), 1)
    elif str(info.get("status") or "").lower() == "rejected":
        remaining = 0.0

    if remaining is None and resets_at is None and not rate_type:
        return []
    return [
        {
            "label": _window_label(duration, rate_type),
            "durationMinutes": duration,
            "remainingPercent": remaining,
            "resetsAt": resets_at,
        }
    ]


def _normalize_entry(entry: Dict[str, Any], today: str) -> Dict[str, Any]:
    out = dict(entry)
    if out.get("todayDate") != today:
        out["todayDate"] = today
        out["turnsToday"] = 0
        out["inputTokensToday"] = 0
        out["outputTokensToday"] = 0
        out["costUsdToday"] = 0.0
    return out


def record_harness_usage(
    workspace_root: str,
    harness_id: str,
    *,
    ok: bool = True,
    usage: Optional[Dict[str, Any]] = None,
    cost_usd: Optional[float] = None,
    rate_limited: bool = False,
    rate_limit_info: Optional[Dict[str, Any]] = None,
    error: Optional[str] = None,
) -> None:
    """记录一次 Harness 调用后的用量、费用与官方限流事件快照。"""
    if not workspace_root or not harness_id:
        return
    today = _today_utc()
    now_iso = _now_iso()
    store = _load_store(workspace_root)
    raw_item = store.get(harness_id)
    entry = _normalize_entry(raw_item if isinstance(raw_item, dict) else {}, today)

    entry["turnsToday"] = int(entry.get("turnsToday") or 0) + 1
    entry["turnsTotal"] = int(entry.get("turnsTotal") or 0) + 1
    entry["lastUsedAt"] = now_iso

    if isinstance(usage, dict):
        in_tok = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
        out_tok = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
        entry["inputTokensToday"] = int(entry.get("inputTokensToday") or 0) + max(0, in_tok)
        entry["outputTokensToday"] = int(entry.get("outputTokensToday") or 0) + max(0, out_tok)
    if isinstance(cost_usd, (int, float)) and cost_usd > 0:
        entry["costUsdToday"] = round(float(entry.get("costUsdToday") or 0.0) + float(cost_usd), 6)

    if rate_limit_info:
        windows = _parse_claude_rate_limit_windows(rate_limit_info)
        if windows:
            entry["windows"] = windows
            entry["source"] = "stream_observed"
            entry["quotaFetchedAt"] = now_iso
        rl_status = str(rate_limit_info.get("status") or "").lower()
        if rl_status == "rejected":
            rate_limited = True
        elif rl_status in ("allowed_warning", "warning"):
            entry["rateLimitStatus"] = "warning"

    if rate_limited:
        entry["rateLimitStatus"] = "rate_limited"
        entry["lastRateLimitedAt"] = now_iso
        entry["lastError"] = (error or "已达到订阅额度上限")[:240]
    elif ok:
        if entry.get("rateLimitStatus") == "rate_limited":
            entry["rateLimitStatus"] = "ok"
        entry["lastError"] = None
    elif error:
        entry["lastError"] = str(error)[:240]

    store[harness_id] = entry
    _save_store(workspace_root, store)


def _derive_status(
    windows: List[Dict[str, Any]],
    recorded_status: str,
    now_ts: float,
    balance: Optional[Dict[str, Any]] = None,
) -> str:
    if recorded_status == "rate_limited":
        return "rate_limited"
    if isinstance(balance, dict):
        if balance.get("isAvailable") is False:
            return "rate_limited"
        entries = balance.get("entries") or []
        if entries:
            any_healthy = False
            any_positive = False
            for item in entries:
                try:
                    val = float(item.get("totalBalance") or 0)
                except (TypeError, ValueError):
                    val = 0.0
                if val > 0:
                    any_positive = True
                currency = str(item.get("currency") or "").upper()
                low_threshold = 5.0 if currency == "CNY" else 1.0
                if val >= low_threshold:
                    any_healthy = True
            if not any_positive:
                return "rate_limited"
            if not any_healthy:
                return "warning"
    min_rem: Optional[float] = None
    for w in windows:
        rem = w.get("remainingPercent")
        resets_at = w.get("resetsAt")
        if isinstance(resets_at, (int, float)) and resets_at <= now_ts:
            continue
        if isinstance(rem, (int, float)):
            min_rem = float(rem) if min_rem is None else min(min_rem, float(rem))
    if min_rem is not None:
        if min_rem <= 0:
            return "rate_limited"
        if min_rem <= 20:
            return "warning"
    if recorded_status == "warning":
        return "warning"
    return "ok"


def _resolve_deepseek_api_key() -> str:
    try:
        from src.agents.backends import deepseek_harness as dsh

        preferred, options = dsh._official_credentials()
        if preferred is not None and preferred.key:
            return preferred.key
        for cred in options:
            if cred.key:
                return cred.key
    except Exception:
        return ""
    return ""


async def fetch_deepseek_balance(api_key: str = "") -> Optional[Dict[str, Any]]:
    """调用 DeepSeek 官方 /user/balance 查询账户剩余余额（仅返回脱敏后的币种与金额）。"""
    import httpx

    key = api_key or await asyncio.to_thread(_resolve_deepseek_api_key)
    if not key:
        return None
    async with httpx.AsyncClient(timeout=6.0) as client:
        resp = await client.get(
            "https://api.deepseek.com/user/balance",
            headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
        )
    if resp.status_code != 200:
        raise RuntimeError(f"DeepSeek 余额接口返回 HTTP {resp.status_code}")
    data = resp.json()
    if not isinstance(data, dict):
        raise RuntimeError("DeepSeek 余额接口返回格式异常")
    entries: List[Dict[str, str]] = []
    for raw in data.get("balance_infos") or []:
        if not isinstance(raw, dict):
            continue
        currency = str(raw.get("currency") or "").strip().upper()
        total = str(raw.get("total_balance") or "0").strip()
        if not currency:
            continue
        entries.append(
            {
                "currency": currency,
                "totalBalance": total,
                "grantedBalance": str(raw.get("granted_balance") or "0").strip(),
                "toppedUpBalance": str(raw.get("topped_up_balance") or "0").strip(),
            }
        )
    return {
        "isAvailable": bool(data.get("is_available", False)),
        "entries": entries,
    }


async def collect_owner_harness_quotas(
    workspace_root: str,
    *,
    refresh: bool = False,
) -> Dict[str, Any]:
    """汇总当前空间 Owner 权限下所有已关联外部 Harness 的订阅额度与刷新状态。"""
    from src.agents.harness_registry import inspect_all_harnesses
    from src.agents.personal_codex_usage import PersonalCodexUsageUnavailable, personal_codex_usage

    now_ts = time.time()
    today = _today_utc()
    all_payload = await inspect_all_harnesses()
    deepseek_key = await asyncio.to_thread(_resolve_deepseek_api_key)
    store = _load_store(workspace_root)
    store_dirty = False
    items: List[Dict[str, Any]] = []

    for h in all_payload.get("harnesses", []):
        hid = str(h.get("id") or "")
        ready = bool(h.get("ready"))
        raw_entry = store.get(hid) if isinstance(store.get(hid), dict) else None
        has_deepseek_key = hid == "deepseek-harness" and bool(deepseek_key)
        # 只展示已关联就绪的引擎、已配置官方 API Key 的 DeepSeek，或已有本机调用/限流记录的引擎
        if not ready and not has_deepseek_key and raw_entry is None:
            continue

        entry = _normalize_entry(raw_entry or {}, today)
        windows: List[Dict[str, Any]] = list(entry.get("windows") or [])
        balance: Optional[Dict[str, Any]] = entry.get("balance") if isinstance(entry.get("balance"), dict) else None
        source = str(entry.get("source") or "local_telemetry")
        probe_error: Optional[str] = None

        if hid == "codex" and ready:
            last_probe_ts = float(entry.get("liveProbeTs") or 0.0)
            should_probe = refresh or (now_ts - last_probe_ts > _LIVE_CACHE_TTL_SECONDS) or not windows
            if should_probe:
                try:
                    live = await asyncio.to_thread(personal_codex_usage)
                    windows = [
                        {
                            "label": _window_label(w.get("durationMinutes")),
                            "durationMinutes": w.get("durationMinutes"),
                            "remainingPercent": w.get("remainingPercent"),
                            "resetsAt": w.get("resetsAt"),
                        }
                        for w in live.get("windows", [])
                    ]
                    source = "official_live"
                    entry["windows"] = windows
                    entry["source"] = source
                    entry["liveProbeTs"] = now_ts
                    entry["quotaFetchedAt"] = _now_iso()
                    store[hid] = entry
                    store_dirty = True
                except PersonalCodexUsageUnavailable as exc:
                    probe_error = str(exc)
                except Exception:
                    probe_error = "暂时无法读取 Codex 实时额度窗口"

        if hid == "deepseek-harness" and has_deepseek_key:
            last_probe_ts = float(entry.get("liveProbeTs") or 0.0)
            should_probe = refresh or (now_ts - last_probe_ts > _LIVE_CACHE_TTL_SECONDS) or balance is None
            if should_probe:
                try:
                    live_bal = await fetch_deepseek_balance(deepseek_key)
                    if live_bal is not None:
                        balance = live_bal
                        source = "official_balance"
                        entry["balance"] = balance
                        entry["source"] = source
                        entry["liveProbeTs"] = now_ts
                        entry["quotaFetchedAt"] = _now_iso()
                        store[hid] = entry
                        store_dirty = True
                except Exception as exc:
                    probe_error = str(exc)[:180]

        status = _derive_status(windows, str(entry.get("rateLimitStatus") or "ok"), now_ts, balance=balance)
        if source == "official_live":
            note_zh = "已连接 ChatGPT 官方额度窗口（支持实时刷新）"
            note_en = "Connected to official ChatGPT quota windows (live refresh)"
        elif source == "official_balance":
            note_zh = "已连接 DeepSeek 官方账户余额接口（按量计费 · 支持实时刷新）"
            note_en = "Connected to official DeepSeek account balance API (pay-as-you-go · live refresh)"
        elif source == "stream_observed":
            note_zh = "已捕获官方限流窗口与刷新时间（随对话自动更新）"
            note_en = "Captured official rate-limit window & reset time from recent runs"
        elif hid == "claude-code":
            note_zh = "首次对话后将自动捕获 Claude Code 官方限流窗口与刷新时间"
            note_en = "Will capture Claude Code official rate-limit window after next run"
        else:
            note_zh = "该平台未开放剩余百分比接口，当前展示本机调用统计与限流告警"
            note_en = "Vendor does not expose remaining %; showing local usage & rate-limit state"

        items.append(
            {
                "harnessId": hid,
                "name": str(h.get("name") or hid),
                "vendor": str(h.get("vendor") or ""),
                "ready": ready or has_deepseek_key,
                "status": status,
                "source": source,
                "windows": windows,
                "balance": balance,
                "turnsToday": int(entry.get("turnsToday") or 0),
                "turnsTotal": int(entry.get("turnsTotal") or 0),
                "inputTokensToday": int(entry.get("inputTokensToday") or 0),
                "outputTokensToday": int(entry.get("outputTokensToday") or 0),
                "costUsdToday": float(entry.get("costUsdToday") or 0.0),
                "lastUsedAt": entry.get("lastUsedAt"),
                "lastRateLimitedAt": entry.get("lastRateLimitedAt"),
                "quotaFetchedAt": entry.get("quotaFetchedAt"),
                "noteZh": note_zh,
                "noteEn": note_en,
                "probeError": probe_error,
            }
        )

    if store_dirty:
        _save_store(workspace_root, store)

    return {
        "updatedAt": _now_iso(),
        "items": items,
    }
