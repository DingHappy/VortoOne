"""全局与后台模型花费总闸（Framework Review 6.1 / 11.3）。

现有成员月度上限（``workflow/usage_month.py``）只拦成员、不拦所有者和后台自动任务；
用量台账的 ``runaway()`` 只是事后提醒一次。本模块在 ``LLMClient._prepare_request``
发出请求之前执行硬熔断，基于跨进程持久化的 ``usage_ledger``（``daily.json``）：

- 全局上限（所有来源合计，含所有者、成员与后台任务）：
  - ``VORTOONE_DAILY_TOKEN_LIMIT``：每日总 token 硬上限（无模型单价也生效）
  - ``VORTOONE_DAILY_USD_LIMIT``：每日美元费用硬上限（本机回环模型不触发）
  - ``VORTOONE_MONTHLY_USD_LIMIT``：自然月 1 日至今美元费用硬上限（本机回环模型不触发）
- 后台独立上限（定时任务、早晚报、巡检、推进目标、自动审核、Codex 判断、任务复盘、专员后台等）：
  - ``VORTOONE_BG_DAILY_TOKEN_LIMIT``：后台每日 token 硬上限
  - ``VORTOONE_BG_DAILY_USD_LIMIT``：后台每日美元费用硬上限（本机回环模型不触发）
  后台触顶后仅熔断后台调用，保留所有者交互对话与成员私人助理通道以便排查处理。

默认全部不设（零磁盘读取、零侵入）；一旦配置了非空值：
- 无法解析、负数或非有限数值均 fail-closed 报错，防止手误配置静默失效；
- 设为 ``0`` 立即阻断，可作紧急停机开关；
- 台账文件损坏或被换成符号链接时同样 fail-closed 拒绝放行。
"""
from __future__ import annotations

import math
import os
import threading
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Dict, Mapping, Optional, Tuple

from src.llm import prices as llm_prices
from src.llm import usage_ledger
from src.llm.providers import local_model_endpoint

_FOREGROUND_EXACT = frozenset({"", usage_ledger.DEFAULT_SOURCE, "对话摘要"})
_PRICE_ROOT_LOCK = threading.Lock()
_PRICE_ROOT: Optional[str] = None


class SpendingCapExceeded(RuntimeError):
    """全局或后台模型花费触达硬上限，本次模型调用已被本地拦截。"""

    def __init__(
        self,
        message: str,
        *,
        scope: str,
        used: float,
        limit: float,
        source: str,
    ) -> None:
        super().__init__(message)
        self.scope = scope
        self.used = used
        self.limit = limit
        self.source = source


class SpendingCapConfigError(SpendingCapExceeded):
    """花费上限环境变量配置无效：fail-closed 阻断调用，避免安全闸静默失效。"""


@dataclass(frozen=True)
class SpendingCaps:
    daily_tokens: Optional[int] = None
    daily_usd: Optional[float] = None
    monthly_usd: Optional[float] = None
    bg_daily_tokens: Optional[int] = None
    bg_daily_usd: Optional[float] = None

    @property
    def active(self) -> bool:
        return any(
            value is not None
            for value in (
                self.daily_tokens,
                self.daily_usd,
                self.monthly_usd,
                self.bg_daily_tokens,
                self.bg_daily_usd,
            )
        )


def set_price_root(root: Optional[str]) -> None:
    """登记当前工作区根目录，供美元总闸读取 ``.vortoone/model_credentials.json`` 单价。"""
    global _PRICE_ROOT
    with _PRICE_ROOT_LOCK:
        _PRICE_ROOT = str(root) if root else None


def _price_root(explicit: Optional[str]) -> str:
    if explicit:
        return explicit
    with _PRICE_ROOT_LOCK:
        if _PRICE_ROOT:
            return _PRICE_ROOT
    return os.getcwd()


