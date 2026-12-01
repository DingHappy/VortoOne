"""在办工作汇总（ADR-013 G3 / Framework Review 5.2）：主 agent 一次读清「现在都有哪些事、各在哪一步」。

底层结构化采集与只读投影统一收口在 ``src/gateway/work_projection.py``，本模块保留公开的
``work_status()``、``work_projection()`` 与 ``build_work_status_tool()`` 入口，避免各处重复拼接。
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from src.gateway.work_projection import (
    WorkProjection,
    collect_work_projection,
    render_work_status,
)


def work_projection(root: str, *, now: Optional[datetime] = None) -> WorkProjection:
    """返回只读结构化在办事项投影。"""
    return collect_work_projection(root, now=now)


def work_status(root: str, *, now: Optional[datetime] = None) -> str:
    """采集并渲染当前在办工作汇总文本。"""
    return render_work_status(collect_work_projection(root, now=now))


def build_work_status_tool(root: str):
    from src.agents.tool import Tool

    async def handler(_args: dict) -> str:
        return work_status(root)

    return Tool(
        "work_status",
        "一次看清现在都有哪些事：等用户处理的、进行中的任务单 / 个人目标 / Codex 会话、出问题的定时。"
        "用户问「现在都在忙什么」「进展怎么样」或你要汇报全局时先调它；某一项的细节再用专用工具查。",
        {},
        handler,
        untrusted_source=True,
        operation_kind="read",
    )
