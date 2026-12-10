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
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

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
            _note_expired(entry, time.time())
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
        # 记录本次限流预计刷新时间，便于到期后主动向 Owner 发出恢复提醒
        resets_candidates = [
            int(w["resetsAt"])
            for w in (entry.get("windows") or [])
            if isinstance(w, dict) and isinstance(w.get("resetsAt"), (int, float)) and w["resetsAt"] > time.time()
        ]
        if resets_candidates:
            entry["rateLimitedResetsAt"] = min(resets_candidates)
        entry.pop("recoveredAt", None)
    elif ok:
        if entry.get("rateLimitStatus") == "rate_limited":
            entry["rateLimitStatus"] = "ok"
            entry["recoveredAt"] = now_iso
            entry.pop("rateLimitedResetsAt", None)
        entry["lastError"] = None
    elif error:
        entry["lastError"] = str(error)[:240]

    store[harness_id] = entry
    _save_store(workspace_root, store)
    _record_in_ledger(harness_id, usage)


def _record_in_ledger(harness_id: str, usage: Optional[Dict[str, Any]]) -> None:
    """频道里 agent 的外部 harness 回合也记进每日用量台账（来源是那件事的 ``staff:…``），这样按频道、按角色
    能看到它用了多少（ADR-038 第 5 节第 13 条）。模型名 ``harness:<引擎>`` 不在价格表里：订阅只记 token，不算钱。
    别的场合（主助理换成外部 harness 等）不记，免得改变主要聊天的用量口径。"""
    from src.llm.usage_ledger import current_source, record
    if not current_source().startswith("staff:"):
        return
    usage = usage if isinstance(usage, dict) else {}
    record(int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0),
           int(usage.get("output_tokens") or usage.get("completion_tokens") or 0),
           model=f"harness:{harness_id}")


MAX_EXPIRED = 60


def _note_expired(entry: Dict[str, Any], now: float) -> None:
    """换新窗口之前：旧窗口已经过了刷新时间还剩多少，就是到点作废的那部分（每周用量报告里显示）。"""
    expired = [item for item in (entry.get("expired") or []) if isinstance(item, dict)]
    seen = {(item.get("label"), item.get("resetsAt")) for item in expired}
    for window in entry.get("windows") or []:
        if not isinstance(window, dict):
            continue
        left, resets = window.get("remainingPercent"), window.get("resetsAt")
        if (isinstance(left, (int, float)) and left > 0 and isinstance(resets, (int, float)) and resets <= now
                and (window.get("label"), resets) not in seen):
            expired.append({"label": str(window.get("label") or ""), "resetsAt": float(resets),
                            "remainingPercent": float(left)})
    if expired:
        entry["expired"] = expired[-MAX_EXPIRED:]


def expired_windows(workspace_root: str, since_ts: float) -> Dict[str, List[Dict[str, Any]]]:
    """引擎 → since_ts 之后到点作废的窗口（还剩多少百分比）。只读本机台账。"""
    out: Dict[str, List[Dict[str, Any]]] = {}
    for harness_id, raw in _load_store(workspace_root).items():
        if not isinstance(raw, dict):
            continue
        probe = {"expired": list(raw.get("expired") or []), "windows": raw.get("windows") or []}
        _note_expired(probe, time.time())           # 还没被新窗口替换、但已经过了刷新时间的也算
        hits = [item for item in probe.get("expired") or []
                if isinstance(item, dict) and isinstance(item.get("resetsAt"), (int, float)) and item["resetsAt"] >= since_ts]
        if hits:
            out[harness_id] = hits
    return out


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


def _resolve_api_provider_credentials() -> Dict[str, Tuple[str, str]]:
    """从环境变量和桌面端已保存模型端点中识别 OpenRouter / Moonshot / SiliconFlow 的官方 Key 与 Host。"""
    found: Dict[str, Tuple[str, str]] = {}

    def _put(pid: str, key: str, host: str) -> None:
        clean = (key or "").strip()
        if clean and clean != "not-required" and pid not in found:
            found[pid] = (clean, host)

    _put("openrouter", os.getenv("OPENROUTER_API_KEY", ""), "openrouter.ai")
    _put("moonshot", os.getenv("MOONSHOT_API_KEY", "") or os.getenv("KIMI_API_KEY", ""), "api.moonshot.cn")
    _put("siliconflow", os.getenv("SILICONFLOW_API_KEY", ""), "api.siliconflow.cn")

    try:
        from src.llm import desktop_models

        _, models = desktop_models.saved()
        for m in models:
            host = urlsplit(m.base_url).netloc.lower()
            if host == "openrouter.ai" or host.endswith(".openrouter.ai"):
                _put("openrouter", m.api_key, "openrouter.ai")
            elif host in ("api.moonshot.cn", "api.moonshot.ai"):
                _put("moonshot", m.api_key, host)
            elif host in ("api.siliconflow.cn", "api.siliconflow.com"):
                _put("siliconflow", m.api_key, host)
    except Exception:
        pass
    return found


