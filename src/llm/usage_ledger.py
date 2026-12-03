"""每天的模型用量台账：按来源（对话、早晚报、Codex 判断……）累计调用次数和 token。

只记数字，不记提示词或回复。早报据此附一行「昨天用了多少」，巡检据此在某天用量暴涨时提醒一次，
免得哪个后台任务失控、悄悄把额度烧光。

文件在 `~/.vortoone/usage/daily.json`（`VORTOONE_USAGE_DIR` 可改），同机多个进程共用，写时加文件锁；
只留最近 60 天。记账失败不影响模型调用。
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, Iterator, Optional
from src.utils.state_dir import home_state_dir

logger = logging.getLogger(__name__)

DEFAULT_SOURCE = "对话"
KEEP_DAYS = 60
BASELINE_DAYS = 7
RUNAWAY_FLOOR = 2_000_000        # 一天低于这么多 token 不算失控，免得平时很闲的日子稍多一点就报
RUNAWAY_FACTOR = 3               # 比前 7 天日均多这么多倍才算

_source: "contextvars.ContextVar[str]" = contextvars.ContextVar("vc_usage_source", default="")
_receipts: contextvars.ContextVar = contextvars.ContextVar('usage_record_receipts', default=None)


@contextmanager
def recording_receipts():
    """Trusted budget adapters may stop on missing accounting; ordinary callers keep best effort."""
    result = []
    token = _receipts.set(result)
    try:
        yield result
    finally:
        _receipts.reset(token)


@contextmanager
def usage_source(label: str) -> Iterator[None]:
    """这段代码里的模型调用记到 label 名下（没标的算「对话」）。"""
    token = _source.set(label)
    try:
        yield
    finally:
        _source.reset(token)


def current_source() -> str:
    """当前上下文的模型调用来源标签（未标时返回默认「对话」）。"""
    return _source.get() or DEFAULT_SOURCE


def _path() -> Path:
    return Path(os.getenv("VORTOONE_USAGE_DIR") or home_state_dir() / "usage") / "daily.json"


def _read(path: Path) -> Dict[str, Dict[str, Dict[str, int]]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def record(prompt_tokens: int, completion_tokens: int, cached_tokens: int = 0, *,
           source: Optional[str] = None, today: Optional[date] = None, model: str = "",
           cache_write_tokens: int = 0) -> None:
    """Record a call with cache reads and writes included in prompt_tokens."""
    day = (today or date.today()).isoformat()
    path = _path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path.parent / ".lock", "a", encoding="utf-8") as lock:
            try:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)
            except ImportError:      # 非 POSIX：不加锁，最多偶尔少记一笔
                pass
            data = _read(path)
            bucket = data.setdefault(day, {}).setdefault(source or _source.get() or DEFAULT_SOURCE,
                                                         {"calls": 0, "prompt": 0, "completion": 0, "cached": 0})
            prompt = max(0, int(prompt_tokens or 0))
            completion = max(0, int(completion_tokens or 0))
            cached = max(0, min(int(cached_tokens or 0), prompt))
            written = max(0, min(int(cache_write_tokens or 0), prompt - cached))
            bucket["calls"] = int(bucket.get("calls", 0)) + 1
            bucket["prompt"] = int(bucket.get("prompt", 0)) + prompt
            bucket["completion"] = int(bucket.get("completion", 0)) + completion
            bucket["cached"] = int(bucket.get("cached", 0)) + cached
            if written:
                bucket["cache_write"] = int(bucket.get("cache_write", 0)) + written
            if model:                # 按模型再分一层：用量页按登记的价格折成美元（旧版本只看上面四个数，不受影响）
                name = str(model)[:200 if model.startswith("endpoint:") else 160]
                models: Dict[str, Dict[str, int]] = bucket.setdefault("models", {})  # type: ignore[arg-type, assignment]
                if name in models or len(models) < 20:
                    row = models.setdefault(name, {"calls": 0, "prompt": 0, "completion": 0, "cached": 0})
                    row["calls"] += 1
                    row["prompt"] += prompt
                    row["completion"] += completion
                    row["cached"] += cached
                    if written:
                        row["cache_write"] = row.get("cache_write", 0) + written
            cutoff = (date.fromisoformat(day) - timedelta(days=KEEP_DAYS)).isoformat()
            data = {key: value for key, value in data.items() if key >= cutoff}
            tmp = path.with_name(".daily.json.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, sort_keys=True)
            os.replace(tmp, path)
        if _receipts.get() is not None:
            _receipts.get().append(True)
    except (OSError, ValueError, TypeError) as error:
        logger.debug("用量台账没记上：%s", type(error).__name__)
        if _receipts.get() is not None:
            _receipts.get().append(False)


def day_usage(day: date, *, strict: bool = False) -> Dict[str, Dict[str, int]]:
    """某天各来源的用量。"""
    if strict:
        path = _path()
        if path.is_symlink():
            raise ValueError('用量台账不可核对')
        if not path.exists():
            if path.parent.exists() and not path.parent.is_dir():
                raise ValueError('用量台账目录不可读取')
            return {}
        if path.is_symlink() or path.stat().st_size > 8 * 1024 * 1024:
            raise ValueError('用量台账不可核对')
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            raise ValueError('用量台账格式无效')
        sources = data.get(day.isoformat(), {})
        if not isinstance(sources, dict) or any(not isinstance(bucket, dict) or
            any(type(bucket.get(key)) is not int or bucket[key] < 0 for key in ('calls', 'prompt', 'completion', 'cached'))
            for bucket in sources.values()):
            raise ValueError('用量台账数字无效')
    else:
        sources = _read(_path()).get(day.isoformat()) or {}
    return {name: bucket for name, bucket in sources.items() if isinstance(bucket, dict)}


def _tokens(bucket: Dict[str, int]) -> int:
    return int(bucket.get("prompt", 0) or 0) + int(bucket.get("completion", 0) or 0)


def _total(sources: Dict[str, Dict[str, int]]) -> int:
    return sum(_tokens(bucket) for bucket in sources.values())


def _amount(tokens: int) -> str:
    if tokens >= 10_000:
        return f"{tokens / 10_000:.1f} 万".replace(".0 万", " 万")
    return f"{tokens:,}"


def _baseline(day: date) -> Optional[float]:
    """前 7 天里有用量的那些天的日均；不到 3 天的数据就不比。"""
    data = _read(_path())
    totals = [_total(data.get((day - timedelta(days=offset)).isoformat()) or {})
              for offset in range(1, BASELINE_DAYS + 1)]
    used = [value for value in totals if value > 0]
    return sum(used) / len(used) if len(used) >= 3 else None


def summary_line(now: datetime) -> str:
    """早报附的一行：昨天各来源调用次数和 token，按 token 从多到少。没用过就不写。"""
    yesterday = now.date() - timedelta(days=1)
    sources = day_usage(yesterday)
    total = _total(sources)
    if not sources:
        return ""
    calls = sum(int(bucket.get("calls", 0) or 0) for bucket in sources.values())
    parts = [f"{name} {int(bucket.get('calls', 0) or 0)} 次 · {_amount(_tokens(bucket))}"
             for name, bucket in sorted(sources.items(), key=lambda item: _tokens(item[1]), reverse=True)[:4]]
    line = f"🔢 昨天模型用量：{calls} 次，{_amount(total)} token（{'；'.join(parts)}）"
    baseline = _baseline(yesterday)
    if baseline and total >= RUNAWAY_FACTOR * baseline:
        line += f"\n⚠️ 是前 7 天日均的 {total / baseline:.0f} 倍"
    return line


def runaway(now: datetime) -> str:
    """今天到现在的用量已经明显失控：返回一句提醒，否则空串。调用方负责一天只推一次。"""
    today = now.date()
    sources = day_usage(today)
    total = _total(sources)
    baseline = _baseline(today)
    if total < RUNAWAY_FLOOR or (baseline is not None and total < RUNAWAY_FACTOR * baseline):
        return ""
    top, bucket = max(sources.items(), key=lambda item: _tokens(item[1]))
    compared = f"，是前 7 天日均的 {total / baseline:.0f} 倍" if baseline else ""
    return (f"⚠️ 今天模型用量已到 {_amount(total)} token{compared}。"
            f"最多的是「{top}」：{int(bucket.get('calls', 0) or 0)} 次、{_amount(_tokens(bucket))}。"
            "如果不是你在大量使用，可能有后台任务在反复调用，去看一眼。")
