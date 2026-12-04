"""Manage an explicit personal Muse trial from the workspace owner's Desktop."""
from __future__ import annotations

import asyncio

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from src.web import app_personal_muse_channel as channel, member_auth
from src.web.muse_channel_bridge import connector_url, enabled
from ._common import _ORG, _error, _local_personal_codex_owner, _no_store, _pkg, _who

router = member_auth.MemberAPIRouter()
_PATH = _ORG + "/channels/{channel_id}/personal-muse"
_TASK = _PATH + "/tasks/{issue_id}"


class _Dispatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    prompt: str = Field(min_length=1, max_length=3000)
    retry: bool = False
    grantId: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")


def _view(delivery: dict | None) -> dict | None:
    if delivery and delivery.get("status") == "pending":
        return {**delivery, "status": "waiting"}
    return delivery


async def _call(request: Request, org_id: str, channel_id: str, action, *args):
    if not enabled():
        return _error(404, "not_found", "个人 Muse 频道试验未开启")
    root = _pkg()._root(org_id)
    if not _local_personal_codex_owner(root, request):
        return _error(403, "local_owner_required", "请在本机以工作区所有者身份打开")
    actor = _who(request, root)
    try:
        return await asyncio.to_thread(action, root, actor, channel_id, *args)
    except channel.MuseChannelError as error:
        return _error(error.status, error.code, str(error))


@router.get(_PATH)
async def status(org_id: str, channel_id: str, request: Request):
    if not enabled():
        return _no_store({"enabled": False, "connected": False})
    result = await _call(request, org_id, channel_id, channel.status)
    return _no_store({"enabled": True, "connectorUrl": connector_url(), **result}) if isinstance(result, dict) else result


@router.post(_PATH)
async def connect(org_id: str, channel_id: str, request: Request):
    if not connector_url():
        return _error(409, "connector_url_required", "请先为独立的 Muse 连接器配置访问地址")
    result = await _call(request, org_id, channel_id, channel.connect)
    return _no_store({"connectorUrl": connector_url(), **result}) if isinstance(result, dict) else result


@router.delete(_PATH)
async def revoke(org_id: str, channel_id: str, request: Request):
    result = await _call(request, org_id, channel_id, channel.revoke)
    return _no_store({"revoked": True}) if result is None else result


@router.get(_TASK)
async def delivery(org_id: str, channel_id: str, issue_id: str, request: Request):
    result = await _call(request, org_id, channel_id, channel.delivery, issue_id)
    return _no_store({"delivery": _view(result)}) if result is None or isinstance(result, dict) else result


@router.post(_TASK)
async def dispatch(org_id: str, channel_id: str, issue_id: str, body: _Dispatch, request: Request):
    result = await _call(request, org_id, channel_id, channel.dispatch, issue_id, body.prompt, body.retry, body.grantId)
    return _no_store(_view(result)) if isinstance(result, dict) else result