def is_background_source(source: str) -> bool:
    """判断用量来源是否属于后台/自动任务。

    采用前台白名单：空串、默认「对话」、「对话摘要」及成员交互私人助理 ``personal:<id>``
    视作前台交互；其余带标签的来源（定时任务、早晚报、巡检、推进目标、自动审核、
    Codex 判断、任务复盘、``staff:*`` 等）一律归入后台上限保护范围。
    """
    label = (source or "").strip()
    if label in _FOREGROUND_EXACT or label.startswith("personal:"):
        return False
    return True


def _parse_int_limit(env_name: str, source: str) -> Optional[int]:
    raw = os.getenv(env_name)
    if raw is None or not raw.strip():
        return None
    text = raw.strip()
    try:
        value = int(text)
    except ValueError as error:
        raise SpendingCapConfigError(
            f"花费总闸配置无效：{env_name}={text!r} 不是非负整数，已按 fail-closed 暂停模型调用",
            scope=env_name,
            used=0.0,
            limit=0.0,
            source=source,
        ) from error
    if value < 0:
        raise SpendingCapConfigError(
            f"花费总闸配置无效：{env_name} 不能为负数（{value}），已按 fail-closed 暂停模型调用",
            scope=env_name,
            used=0.0,
            limit=0.0,
            source=source,
        )
    return value


def _parse_usd_limit(env_name: str, source: str) -> Optional[float]:
    raw = os.getenv(env_name)
    if raw is None or not raw.strip():
        return None
    text = raw.strip()
    try:
        value = float(text)
    except ValueError as error:
        raise SpendingCapConfigError(
            f"花费总闸配置无效：{env_name}={text!r} 不是有效数字，已按 fail-closed 暂停模型调用",
            scope=env_name,
            used=0.0,
            limit=0.0,
            source=source,
        ) from error
    if not math.isfinite(value) or value < 0:
        raise SpendingCapConfigError(
            f"花费总闸配置无效：{env_name} 必须为非负有限数值（{text!r}），已按 fail-closed 暂停模型调用",
            scope=env_name,
            used=0.0,
            limit=0.0,
            source=source,
        )
    return value


def configured_caps(source: str = "") -> SpendingCaps:
    return SpendingCaps(
        daily_tokens=_parse_int_limit("VORTOONE_DAILY_TOKEN_LIMIT", source),
        daily_usd=_parse_usd_limit("VORTOONE_DAILY_USD_LIMIT", source),
        monthly_usd=_parse_usd_limit("VORTOONE_MONTHLY_USD_LIMIT", source),
        bg_daily_tokens=_parse_int_limit("VORTOONE_BG_DAILY_TOKEN_LIMIT", source),
        bg_daily_usd=_parse_usd_limit("VORTOONE_BG_DAILY_USD_LIMIT", source),
    )


def _bucket_tokens(bucket: Mapping[str, Any]) -> int:
    return int(bucket.get("prompt", 0) or 0) + int(bucket.get("completion", 0) or 0)


def _bucket_cost(
    bucket: Mapping[str, Any],
    prices: Dict[str, Tuple[float, float, float]],
) -> Tuple[float, int, int]:
    """返回 ``(已折算美元, 未定价 token, 未定价调用次数)``；缺价格不等于免费。"""
    models_raw = bucket.get("models")
    models: Mapping[str, Any] = models_raw if isinstance(models_raw, dict) else {"": bucket}
    spent = 0.0
    unpriced_tokens = 0
    unpriced_calls = 0
    for model, row in models.items():
        if not isinstance(row, Mapping):
            continue
        prompt = int(row.get("prompt", 0) or 0)
        completion = int(row.get("completion", 0) or 0)
        cached = int(row.get("cached", 0) or 0)
        usd = llm_prices.cost(prices, str(model), prompt, completion, cached) if model else None
        if usd is None:
            unpriced_tokens += prompt + completion
            unpriced_calls += int(row.get("calls", 0) or 0)
        else:
            spent += usd
    return spent, unpriced_tokens, unpriced_calls


