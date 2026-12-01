"""模型备用中转与故障熔断切换（Framework Review 8.2）。

当常驻主机配置了备用 OpenAI 兼容端点时，主端点出现连接失败、超时或暂时性 429/5xx 故障
可自动切到备用端点，避免主中转抖动导致对话、巡检、早晚报和小组同时中断：

- ``VORTOONE_LLM_FALLBACK_URL``：备用 OpenAI 兼容端点地址（http/https；不设 = 完全关闭，零开销）；
- ``VORTOONE_LLM_FALLBACK_KEY``：备用端点密钥（子进程沙箱默认剥离；不设时本机回环用占位符，远程回退 OPENAI_API_KEY）；
- ``VORTOONE_LLM_FALLBACK_MODEL``：可选，切到备用端点时覆盖使用的模型名（不设则沿用请求模型）；
- ``VORTOONE_LLM_FAILOVER_THRESHOLD``：连续失败多少次打开熔断器直走备用（默认 3，下限 1）；
- ``VORTOONE_LLM_FAILOVER_COOLDOWN_SEC``：熔断打开后停留在备用端点的冷却秒数（默认 300，下限 5），到期后重新探测主端点。

安全边界：
- 仅对连接/超时/暂时性 HTTP 状态（408/409/429/500/502/503/504）切换；
- 绝不对花费总闸拦截（``SpendingCapExceeded``）、内容过滤（``ProviderContentFiltered``）、
  取消（``CancelledError``）或 400/401/403/404 永久错误静默改发备用端点；
- 仅作用于默认跟随端点的客户端；显式 ``use_endpoint`` 点名的专属供应商不被改路由；
- ``failover_status()`` 只暴露脱敏后的主机名与计数，永不暴露密钥。
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlsplit

from src.llm.providers import LOCAL_MODEL_PLACEHOLDER, direct_keyless_endpoint

logger = logging.getLogger(__name__)

ENV_FALLBACK_URL = "VORTOONE_LLM_FALLBACK_URL"
ENV_FALLBACK_KEY = "VORTOONE_LLM_FALLBACK_KEY"
ENV_FALLBACK_MODEL = "VORTOONE_LLM_FALLBACK_MODEL"
ENV_THRESHOLD = "VORTOONE_LLM_FAILOVER_THRESHOLD"
ENV_COOLDOWN_SEC = "VORTOONE_LLM_FAILOVER_COOLDOWN_SEC"

DEFAULT_THRESHOLD = 3
DEFAULT_COOLDOWN_SEC = 300.0
_MIN_COOLDOWN_SEC = 5.0
_TRANSIENT_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504})

_LOCK = threading.Lock()
_consecutive_failures: int = 0
_failover_count: int = 0
_open_until: float = 0.0
_last_error: Optional[str] = None


@dataclass(frozen=True)
class FallbackTarget:
    base_url: str
    api_key: str
    model: Optional[str] = None


def _parse_threshold() -> int:
    raw = os.getenv(ENV_THRESHOLD, "").strip()
    if not raw:
        return DEFAULT_THRESHOLD
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_THRESHOLD
    return max(1, value)


def _parse_cooldown() -> float:
    raw = os.getenv(ENV_COOLDOWN_SEC, "").strip()
    if not raw:
        return DEFAULT_COOLDOWN_SEC
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_COOLDOWN_SEC
    if value < _MIN_COOLDOWN_SEC:
        return _MIN_COOLDOWN_SEC
    return value


def _safe_host(url: str) -> str:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if not host:
            return ""
        return f"{parsed.scheme}://{host}" + (f":{parsed.port}" if parsed.port else "")
    except ValueError:
        return ""


def configured_fallback(primary_base_url: str = "") -> Optional[FallbackTarget]:
    """读取已配置的备用端点；未配置、格式非法或与主端点地址相同时返回 None。"""
    url = os.getenv(ENV_FALLBACK_URL, "").strip().rstrip("/")
    if not url:
        return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        logger.warning("备用模型端点地址格式无效，已忽略")
        return None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        logger.warning("备用模型端点地址必须为 http/https，已忽略")
        return None
    if primary_base_url and url == primary_base_url.strip().rstrip("/"):
        return None
    key = os.getenv(ENV_FALLBACK_KEY, "").strip()
    if not key:
        key = LOCAL_MODEL_PLACEHOLDER if direct_keyless_endpoint(url) else os.getenv("OPENAI_API_KEY", "").strip()
    model = os.getenv(ENV_FALLBACK_MODEL, "").strip() or None
    return FallbackTarget(base_url=url, api_key=key, model=model)


def _extract_status_code(error: BaseException) -> Optional[int]:
    seen: set[int] = set()
    current: Optional[BaseException] = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        code = getattr(current, "status_code", None)
        if isinstance(code, int):
            return code
        resp = getattr(current, "response", None)
        if resp is not None:
            resp_code = getattr(resp, "status_code", None) or getattr(resp, "status", None)
            if isinstance(resp_code, int):
                return resp_code
        current = current.__cause__ or current.__context__
    return None


def is_failover_eligible(error: BaseException) -> bool:
    """判断异常是否属于主端点基础设施故障（可切备用），排除业务/鉴权/花费熔断错误。"""
    if isinstance(error, (asyncio.CancelledError, KeyboardInterrupt, SystemExit)):
        return False
    from src.llm.spending_cap import SpendingCapExceeded
    if isinstance(error, SpendingCapExceeded):
        return False
    # 内容过滤、SDK 缺失等非端点可用性错误绝不改发备用
    cls_name = type(error).__name__
    if cls_name in {"ProviderContentFiltered", "NativeToolsUnavailable", "EndpointUnavailable"}:
        return False

    status = _extract_status_code(error)
    if status is not None:
        return status in _TRANSIENT_STATUS

    if isinstance(error, (asyncio.TimeoutError, TimeoutError, ConnectionError)):
        return True

    # 兼容可选依赖 aiohttp / httpx / openai 的网络与超时异常，不硬导入
    seen: set[int] = set()
    current: Optional[BaseException] = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        mod = type(current).__module__
        name = type(current).__name__
        if isinstance(current, (asyncio.TimeoutError, TimeoutError, ConnectionError)):
            return True
        if mod.startswith("aiohttp") and "Client" in name:
            return True
        if mod.startswith("httpx") and name in {
            "ConnectError", "ConnectTimeout", "ReadTimeout", "WriteTimeout",
            "PoolTimeout", "RemoteProtocolError", "NetworkError", "TransportError",
        }:
            return True
        if mod.startswith("openai") and name in {
            "APIConnectionError", "APITimeoutError", "InternalServerError", "RateLimitError",
        }:
            return True
        current = current.__cause__ or current.__context__
    return False


def should_use_fallback(primary_base_url: str, *, now: Optional[float] = None) -> Optional[FallbackTarget]:
    """若熔断器当前处于冷却打开状态且存在有效备用端点，直接返回该备用端点。"""
    target = configured_fallback(primary_base_url)
    if target is None:
        return None
    moment = time.monotonic() if now is None else now
    with _LOCK:
        if moment < _open_until:
            return target
    return None


def record_primary_success() -> bool:
    """主端点请求成功：清零连续失败并关闭熔断器。此前处于降级/熔断态时返回 True。"""
    global _consecutive_failures, _open_until, _last_error
    with _LOCK:
        was_degraded = _consecutive_failures > 0 or _open_until > 0.0
        _consecutive_failures = 0
        _open_until = 0.0
        _last_error = None
    if was_degraded:
        logger.info("主模型端点已恢复正常，切回主端点")
    return was_degraded


def record_primary_failure(
    primary_base_url: str,
    error: BaseException,
    *,
    now: Optional[float] = None,
) -> Tuple[Optional[FallbackTarget], bool]:
    """记录一次主端点可切换故障；返回 ``(备用端点, 本次是否刚打开熔断)``。"""
    global _consecutive_failures, _failover_count, _open_until, _last_error
    target = configured_fallback(primary_base_url)
    if target is None:
        return None, False

    moment = time.monotonic() if now is None else now
    threshold = _parse_threshold()
    cooldown = _parse_cooldown()
    status = _extract_status_code(error)
    summary = f"{type(error).__name__} (HTTP {status})" if status is not None else type(error).__name__

    newly_opened = False
    with _LOCK:
        was_open = moment < _open_until
        _consecutive_failures += 1
        _failover_count += 1
        _last_error = summary
        if _consecutive_failures >= threshold:
            _open_until = moment + cooldown
            newly_opened = not was_open

    if newly_opened:
        logger.warning(
            "主模型端点连续失败 %d 次（%s），打开熔断并切至备用端点 %s（冷却 %.0fs）",
            _consecutive_failures,
            summary,
            _safe_host(target.base_url),
            cooldown,
        )
    else:
        logger.warning(
            "主模型端点本次失败（%s），自动切至备用端点 %s 重试一次",
            summary,
            _safe_host(target.base_url),
        )
    return target, newly_opened


def failover_status(*, now: Optional[float] = None) -> Dict[str, Any]:
    """返回只读、无密钥的备用中转状态快照（供 host_health / vc doctor 展示）。"""
    target = configured_fallback()
    moment = time.monotonic() if now is None else now
    with _LOCK:
        remaining = max(0.0, _open_until - moment)
        circuit_open = target is not None and remaining > 0.0
        return {
            "configured": target is not None,
            "fallbackHost": _safe_host(target.base_url) if target is not None else "",
            "fallbackModel": target.model if target is not None else None,
            "circuitOpen": circuit_open,
            "cooldownRemainingSec": int(remaining) if circuit_open else 0,
            "consecutiveFailures": _consecutive_failures,
            "failoverCount": _failover_count,
            "lastError": _last_error,
        }


def reset() -> None:
    """测试用：重置进程内熔断计数与状态。"""
    global _consecutive_failures, _failover_count, _open_until, _last_error
    with _LOCK:
        _consecutive_failures = 0
        _failover_count = 0
        _open_until = 0.0
        _last_error = None