async def fetch_provider_balance(provider_id: str, api_key: str, host: str) -> Optional[Dict[str, Any]]:
    """查询 OpenRouter / Moonshot (Kimi) / SiliconFlow 官方实时余额（仅返回脱敏币种与金额）。"""
    import httpx

    if not api_key:
        return None
    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
    async with httpx.AsyncClient(timeout=6.0) as client:
        if provider_id == "openrouter":
            resp = await client.get("https://openrouter.ai/api/v1/credits", headers=headers)
            if resp.status_code != 200:
                raise RuntimeError(f"OpenRouter 余额接口返回 HTTP {resp.status_code}")
            body = resp.json()
            data = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else body
            if not isinstance(data, dict):
                raise RuntimeError("OpenRouter 余额接口返回格式异常")
            total_credits = float(data.get("total_credits") or 0.0)
            total_usage = float(data.get("total_usage") or 0.0)
            remaining = max(0.0, total_credits - total_usage)
            return {
                "isAvailable": remaining > 0,
                "entries": [
                    {
                        "currency": "USD",
                        "totalBalance": f"{remaining:.2f}",
                        "grantedBalance": "0.00",
                        "toppedUpBalance": f"{remaining:.2f}",
                    }
                ],
            }

        if provider_id == "moonshot":
            base_host = host if host in ("api.moonshot.cn", "api.moonshot.ai") else "api.moonshot.cn"
            resp = await client.get(f"https://{base_host}/v1/users/me/balance", headers=headers)
            if resp.status_code != 200:
                raise RuntimeError(f"Moonshot 余额接口返回 HTTP {resp.status_code}")
            body = resp.json()
            data = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else body
            if not isinstance(data, dict):
                raise RuntimeError("Moonshot 余额接口返回格式异常")
            avail = float(data.get("available_balance") or 0.0)
            cash = float(data.get("cash_balance") or 0.0)
            voucher = float(data.get("voucher_balance") or 0.0)
            currency = "USD" if base_host.endswith(".ai") else "CNY"
            return {
                "isAvailable": avail > 0,
                "entries": [
                    {
                        "currency": currency,
                        "totalBalance": f"{avail:.2f}",
                        "grantedBalance": f"{voucher:.2f}",
                        "toppedUpBalance": f"{cash:.2f}",
                    }
                ],
            }

        if provider_id == "siliconflow":
            base_host = host if host in ("api.siliconflow.cn", "api.siliconflow.com") else "api.siliconflow.cn"
            resp = await client.get(f"https://{base_host}/v1/user/info", headers=headers)
            if resp.status_code != 200:
                raise RuntimeError(f"SiliconFlow 余额接口返回 HTTP {resp.status_code}")
            body = resp.json()
            data = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else body
            if not isinstance(data, dict):
                raise RuntimeError("SiliconFlow 余额接口返回格式异常")
            total = float(data.get("totalBalance") or data.get("balance") or 0.0)
            charge = float(data.get("chargeBalance") or 0.0)
            gift = max(0.0, float(data.get("balance") or 0.0))
            currency = "USD" if base_host.endswith(".com") else "CNY"
            return {
                "isAvailable": total > 0,
                "entries": [
                    {
                        "currency": currency,
                        "totalBalance": f"{total:.2f}",
                        "grantedBalance": f"{gift:.2f}",
                        "toppedUpBalance": f"{charge:.2f}",
                    }
                ],
            }
    return None


_API_PROVIDER_META: Tuple[Tuple[str, str, str], ...] = (
    ("openrouter", "OpenRouter", "OpenRouter"),
    ("moonshot", "Moonshot (Kimi)", "Moonshot AI"),
    ("siliconflow", "SiliconFlow", "SiliconFlow"),
)


_UNKNOWN_RESET_BLOCK_SECONDS = 3600.0