def _read_day_strict(day: date, source: str) -> Dict[str, Mapping[str, Any]]:
    try:
        raw = usage_ledger.day_usage(day, strict=True)
    except (OSError, ValueError) as error:
        raise SpendingCapExceeded(
            f"花费总闸已启用，但用量台账无法核对（{error}）；已按 fail-closed 暂停本次模型调用",
            scope="ledger_unreadable",
            used=0.0,
            limit=0.0,
            source=source,
        ) from error
    return {name: bucket for name, bucket in raw.items()}


def _sum_day(
    day: date,
    prices: Dict[str, Tuple[float, float, float]],
    *,
    source: str,
    need_usd: bool,
) -> Tuple[int, float, int, float, int, int]:
    """返回 ``(总 token, 总美元, 后台 token, 后台美元, 未定价 token, 未定价调用数)``。"""
    sources = _read_day_strict(day, source)
    total_tokens = 0
    total_usd = 0.0
    bg_tokens = 0
    bg_usd = 0.0
    unpriced_tokens = 0
    unpriced_calls = 0
    for name, bucket in sources.items():
        tokens = _bucket_tokens(bucket)
        total_tokens += tokens
        is_bg = is_background_source(name)
        if is_bg:
            bg_tokens += tokens
        if need_usd:
            usd, up_tok, up_calls = _bucket_cost(bucket, prices)
            total_usd += usd
            unpriced_tokens += up_tok
            unpriced_calls += up_calls
            if is_bg:
                bg_usd += usd
    return total_tokens, total_usd, bg_tokens, bg_usd, unpriced_tokens, unpriced_calls


def _sum_month_usd(
    today: date,
    prices: Dict[str, Tuple[float, float, float]],
    *,
    source: str,
) -> Tuple[float, int, int]:
    day = today.replace(day=1)
    total_usd = 0.0
    unpriced_tokens = 0
    unpriced_calls = 0
    while day <= today:
        _, usd, _, _, up_tok, up_calls = _sum_day(day, prices, source=source, need_usd=True)
        total_usd += usd
        unpriced_tokens += up_tok
        unpriced_calls += up_calls
        day += timedelta(days=1)
    return total_usd, unpriced_tokens, unpriced_calls


def spending_status(
    *,
    root: Optional[str] = None,
    today: Optional[date] = None,
) -> Dict[str, Any]:
    """返回当前花费总闸状态快照（用于诊断与运维观测，不含任何密钥）。"""
    day = today or date.today()
    caps = configured_caps()
    prices = llm_prices.price_table(_price_root(root))
    day_tokens, day_usd, bg_tokens, bg_usd, day_unpriced, day_unpriced_calls = _sum_day(
        day, prices, source=usage_ledger.current_source(), need_usd=True,
    )
    month_usd, month_unpriced, month_unpriced_calls = _sum_month_usd(
        day, prices, source=usage_ledger.current_source(),
    )
    return {
        "day": day.isoformat(),
        "limits": {
            "dailyTokens": caps.daily_tokens,
            "dailyUsd": caps.daily_usd,
            "monthlyUsd": caps.monthly_usd,
            "bgDailyTokens": caps.bg_daily_tokens,
            "bgDailyUsd": caps.bg_daily_usd,
        },
        "used": {
            "dailyTokens": day_tokens,
            "dailyUsd": round(day_usd, 6),
            "monthlyUsd": round(month_usd, 6),
            "bgDailyTokens": bg_tokens,
            "bgDailyUsd": round(bg_usd, 6),
            "dailyUnpricedTokens": day_unpriced,
            "dailyUnpricedCalls": day_unpriced_calls,
            "monthlyUnpricedTokens": month_unpriced,
            "monthlyUnpricedCalls": month_unpriced_calls,
        },
    }


