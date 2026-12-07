"""「等你处理」：所有入口共用的一份注意力清单。

早晚报、问小智「有什么要我处理的」都读这里，Desktop 的决策中心读的是同一个决策队列——
同一件事不该在一个入口是「等你处理」、在另一个入口看不见。

来源：决策队列（目标阻塞、子 Agent 提问、委派待验收、后台任务失败、最新一次仍失败的运行）
任务单随派活台账按 ADR-034 第 3 批删除（2026-12-05）；Codex 动作随 Codex 监管按 ADR-035 删除。
不含实时操作确认：那只存在于正在进行的会话里，要在那个会话当场回答；早晚报和语音里提它也已过期。
"""
from __future__ import annotations

from typing import Any, Dict, List

_SEVERITY = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def attention_items(root: str, *, limit: int = 20) -> List[Dict[str, Any]]:
    """按紧急程度、再按时间新旧排好的「等你处理」清单。任何一个来源读坏了都不拖垮其它来源。"""
    from src.workflow.tasks.decisions import DecisionStore, build_decision_queue
    from src.workflow.tasks.tasks import TaskLedger
    from src.workflow.workbench.goals import GoalLedger
    from src.workflow.workbench.runs import RunLedger

    def read(loader):
        try:
            return loader()
        except Exception:  # noqa: BLE001 —— 一个台账坏了，其余照样报
            return []

    output = build_decision_queue(
        goals=read(lambda: GoalLedger(root).list()), tasks=read(lambda: TaskLedger(root).list(limit=200)),
        runs=read(lambda: RunLedger(root).list()), dismissed=read(lambda: DecisionStore(root).dismissed()) or set(),
        limit=200)
    output.sort(key=lambda item: str(item.get("created") or ""), reverse=True)
    output.sort(key=lambda item: _SEVERITY.get(str(item.get("severity")), 9))
    return output[:max(1, limit)]