def harness_block_reason(
    workspace_root: str,
    harness_id: str,
    *,
    name: str = "",
    now_ts: Optional[float] = None,
) -> str:
    """按本机记账判断这个引擎眼下是不是额度用完了；用完返回给人看的原因，否则空串。

    只读台账、不联网。记账里有刷新时间就以它为准；没有刷新时间的限流记录只拦一小时，
    免得一次限流把引擎永久挡住（下一次成功调用也会清掉限流状态）。
    """
    if not workspace_root or not harness_id:
        return ""
    now = time.time() if now_ts is None else float(now_ts)
    raw = _load_store(workspace_root).get(harness_id)
    if not isinstance(raw, dict):
        return ""
    entry = _normalize_entry(raw, _today_utc())
    label = name or harness_id
    windows = [w for w in (entry.get("windows") or []) if isinstance(w, dict)]
    exhausted = [
        w for w in windows
        if isinstance(w.get("remainingPercent"), (int, float)) and float(w["remainingPercent"]) <= 0
        and isinstance(w.get("resetsAt"), (int, float)) and float(w["resetsAt"]) > now
    ]
    resets_at: Optional[float] = None
    if exhausted:
        resets_at = min(float(w["resetsAt"]) for w in exhausted)
    elif entry.get("rateLimitStatus") == "rate_limited":
        recorded = entry.get("rateLimitedResetsAt")
        if isinstance(recorded, (int, float)):
            if float(recorded) <= now:
                return ""
            resets_at = float(recorded)
        else:
            try:
                since = datetime.fromisoformat(str(entry.get("lastRateLimitedAt") or "")).timestamp()
            except ValueError:
                return ""
            if now - since > _UNKNOWN_RESET_BLOCK_SECONDS:
                return ""
    else:
        return ""
    hint = _format_reset_hint_zh(int(resets_at), now) if resets_at else ""
    return f"{label} 的订阅额度用完了" + (f"（{hint}）" if hint else "")


def seat_quota(workspace_root: str, harness_id: str, *, now_ts: Optional[float] = None) -> Dict[str, Any]:
    """排班用（ADR-038 第 5 节第 9 条）：这个引擎眼下能不能用、最先刷新的那个还有剩余的窗口。

    返回 ``{"blocked": 原因或空串, "resetsAt": epoch 秒或 None, "remaining": 百分比或 None}``。只读本机台账。"""
    now = time.time() if now_ts is None else float(now_ts)
    blocked = harness_block_reason(workspace_root, harness_id, now_ts=now)
    raw = _load_store(workspace_root).get(harness_id) if workspace_root else None
    windows = raw.get("windows") if isinstance(raw, dict) else None
    open_windows = [
        w for w in (windows if isinstance(windows, list) else [])
        if isinstance(w, dict) and isinstance(w.get("remainingPercent"), (int, float)) and float(w["remainingPercent"]) > 0
        and isinstance(w.get("resetsAt"), (int, float)) and float(w["resetsAt"]) > now
    ]
    if not open_windows:
        return {"blocked": blocked, "resetsAt": None, "remaining": None}
    soonest = min(open_windows, key=lambda w: float(w["resetsAt"]))
    return {"blocked": blocked, "resetsAt": float(soonest["resetsAt"]), "remaining": float(soonest["remainingPercent"])}


_DEFAULT_RETRY_SECONDS = 1800.0


def estimate_resume_at(workspace_root: str, harness_id: str, *, now_ts: Optional[float] = None) -> float:
    """额度用完的引擎大约什么时候能再用（epoch 秒）：台账里的刷新时间 > Codex 官方窗口 > 30 分钟后再试。"""
    now = time.time() if now_ts is None else float(now_ts)
    candidates: List[float] = []
    raw = _load_store(workspace_root).get(harness_id) if workspace_root else None
    if isinstance(raw, dict):
        recorded = raw.get("rateLimitedResetsAt")
        if isinstance(recorded, (int, float)) and recorded > now:
            candidates.append(float(recorded))
        for w in raw.get("windows") or []:
            if (isinstance(w, dict) and isinstance(w.get("remainingPercent"), (int, float))
                    and float(w["remainingPercent"]) <= 0
                    and isinstance(w.get("resetsAt"), (int, float)) and float(w["resetsAt"]) > now):
                candidates.append(float(w["resetsAt"]))
    if not candidates and harness_id == "codex":
        from src.agents.personal_codex_usage import PersonalCodexUsageUnavailable, personal_codex_usage

        try:
            for w in personal_codex_usage().get("windows", []):
                rem, resets = w.get("remainingPercent"), w.get("resetsAt")
                if isinstance(rem, (int, float)) and rem <= 0 and isinstance(resets, (int, float)) and resets > now:
                    candidates.append(float(resets))
        except PersonalCodexUsageUnavailable:
            pass
    # 刷新时间点上多等一分钟，免得卡在边界上又被拒一次
    return min(candidates) + 60.0 if candidates else now + _DEFAULT_RETRY_SECONDS


