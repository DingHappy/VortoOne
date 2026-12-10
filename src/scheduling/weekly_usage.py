"""每周用量报告的提醒（ADR-038 第 5 节第 13 条）：每周一 9 点后推给所有者一句上周的用量摘要。

摘要由宿主（Web 层）登记的函数给出（调度层不反向导入 Web）；没登记就什么都不做。每个 ISO 周只推一次，
周一整天都可以补；服务停了一整个周一就跳过这一周。摘要为空（上周没人用）也不推。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Callable, Optional

logger = logging.getLogger(__name__)

Composer = Callable[[str], str]
_composer: Optional[Composer] = None
STATE_KEY = "weekly_usage"
HOUR = 9


def set_weekly_usage_composer(composer: Optional[Composer]) -> None:
    global _composer
    _composer = composer


async def patrol(ctx) -> None:
    composer = _composer
    if composer is None or ctx.now.weekday() != 0 or ctx.now.hour < HOUR:
        return
    year, week, _ = ctx.now.isocalendar()
    key = f"{year}-W{week:02d}"
    if ctx.state.get(STATE_KEY) == key:
        return
    try:
        text = await asyncio.to_thread(composer, ctx.root)
    except Exception:  # noqa: BLE001 —— 读不出来：这周不报，不反复重试刷屏
        logger.warning("每周用量报告没整理出来", exc_info=True)
        text = ""
    ctx.state[STATE_KEY] = key
    if text:
        await ctx.notify(text)


__all__ = ["patrol", "set_weekly_usage_composer"]
