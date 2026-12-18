"""常驻助理的手机权限与审批记录（只在私人助理范围查看）。"""
from __future__ import annotations

import asyncio
import os

from fastapi import APIRouter, HTTPException

router = APIRouter()


@router.get("/api/assistant/access")
async def owner_access():
    from src.gateway.workspace_scope import GENERAL, current_workspace_scope
    if current_workspace_scope() != GENERAL:
        raise HTTPException(403, "手机权限与审批记录仅在私人助理范围查看")
    from src.gateway.owner_access import snapshot
    from src.web.routers.app_relay import pending_card_refs
    root = os.getcwd()
    return await asyncio.to_thread(snapshot, root, live_cards=pending_card_refs(root))


def _personal_skills():
    from src.gateway.workspace_scope import GENERAL, current_workspace_scope
    from src.workflow.workbench.personal_skills import PersonalSkills
    if current_workspace_scope() != GENERAL:
        raise HTTPException(403, "个人技能仅在私人助理范围管理")
    return PersonalSkills(os.getcwd())


def _skill_error(error):
    from src.workflow.workbench.personal_skills import SkillConflict
    if isinstance(error, FileNotFoundError):
        return HTTPException(404, "个人技能不存在")
    if isinstance(error, SkillConflict):
        return HTTPException(409, "技能正在更新或版本已变化，请刷新并重新审阅")
    if isinstance(error, PermissionError):
        return HTTPException(403, "导入技能需要经过认证的所有者")
    return HTTPException(400, "个人技能无法处理，请检查格式、长度、版本和存储权限")


_IM_PREFIXES = ("telegram-", "dingtalk-")


