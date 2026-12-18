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

