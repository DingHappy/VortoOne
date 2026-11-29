"""成员的早晚报（ADR-032 第 6 步）：到了和所有者早晚报同样的时间，给每个在册成员整理一份，放进他自己的收件箱。

- 内容由宿主（Web 层）登记的整理函数给出，输入只包含这个成员看得到的记录（他的收件箱、等他决定的、@他的）。
  调度层不反向导入 Web：没登记就什么都不做（命令行单独跑巡检时就是这样）。
- 只放进成员自己的收件箱，不推手机（成员还没有推送通道），也不发给所有者。
- 每个时间槽每人一份：同一个时间槽重跑不会重复（收件箱按键去重）；错过整点两小时内补，再晚不补。
- 整理函数返回空串表示这一次不必报（例如晚报时什么都没有）。
"""
from __future__ import annotations

import inspect
import logging
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

Composer = Callable[[str, str, str], Any]      # (家, 成员 id, 「早报」/「晚报」) → 正文（可以是协程）
_composer: Optional[Composer] = None


def set_member_brief_composer(composer: Optional[Composer]) -> None:
    global _composer
    _composer = composer


def due_slots(now: datetime, times: List[str]) -> Dict[str, str]:
    """此刻该发的时间槽：{键: 「早报」/「晚报」}。与所有者的早晚报同一套时间和补发窗口。"""
    from src.scheduling.assistant_watch import _REPORT_GRACE
    due: Dict[str, str] = {}
    for hhmm in times:
        hour, minute = map(int, hhmm.split(":"))
        slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if slot <= now < slot + _REPORT_GRACE:
            due[f"{slot:%Y-%m-%d} {hhmm}"] = "早报" if hour < 12 else "晚报"
    return due


async def patrol(ctx) -> None:
    from src.scheduling.assistant_watch import report_times
    from src.workflow.members import member_inbox
    from src.workflow.members.registry import MemberRegistry
    composer = _composer
    if composer is None:
        return
    slots = due_slots(ctx.now, report_times())
    done: List[str] = [key for key in ctx.state.get("member_briefs", []) if key in slots]
    for key, label in slots.items():
        if key in done:
            continue
        try:
            members = list(MemberRegistry(ctx.root).snapshot()["members"])
        except (ValueError, OSError):
            logger.warning("成员登记读不出来，这一次不发成员的%s", label)
            return
        for member_id in members:
            brief_key = f"brief:{key}"
            try:
                if member_inbox.has(ctx.root, member_id, brief_key):
                    continue                    # 上一轮已经给过他（巡检中途被打断时不重复调模型）
                text = composer(ctx.root, member_id, label)
                if inspect.isawaitable(text):
                    text = await text
                if text:
                    member_inbox.record(ctx.root, member_id, key=brief_key, text=text, task="brief",
                                        agent=member_inbox.OWN_ASSISTANT)
            except Exception as error:  # noqa: BLE001 —— 一个人的失败不挡住别人
                logger.warning("成员的%s没能整理：%s", label, type(error).__name__)
        done.append(key)
    ctx.state["member_briefs"] = done[-20:]
