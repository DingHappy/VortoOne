"""Personal goal UI endpoints. Intentionally no task/run/verifier endpoint."""
from __future__ import annotations

import asyncio
import os

from fastapi import APIRouter, HTTPException

from src.workflow.workbench.personal_goals import PersonalGoals

router = APIRouter()


def _runtime_configured() -> bool:
    from src.gateway.workspace_scope import GENERAL, current_workspace_scope
    from src.scheduling.assistant_watch import watch_enabled
    return current_workspace_scope() == GENERAL and watch_enabled()


async def _call(method: str, *args):
    service = PersonalGoals(os.getcwd())
    try:
        if method == "configure_follow_up" and args[1].get("enabled") is True and not _runtime_configured():
            raise ValueError("当前运行端未配置 General 助理通知，不能批准自动提醒")
        result = await asyncio.to_thread(getattr(service, method), *args)
        for item in result if isinstance(result, list) else [result]:
            item["follow_up_runtime_configured"] = _runtime_configured()
        return result
    except KeyError:
        raise HTTPException(status_code=404, detail="私人目标不存在或无法读取") from None
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    except OSError:
        raise HTTPException(status_code=503, detail="目标存储暂不可用，请刷新确认后重试") from None


@router.get("/api/assistant/goals")
async def list_personal_goals():
    return {"goals": await _call("list")}


@router.post("/api/assistant/goals")
async def create_personal_goal(body: dict):
    return await _call("create", body)


# 「我替你做了什么」：助理按 OWN_DATA 免确认做过的改动，逐条可撤（ADR-011）。