def check_spending_cap(
    *,
    source: Optional[str] = None,
    base_url: str = "",
    root: Optional[str] = None,
    today: Optional[date] = None,
) -> None:
    """在发出模型请求前核对全局与后台花费硬上限；触顶立即抛出 ``SpendingCapExceeded``。"""
    label = source if source is not None else usage_ledger.current_source()
    caps = configured_caps(label)
    if not caps.active:
        return

    day = today or date.today()
    is_bg = is_background_source(label)
    is_local = bool(base_url) and local_model_endpoint(base_url)

    check_daily_usd = caps.daily_usd is not None and not is_local
    check_bg_usd = caps.bg_daily_usd is not None and is_bg and not is_local
    check_monthly_usd = caps.monthly_usd is not None and not is_local
    need_usd = check_daily_usd or check_bg_usd or check_monthly_usd
    need_day = (
        caps.daily_tokens is not None
        or (caps.bg_daily_tokens is not None and is_bg)
        or check_daily_usd
        or check_bg_usd
    )

    prices: Dict[str, Tuple[float, float, float]] = (
        llm_prices.price_table(_price_root(root)) if need_usd else {}
    )

    if need_day:
        day_tokens, day_usd, bg_tokens, bg_usd, _, _ = _sum_day(
            day, prices, source=label, need_usd=(check_daily_usd or check_bg_usd),
        )
        if caps.daily_tokens is not None and day_tokens >= caps.daily_tokens:
            raise SpendingCapExceeded(
                f"已达到全局每日 token 上限（已用 {day_tokens:,} / 上限 {caps.daily_tokens:,}），"
                "本次模型调用已拦截；请核查后台任务或调高 VORTOONE_DAILY_TOKEN_LIMIT。",
                scope="daily_tokens",
                used=float(day_tokens),
                limit=float(caps.daily_tokens),
                source=label,
            )
        if caps.bg_daily_tokens is not None and is_bg and bg_tokens >= caps.bg_daily_tokens:
            raise SpendingCapExceeded(
                f"后台任务已达到每日 token 上限（来源「{label}」，后台已用 {bg_tokens:,} / 上限 "
                f"{caps.bg_daily_tokens:,}）；后台调用已暂停，交互对话不受影响"
                "（可调整 VORTOONE_BG_DAILY_TOKEN_LIMIT）。",
                scope="background_daily_tokens",
                used=float(bg_tokens),
                limit=float(caps.bg_daily_tokens),
                source=label,
            )
        if check_daily_usd and caps.daily_usd is not None and day_usd >= caps.daily_usd:
            raise SpendingCapExceeded(
                f"已达到全局每日费用上限（已用 ${day_usd:.4f} / 上限 ${caps.daily_usd:.2f}），"
                "本次模型调用已拦截；请核查用量或调高 VORTOONE_DAILY_USD_LIMIT。",
                scope="daily_usd",
                used=day_usd,
                limit=caps.daily_usd,
                source=label,
            )
        if check_bg_usd and caps.bg_daily_usd is not None and bg_usd >= caps.bg_daily_usd:
            raise SpendingCapExceeded(
                f"后台任务已达到每日费用上限（来源「{label}」，后台已用 ${bg_usd:.4f} / 上限 "
                f"${caps.bg_daily_usd:.2f}）；后台调用已暂停，交互对话不受影响"
                "（可调整 VORTOONE_BG_DAILY_USD_LIMIT）。",
                scope="background_daily_usd",
                used=bg_usd,
                limit=caps.bg_daily_usd,
                source=label,
            )

    if check_monthly_usd and caps.monthly_usd is not None:
        month_usd, _, _ = _sum_month_usd(day, prices, source=label)
        if month_usd >= caps.monthly_usd:
            raise SpendingCapExceeded(
                f"已达到全局月度费用上限（本月已用 ${month_usd:.4f} / 上限 ${caps.monthly_usd:.2f}），"
                "本次模型调用已拦截；请核查用量或调高 VORTOONE_MONTHLY_USD_LIMIT。",
                scope="monthly_usd",
                used=month_usd,
                limit=caps.monthly_usd,
                source=label,
            )
