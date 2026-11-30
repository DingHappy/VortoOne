"""成员的手机在手机入口上能做的事（ADR-033 第 2 条：第一期只收、看、标已读）。

- 配对：手机扫成员 Desktop 上的二维码（成员 id + 窗口 id），自己生成凭据，只把摘要交给服务端；
  批准在他自己的 Desktop 上做，这里只有开始、查状态、取消。
- 之后每个请求都带 ``Authorization: Bearer <设备凭据>`` 和 ``X-VortoOne-Member: <成员 id>``：
  成员 id 只用来找到他那一本登记，凭据必须在那一本里有效；每次都核对他还在册。
- 能做的：看自己的收件箱、标已读、登记推送、看自己的手机、退出。等他批准的事要在 Desktop 上处理
  （这个进程不跑 Agent，读不到助理会话里的待批准，推送会提醒他）。
- 不经过 ``owner_device`` 档案，不构造 Agent，只读写文件。
"""
from __future__ import annotations

import asyncio
import os
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from src.gateway.member_devices import MemberDevices, PairingDenied
from src.gateway.mobile_devices import MobileStoreError
from src.web.routers.mobile import _private, _secure_transport
from src.workflow.members.registry import is_member_id

router = APIRouter(tags=["mobile-member"])
MEMBER_HEADER = "x-vortoone-member"
_PRIVATE = {"Cache-Control": "no-store"}


def _refuse(status: int, detail: str) -> HTTPException:
    return HTTPException(status, detail, headers=_PRIVATE)


def _same_origin(request: Request, response: Response) -> None:
    _private(response)
    _secure_transport(request)
    origin = request.headers.get("origin")
    if origin and origin != str(request.base_url).rstrip("/"):
        raise _refuse(403, "需要同源请求")


def _enrolled(root: str, member_id: str) -> bool:
    from src.workflow.members.registry import MemberRegistry
    return is_member_id(member_id) and member_id in (MemberRegistry(root).snapshot().get("members") or {})


async def _store(member_id: str, method: str, *args):
    root = os.getcwd()

    def run():
        if not _enrolled(root, member_id):
            raise PairingDenied("不是这个空间的成员")
        return getattr(MemberDevices(root, member_id), method)(*args)
    try:
        return await asyncio.to_thread(run)
    except PairingDenied:
        raise _refuse(401, "配对身份无效") from None
    except (MobileStoreError, OSError):
        raise _refuse(503, "设备授权存储暂不可用") from None
    except KeyError:
        raise _refuse(404, "没有该设备授权") from None
    except ValueError as error:
        raise _refuse(409, str(error)) from None


