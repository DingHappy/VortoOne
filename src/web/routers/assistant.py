"""常驻助理的资料与记忆：Desktop 身份卡显示/修改名字与「关于你」，「记忆」页查看与删除。"""
from __future__ import annotations

import asyncio
import os

from fastapi import APIRouter, HTTPException

from src.memory import assistant_profile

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


def _skill_learning():
    from src.workflow.workbench.skill_learning import SkillLearning
    return SkillLearning(_personal_skills())


@router.get("/api/assistant/profile")
async def get_profile():
    return assistant_profile.load_profile(os.getcwd())


@router.put("/api/assistant/profile")
async def put_profile(body: dict):
    body = body or {}
    name = body.get("name")
    about = body.get("about_you")
    soul = body.get("soul")
    if name is not None and not str(name).strip():
        raise HTTPException(status_code=400, detail="名字不能为空")
    return assistant_profile.save_profile(os.getcwd(), name=None if name is None else str(name),
                                          about_you=None if about is None else str(about),
                                          soul=None if soul is None else str(soul))


@router.get("/api/assistant/main-chat")
async def get_main_chat():
    """主要聊天是哪一段（手机、电脑共用）；还没登记返回 sid=null。"""
    from src.gateway.main_conversation import main_chat_key
    key = main_chat_key(os.getcwd())
    return {"sid": key[len("sid-"):] if key else None}


@router.put("/api/assistant/main-chat")
async def claim_main_chat(body: dict):
    """登记主要聊天（Desktop 第一次连上时把自己已有的那段报上来）。已登记过就返回已登记的那段。"""
    from src.gateway.main_conversation import MainChatUnavailable, claim_main_chat as claim
    sid = str((body or {}).get("sid") or "")
    try:
        key = claim(os.getcwd(), f"sid-{sid}")
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except MainChatUnavailable as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return {"sid": key[len("sid-"):]}


@router.get("/api/assistant/memories")
async def get_memories():
    return {"memories": assistant_profile.list_memories(os.getcwd())}


@router.get("/api/assistant/schedule")
async def get_schedule():
    """助理名下的定时事项：早晚报、Heartbeat、定时作业。"""
    from src.scheduling.assistant_watch import schedule_overview
    return {"items": schedule_overview(os.getcwd())}


_IM_PREFIXES = ("telegram-", "dingtalk-")


