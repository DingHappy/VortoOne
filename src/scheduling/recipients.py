"""后台任务的通知该送给谁（ADR-032 第 3 条）。

收件人只由代码按任务记录算出，不交给模型，也不按文字猜。规则只有这一处，投递方都来问它：

- 没有记成员发起人的任务（主人自己的、例行、现有专员任务）：只送所有者，和原来一样。
- 成员发起的任务：结果、失败、中断都送发起人本人；卡住（等批准、额度用完、等回答）时所有者也要收到，
  因为现阶段批准和额度都由所有者处理（ADR-019 第 5 条），发起人只收到「在等谁处理」。
- 发起人记录写坏了：说不清是谁，就谁的收件箱都不进；所有者只在卡住时收到（和原来一样），
  不把它当成所有者自己的事。

发起人记录的格式是 ``workflow/staff/initiators.record`` 写的 ``{"kind": "member", "id": ...}``。
这里不判断任务该不该推、推什么话——那是 ``task_notices`` 的事。这里只回答「推给谁」。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Tuple

from src.agents.principal import MEMBER
from src.workflow.members.registry import is_member_id

_MISSING = object()


@dataclass(frozen=True)
class Recipients:
    owner: bool
    members: Tuple[str, ...]


def _recorded(task: Any) -> Any:
    collaboration = getattr(task, "collaboration", None)
    dispatch = collaboration.get("dispatch") if isinstance(collaboration, dict) else None
    if not isinstance(dispatch, dict) or dispatch.get("initiator") is None:
        return _MISSING
    return dispatch["initiator"]


def member_initiator(task: Any) -> Optional[str]:
    """任务登记里记下的成员发起人 id；没记或记录不合规矩都是 None。"""
    value = _recorded(task)
    if isinstance(value, dict) and value.get("kind") == MEMBER and is_member_id(value.get("id")):
        return value["id"]
    return None


def task_recipients(task: Any) -> Recipients:
    if _recorded(task) is _MISSING:
        return Recipients(owner=True, members=())
    blocked = getattr(task, "status", "") == "blocked"
    initiator = member_initiator(task)
    return Recipients(owner=blocked, members=(initiator,) if initiator else ())
