"""常驻电脑：项目登记表（只读）与助理派活台账。

派活的「下发」只有这里的 POST 能触发——由 Desktop 上的人点；助理自己的工具只能提议。
"""
from __future__ import annotations

import os

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from src.workflow.tasks import assistant_dispatch as dispatch

router = APIRouter()


def _audit(entry: dict, allowed: bool, verb: str = "") -> None:
    """下发 / 撤回 / 回答 / 开 PR 是人的决定：记进决策审计，右侧「审核记录」里看得到。"""
    from src.gateway.audit import record_decision_audit
    verb = verb or ("下发任务单" if allowed else "撤回任务单")
    record_decision_audit(os.getcwd(), session=str(entry.get("session") or "desktop"), mode="",
                          operation=f"{verb}「{entry.get('title')}」到 {entry.get('project')}",
                          decision=allowed, tainted=bool(entry.get("tainted")))


@router.post("/api/dispatches/{dispatch_id}/approve")
async def approve_dispatch(dispatch_id: str):
    try:
        entry = await dispatch.approve(os.getcwd(), dispatch_id, origin="runtime", decision_source="user")
    except dispatch.DispatchError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    _audit(entry, True)
    return entry


class DispatchAnswer(BaseModel):
    answer: str = Field(min_length=1, max_length=2000)