def _format_reset_hint_zh(resets_at: Optional[int], now_ts: float) -> str:
    if not resets_at:
        return ""
    diff = int(resets_at - now_ts)
    if diff <= 0:
        return "即将刷新"
    mins = max(1, (diff + 59) // 60)
    if mins < 60:
        return f"约 {mins} 分钟后刷新"
    hours = mins // 60
    rem_mins = mins % 60
    if hours < 24:
        return f"约 {hours} 小时 {rem_mins} 分后刷新" if rem_mins else f"约 {hours} 小时后刷新"
    days = hours // 24
    rem_hours = hours % 24
    return f"约 {days} 天 {rem_hours} 小时后刷新" if rem_hours else f"约 {days} 天后刷新"


def _build_alerts(items: List[Dict[str, Any]], now_ts: float) -> List[Dict[str, Any]]:
    """根据所有已关联平台的额度窗口与余额，生成面向 Owner 的主动预警列表（仅提醒与等待恢复，不切换模型）。"""
    alerts: List[Dict[str, Any]] = []
    for item in items:
        status = str(item.get("status") or "ok")
        if status not in ("warning", "rate_limited"):
            continue
        name = str(item.get("name") or item.get("harnessId") or "")
        hid = str(item.get("harnessId") or "")
        bal = item.get("balance")
        windows = item.get("windows") or []

        if isinstance(bal, dict) and bal.get("entries"):
            e0 = bal["entries"][0]
            sym = "¥" if e0.get("currency") == "CNY" else "$" if e0.get("currency") == "USD" else f"{e0.get('currency')} "
            total = e0.get("totalBalance", "0")
            if status == "rate_limited":
                msg_zh = f"{name} 账户余额已耗尽（{sym}{total}），请充值后继续使用"
                msg_en = f"{name} balance exhausted ({sym}{total}); top up to resume"
            else:
                msg_zh = f"{name} 账户余额偏低（剩余 {sym}{total}），建议留意充值"
                msg_en = f"{name} balance is low ({sym}{total} remaining)"
            alerts.append(
                {
                    "harnessId": hid,
                    "name": name,
                    "severity": status,
                    "resetsAt": None,
                    "messageZh": msg_zh,
                    "messageEn": msg_en,
                }
            )
            continue

        # 找最紧迫的订阅窗口
        chosen_win: Optional[Dict[str, Any]] = None
        for w in windows:
            if isinstance(w.get("remainingPercent"), (int, float)):
                if chosen_win is None or float(w["remainingPercent"]) < float(chosen_win["remainingPercent"]):
                    chosen_win = w
        resets_at = chosen_win.get("resetsAt") if isinstance(chosen_win, dict) else None
        reset_zh = _format_reset_hint_zh(resets_at if isinstance(resets_at, int) else None, now_ts)
        win_label = str(chosen_win.get("label") or "订阅窗口") if isinstance(chosen_win, dict) else "订阅窗口"
        rem = chosen_win.get("remainingPercent") if isinstance(chosen_win, dict) else None
        if status == "rate_limited":
            suffix = f"，{reset_zh}" if reset_zh else ""
            msg_zh = f"{name} 已达额度上限{suffix}（等待额度恢复）"
            msg_en = f"{name} reached its rate limit; waiting for quota reset"
        else:
            pct_text = f"仅剩 {round(float(rem))}%" if isinstance(rem, (int, float)) else "接近上限"
            suffix = f"，{reset_zh}" if reset_zh else ""
            msg_zh = f"{name} {win_label}{pct_text}{suffix}"
            msg_en = f"{name} quota is running low"
        alerts.append(
            {
                "harnessId": hid,
                "name": name,
                "severity": status,
                "resetsAt": resets_at if isinstance(resets_at, int) else None,
                "messageZh": msg_zh,
                "messageEn": msg_en,
            }
        )
    return alerts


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
    api_providers = await asyncio.to_thread(_resolve_api_provider_credentials)
    store = _load_store(workspace_root)
    store_dirty = False
    items: List[Dict[str, Any]] = []
    recovered: List[Dict[str, Any]] = []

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

        prev_rl_status = str(entry.get("rateLimitStatus") or "ok")
        rl_resets_at = entry.get("rateLimitedResetsAt")
        # 限流窗口到达刷新时间（或实测窗口/余额恢复为正常），自动解除限流并记录恢复事件
        live_status = _derive_status(windows, "ok", now_ts, balance=balance)
        if prev_rl_status == "rate_limited" and (
            (isinstance(rl_resets_at, (int, float)) and rl_resets_at <= now_ts)
            or (source in ("official_live", "official_balance") and live_status != "rate_limited")
        ):
            entry["rateLimitStatus"] = "ok"
            entry["recoveredAt"] = _now_iso()
            entry.pop("rateLimitedResetsAt", None)
            store[hid] = entry
            store_dirty = True
            prev_rl_status = "ok"

        status = _derive_status(windows, prev_rl_status, now_ts, balance=balance)
        if status == "rate_limited" and prev_rl_status != "rate_limited":
            entry["rateLimitStatus"] = "rate_limited"
            future_resets = [
                int(w["resetsAt"])
                for w in windows
                if isinstance(w.get("resetsAt"), (int, float)) and w["resetsAt"] > now_ts
            ]
            if future_resets:
                entry["rateLimitedResetsAt"] = min(future_resets)
            store[hid] = entry
            store_dirty = True

        rec_at = entry.get("recoveredAt")
        if isinstance(rec_at, str) and rec_at:
            try:
                rec_ts = datetime.fromisoformat(rec_at.replace("Z", "+00:00")).timestamp()
            except ValueError:
                rec_ts = 0.0
            # 最近 30 分钟内的恢复事件保留在 recovered 列表里，供桌面端与 iOS 2.0 弹出恢复提醒
            if now_ts - rec_ts <= 1800:
                display_h = str(h.get("name") or hid)
                recovered.append(
                    {
                        "harnessId": hid,
                        "name": display_h,
                        "recoveredAt": rec_at,
                        "messageZh": f"{display_h} 订阅额度已恢复，可继续之前的任务",
                        "messageEn": f"{display_h} quota has recovered — ready to resume",
                    }
                )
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

    # 附加已保存的第三方按量计费 API 平台余额（OpenRouter / Moonshot / SiliconFlow）
    for pid, display_name, vendor_name in _API_PROVIDER_META:
        cred = api_providers.get(pid)
        raw_entry = store.get(pid) if isinstance(store.get(pid), dict) else None
        if cred is None and raw_entry is None:
            continue
        entry = _normalize_entry(raw_entry or {}, today)
        balance_obj: Optional[Dict[str, Any]] = entry.get("balance") if isinstance(entry.get("balance"), dict) else None
        probe_error = None
        if cred is not None:
            api_key, host = cred
            last_probe_ts = float(entry.get("liveProbeTs") or 0.0)
            should_probe = refresh or (now_ts - last_probe_ts > _LIVE_CACHE_TTL_SECONDS) or balance_obj is None
            if should_probe:
                try:
                    live_bal = await fetch_provider_balance(pid, api_key, host)
                    if live_bal is not None:
                        balance_obj = live_bal
                        entry["balance"] = balance_obj
                        entry["source"] = "official_balance"
                        entry["liveProbeTs"] = now_ts
                        entry["quotaFetchedAt"] = _now_iso()
                        store[pid] = entry
                        store_dirty = True
                except Exception as exc:
                    probe_error = str(exc)[:180]
        status = _derive_status([], str(entry.get("rateLimitStatus") or "ok"), now_ts, balance=balance_obj)
        items.append(
            {
                "harnessId": pid,
                "name": display_name,
                "vendor": vendor_name,
                "ready": cred is not None,
                "status": status,
                "source": "official_balance",
                "windows": [],
                "balance": balance_obj,
                "turnsToday": int(entry.get("turnsToday") or 0),
                "turnsTotal": int(entry.get("turnsTotal") or 0),
                "inputTokensToday": int(entry.get("inputTokensToday") or 0),
                "outputTokensToday": int(entry.get("outputTokensToday") or 0),
                "costUsdToday": float(entry.get("costUsdToday") or 0.0),
                "lastUsedAt": entry.get("lastUsedAt"),
                "lastRateLimitedAt": entry.get("lastRateLimitedAt"),
                "quotaFetchedAt": entry.get("quotaFetchedAt"),
                "noteZh": f"已连接 {display_name} 官方账户余额接口（按量计费 · 支持实时刷新）",
                "noteEn": f"Connected to official {display_name} balance API (pay-as-you-go · live refresh)",
                "probeError": probe_error,
            }
        )

    if store_dirty:
        _save_store(workspace_root, store)

    return {
        "updatedAt": _now_iso(),
        "items": items,
        "alerts": _build_alerts(items, now_ts),
        "recovered": recovered,
    }