class MemberPairingStart(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    member: str = Field(min_length=1, max_length=64)
    window: str = Field(pattern=r"^[a-f0-9]{32}$")
    request_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    name: str = Field(min_length=1, max_length=80)
    device_token: str = Field(pattern=r"^vcm_[A-Za-z0-9_-]{43}$")


class MemberPairingPoll(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    member: str = Field(min_length=1, max_length=64)
    request_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    device_token: str = Field(pattern=r"^vcm_[A-Za-z0-9_-]{43}$")


@router.post("/api/mobile/member/pairing/start", dependencies=[Depends(_same_origin)])
async def start_pairing(body: MemberPairingStart):
    return await _store(body.member, "start", body.request_id, body.name, body.device_token, body.window)


@router.post("/api/mobile/member/pairing/status", dependencies=[Depends(_same_origin)])
async def pairing_status(body: MemberPairingPoll):
    return await _store(body.member, "status", body.request_id, body.device_token)


@router.post("/api/mobile/member/pairing/cancel", dependencies=[Depends(_same_origin)])
async def cancel_pairing(body: MemberPairingPoll):
    return await _store(body.member, "cancel", body.request_id, body.device_token)


async def _member_device(request: Request, response: Response) -> Dict[str, Any]:
    """认这台成员手机：成员 id 找到那一本登记，凭据在那一本里有效，他还在册。"""
    _same_origin(request, response)
    member_id = request.headers.get(MEMBER_HEADER, "")
    authorization = request.headers.get("authorization", "")
    token = authorization[7:] if authorization.startswith("Bearer ") else ""
    if not is_member_id(member_id) or not token:
        raise _refuse(401, "设备授权无效或已到期")
    try:
        grant = await _store(member_id, "authenticate", token)
    except HTTPException as error:
        if error.status_code == 503:
            raise
        raise _refuse(401, "设备授权无效或已到期") from None
    if grant is None:
        raise _refuse(401, "设备授权无效或已到期")
    return {"member": member_id, "device": grant["device"]}


def _actor(member_id: str):
    from src.agents.principal import MEMBER, Principal
    return Principal(MEMBER, member_id, os.getcwd())


async def _inbox_call(member_id: str, action):
    from src.web import app_mentions, app_notice_inbox
    from src.workflow.members.registry import Damaged, MemberRegistry, Refused
    root, who = os.getcwd(), _actor(member_id)

    def run():
        try:
            mentions = app_mentions.items(root, who)
        except app_mentions.MentionsUnavailable:
            mentions = []
        extra = {"waiting": (), "mentions": mentions,
                 "save_mentions": lambda changed: app_mentions.save(root, who, changed)}
        with MemberRegistry(root).while_member_active(who):
            return action(root, extra)
    try:
        return await asyncio.to_thread(run)
    except Refused:
        raise _refuse(401, "设备授权无效或已到期") from None
    except app_notice_inbox.NoticeMissing:
        raise _refuse(404, "没有这条通知") from None
    except (Damaged, app_notice_inbox.InboxUnavailable, OSError):
        raise _refuse(503, "收件箱暂时读不出来") from None
    except ValueError as error:
        raise _refuse(400, str(error)) from None


@router.get("/api/mobile/member/inbox")
async def inbox(grant: Dict[str, Any] = Depends(_member_device)):
    """他自己的收件箱（与 Desktop 上同一份，不含等他批准的：那些在 Desktop 上处理）。"""
    from src.web import app_notice_inbox
    page = await _inbox_call(grant["member"], lambda root, extra: app_notice_inbox.page(
        root, "all", 0, 100, member_id=grant["member"], waiting=(), mentions=extra["mentions"]))
    return {"items": page["items"], "counts": page["counts"], "approvalsOnDesktop": True}


class ReadBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ids: List[str] = Field(min_length=1, max_length=100)


@router.post("/api/mobile/member/inbox/read")
async def mark_read(body: ReadBody, grant: Dict[str, Any] = Depends(_member_device)):
    from src.web import app_notice_inbox

    def apply(root, extra):
        for notice_id in body.ids:
            app_notice_inbox.set_status(root, notice_id, "read", True, member_id=grant["member"], **extra)
        return {"ok": True}
    return await _inbox_call(grant["member"], apply)


class PushBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    apns_token: str = Field(min_length=64, max_length=200)
    push_key: str = Field(min_length=88, max_length=88)
    environment: str


@router.post("/api/mobile/member/push")
async def register_push(body: PushBody, grant: Dict[str, Any] = Depends(_member_device)):
    """登记 / 刷新推送。同一个令牌先从所有者和其他成员名下摘掉（一台手机只收一个人的通知）。"""
    from src.gateway.member_devices import claim_push_token
    from src.gateway.mobile_push import normalize_registration
    try:
        registration = normalize_registration(body.apns_token, body.push_key, body.environment)
    except ValueError as error:
        raise _refuse(400, str(error)[:200]) from None
    await _store(grant["member"], "register_push", grant["device"]["id"], registration)
    try:
        await asyncio.to_thread(claim_push_token, os.getcwd(), registration["token"], keep_member=grant["member"])
    except (MobileStoreError, OSError):
        raise _refuse(503, "设备授权存储暂不可用") from None
    return {"ok": True}


@router.get("/api/mobile/member/devices")
async def devices(grant: Dict[str, Any] = Depends(_member_device)):
    phones = await _store(grant["member"], "active")
    return {"devices": [{"id": item["id"], "name": item["name"], "created_at": item["created_at"],
                         "expires_at": item["expires_at"], "push": item["push_on"],
                         "this": item["id"] == grant["device"]["id"]} for item in phones]}


@router.post("/api/mobile/member/logout")
async def logout(grant: Dict[str, Any] = Depends(_member_device)):
    """退出：撤销这台手机，之后它的凭据和推送都不再有效。"""
    await _store(grant["member"], "revoke", grant["device"]["id"])
    return {"ok": True}
