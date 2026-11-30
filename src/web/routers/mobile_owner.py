"""手机 App 作为主人终端的写入（ADR-011 / ADR-009 修订）：绑定钥匙、随手记、等你决定、撤销。

都是确定性的文件操作，不运行模型——手机网关进程本来就没有 Agent、调度和 IM。默认关闭：
只有设置 ``VORTOONE_MOBILE_WRITES=1`` 才开放，部署上去不等于开放写入；ADR-009 修订要求先完成
WireGuard 直连（不开放公网 HTTP 端口）再开启。

身份三层：原生会话（Bearer）证明是哪台设备；每个写请求再带这台设备的签名（见 gateway/mobile_signing）；
批准动作只认需要生物识别才能用的那把「批准钥匙」，并且签进去的动作摘要必须和服务端当前的动作一致。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from src.gateway.account_service import AccountRejected, AccountUnavailable
from src.gateway.mobile_browser import BrowserDenied, BrowserNotReady
from src.gateway.mobile_devices import MobileDevices, MobileStoreError
from src.gateway import mobile_signing as signing
from src.web.routers.mobile_browser import _PRIVATE, failure
from src.web.routers.mobile_native import native_session

router = APIRouter(tags=["mobile-owner"])
_AUTH_ERRORS = (BrowserDenied, BrowserNotReady, AccountUnavailable, AccountRejected, MobileStoreError)


def writes_enabled() -> bool:
    return os.getenv("VORTOONE_MOBILE_WRITES", "").strip() == "1"


def _reply(data: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers=_PRIVATE)


async def _device(request: Request) -> dict:
    sessions, session = native_session(request)
    grant = await sessions.grant(session)
    sessions._check(session)
    return grant


async def _signed(request: Request, grant: dict, kind: str) -> dict:
    """核对这次写请求的签名并消耗 nonce，返回请求体。任何一项不对都是 401，不说明是哪一项。"""
    root, device_id = os.getcwd(), grant["device"]["id"]
    store = MobileDevices(root)
    key = store.signing_key(device_id, kind)
    if not key:
        raise signing.SignatureRejected("这台设备还没绑定钥匙")
    body = await request.body()
    if len(body) > 16 * 1024:
        raise signing.SignatureRejected("请求过大")
    timestamp, nonce = request.headers.get("x-vc-timestamp"), request.headers.get("x-vc-nonce")
    signing.check_freshness(timestamp, nonce, time.time())
    signing.verify(key, signing.message(method=request.method, path=request.url.path, body=body,
                                        timestamp=str(timestamp), nonce=str(nonce), device_id=device_id),
                   request.headers.get("x-vc-signature"))
    try:
        store.consume_nonce(device_id, str(nonce))
    except ValueError as error:
        raise signing.SignatureRejected("重复的请求") from error
    try:
        data = json.loads(body or b"{}")
    except ValueError as error:
        raise signing.SignatureRejected("请求体无效") from error
    if not isinstance(data, dict):
        raise signing.SignatureRejected("请求体无效")
    return data


async def _guarded(request: Request, handler):
    if not writes_enabled():
        return _reply({"detail": "这台助理没有开启手机写入"}, 403)
    try:
        return await handler(await _device(request))
    except signing.SignatureRejected:
        return _reply({"detail": "请求签名无效或已过期，请在 App 里重试"}, 401)
    except _AUTH_ERRORS as error:
        return failure(error)


async def _envelope(request: Request, grant: dict, key_kind: str) -> dict:
    """这次已核对过签名的请求，原样打包给常驻助理再验一遍（见 gateway/relay_envelope.py）。"""
    from src.gateway.relay_envelope import build
    return build(method=request.method, path=request.url.path, body=await request.body(), headers=request.headers,
                 device_id=grant["device"]["id"], key_kind=key_kind)


async def _execute(request: Request, grant: dict, key_kind: str, op: str, args: dict):
    """写操作交给常驻助理执行（网关的沙箱写不了目标、撤销记录、Codex 动作和任务单，见 web/owner_ops.py）。
    转发的是手机签过名的原始请求，助理自己再验签、按签进去的路径决定操作；没配转发（本机开发、测试）
    就地执行同一份代码。"""
    from src.gateway.app_relay_client import RelayUnavailable, configured, relay
    from src.web import owner_ops

    if not configured():
        status, data = await owner_ops.run(os.getcwd(), op, args)
        return _reply(data, status)
    try:
        status, data = await relay("/api/assistant/app-relay/op",
                                   {"envelope": await _envelope(request, grant, key_kind)})
    except RelayUnavailable as error:
        return _reply({"detail": str(error)}, 503)
    return _reply(data if status < 400 else {"detail": str(data.get("detail") or "请求没有被接受")[:200]}, status)


@router.post("/api/mobile/native/keys")
async def bind_keys(request: Request):
    """第一次绑定两把公钥（只凭原生会话；之后所有写入都要签名）。已绑定的设备不能换钥匙。"""
    async def handle(grant):
        try:
            body = json.loads(await request.body() or b"{}")
            device_key = signing.normalize_public_key(body.get("device_key"))
            approval_key = signing.normalize_public_key(body.get("approval_key"))
            receipt = await asyncio.to_thread(MobileDevices(os.getcwd()).bind_keys, grant["device"]["id"],
                                              device_key, approval_key)
        except (ValueError, AttributeError) as error:
            return _reply({"detail": str(error)[:200] or "钥匙无效"}, 409)
        except KeyError:
            return _reply({"detail": "设备授权无效或已到期"}, 401)
        return _reply({"ok": True, **receipt})
    return await _guarded(request, handle)


def _decisions(root: str) -> list[dict]:
    from src.scheduling import codex_watch

    return [{"id": item["id"], "kind": item.get("kind"), "thread": codex_watch.thread_label(
                {"name": item.get("thread_name"), "cwd": item.get("thread_cwd"), "id": item.get("thread_id")}),
             "text": item.get("text") or "", "tainted": bool(item.get("tainted")),
             "created_at": item.get("created_at"), "action_digest": signing.action_digest(item)}
            for item in codex_watch.load_actions(root) if item.get("status") == "proposed"]


@router.get("/api/mobile/native/decisions")
async def decisions(request: Request):
    async def handle(grant):
        return _reply({"decisions": await asyncio.to_thread(_decisions, os.getcwd())})
    return await _guarded(request, handle)


@router.post("/api/mobile/native/decide")
async def decide(request: Request):
    """批准用批准钥匙（要过生物识别），拒绝用日常钥匙。签进去的摘要必须是这条动作此刻的样子。"""
    async def handle(grant):
        try:
            peek = json.loads(await request.body() or b"{}")
        except ValueError:
            return _reply({"detail": "请求无效"}, 400)
        approve = isinstance(peek, dict) and peek.get("approve") is True
        kind = "approval" if approve else "device"
        body = await _signed(request, grant, kind)
        return await _execute(request, grant, kind, "decide_codex",
                              {key: body.get(key) for key in ("action_id", "approve", "action_digest")})
    return await _guarded(request, handle)


@router.post("/api/mobile/native/capture")
async def capture(request: Request):
    """随手记：直接记成一个个人目标（来源是主人），不运行模型；之后可以在助理里再整理，也能撤销。"""
    async def handle(grant):
        body = await _signed(request, grant, "device")
        return await _execute(request, grant, "device", "capture",
                              {"text": body.get("text"), "request_id": body.get("request_id")})
    return await _guarded(request, handle)


@router.get("/api/mobile/native/changes")
async def changes(request: Request):
    async def handle(grant):
        from src.agents import undo_log
        return _reply({"ops": await asyncio.to_thread(undo_log.recent, os.getcwd(), limit=20)})
    return await _guarded(request, handle)


@router.post("/api/mobile/native/undo")
async def undo(request: Request):
    async def handle(grant):
        body = await _signed(request, grant, "device")
        return await _execute(request, grant, "device", "undo", {"op_id": body.get("op_id")})
    return await _guarded(request, handle)


@router.post("/api/mobile/native/push")
async def register_push(request: Request):
    """登记 / 刷新推送：APNs 设备令牌和解密推送正文用的公钥（Secure Enclave 里另一把钥匙）。App 每次启动都调。"""
    async def handle(grant):
        body = await _signed(request, grant, "device")
        from src.gateway.mobile_push import normalize_registration
        try:
            registration = normalize_registration(body.get("apns_token"), body.get("push_key"), body.get("environment"))
            await asyncio.to_thread(MobileDevices(os.getcwd()).register_push, grant["device"]["id"], registration)
            # 同一台手机之前登记成某个成员的：从成员那本里摘掉，免得所有者的手机还收到成员的通知（ADR-033）
            from src.gateway.member_devices import claim_push_token
            await asyncio.to_thread(claim_push_token, os.getcwd(), registration["token"], keep_member=None)
        except ValueError as error:
            return _reply({"detail": str(error)[:200]}, 400)
        except KeyError:
            return _reply({"detail": "设备授权无效或已到期"}, 401)
        return _reply({"ok": True})
    return await _guarded(request, handle)


# —— 对话（ADR-012 阶段 A）：手机是主要聊天的又一个入口。网关只核对会话与签名，再经本机专用接口
# 转给常驻助理跑回合（owner_device 档案）；回合中途要确认的动作以待批准卡出现，App 签名批准。
# 对话正文比概览敏感：读也要求这台设备的钥匙已被信任。

def _trusted(grant) -> bool:
    return bool(MobileDevices(os.getcwd()).signing_key(grant["device"]["id"], "device"))


async def _relayed(path: str, body: dict):
    from src.gateway.app_relay_client import RelayUnavailable, relay
    try:
        status, data = await relay(path, body)
    except RelayUnavailable as error:
        return _reply({"detail": str(error)}, 503)
    if status == 404 and not data.get("detail"):
        return _reply({"detail": "这台助理还没开通手机对话"}, 503)
    if status == 409 and data.get("code") == "app_request_review_required":
        return _reply({"detail": str(data.get("detail") or "请先核对旧请求")[:200], "code": "app_request_review_required"}, status)
    return _reply(data if status < 400 else {"detail": str(data.get("detail") or "请求没有被接受")[:200]}, status)


@router.post("/api/mobile/native/chat/send")
async def chat_send(request: Request):
    async def handle(grant):
        await _signed(request, grant, "device")
        return await _relayed("/api/assistant/app-relay/turn", {"envelope": await _envelope(request, grant, "device")})
    return await _guarded(request, handle)


@router.get("/api/mobile/native/chat/turn")
async def chat_turn(request: Request):
    async def handle(grant):
        if not _trusted(grant):
            return _reply({"detail": "这台手机还没获得对话权限"}, 403)
        rid = request.query_params.get("rid", "")
        if not re.fullmatch(r"app-[0-9a-f]{16}", rid):
            return _reply({"detail": "没有这一轮"}, 404)
        return await _relayed("/api/assistant/app-relay/status", {"rid": rid})
    return await _guarded(request, handle)


@router.get("/api/mobile/native/chat")
async def chat_recent(request: Request):
    async def handle(grant):
        if not _trusted(grant):
            return _reply({"detail": "这台手机还没获得对话权限"}, 403)
        return await _relayed("/api/assistant/app-relay/chat", {"limit": 50})
    return await _guarded(request, handle)


@router.post("/api/mobile/native/chat/card")
async def chat_card(request: Request):
    """批准 / 拒绝回合里的一张卡。用哪把钥匙签写在请求体里（也被签进去）；够不够级别由常驻助理按卡判定。"""
    async def handle(grant):
        try:
            declared = json.loads(await request.body() or b"{}").get("key_kind")
        except (ValueError, AttributeError):
            declared = None
        if declared not in ("device", "approval"):
            return _reply({"detail": "需要 {rid, card_id, approve, digest, key_kind}"}, 400)
        await _signed(request, grant, declared)
        return await _relayed("/api/assistant/app-relay/card", {"envelope": await _envelope(request, grant, declared)})
    return await _guarded(request, handle)


@router.get('/api/mobile/native/staff/actions')
async def staff_actions(request: Request):
    async def handle(grant):
        if not _trusted(grant):
            return _reply({'detail': '这台手机还没获得写入权限'}, 403)
        if (set(request.query_params) - {'task_id', 'after'}
                or len(request.query_params.multi_items()) != len(request.query_params)
                or 'task_id' in request.query_params and 'after' in request.query_params):
            return _reply({'detail': '读取条件无效'}, 400)
        return await _relayed('/api/assistant/app-relay/staff-actions', dict(request.query_params))
    return await _guarded(request, handle)


@router.post('/api/mobile/native/staff/action')
async def staff_action(request: Request):
    async def handle(grant):
        await _signed(request, grant, 'device')
        return await _relayed('/api/assistant/app-relay/staff-action',
                              {'envelope': await _envelope(request, grant, 'device')})
    return await _guarded(request, handle)


# —— 任务单（ADR-012）：助理在对话里拟好的任务单，手机上核对后下发（Face ID）或撤回 ——

@router.get("/api/mobile/native/dispatches")
async def dispatches(request: Request):
    async def handle(grant):
        if not _trusted(grant):
            return _reply({"detail": "这台手机还没获得写入权限"}, 403)
        from src.web import owner_ops
        status, data = await asyncio.to_thread(owner_ops.dispatches, os.getcwd())
        return _reply(data, status)
    return await _guarded(request, handle)


@router.post("/api/mobile/native/dispatch")
async def dispatch(request: Request):
    """下发用批准钥匙（Face ID），撤回用日常钥匙；下发签进去的摘要必须对上任务单此刻的标题和目标。"""
    async def handle(grant):
        try:
            peek = json.loads(await request.body() or b"{}")
        except ValueError:
            return _reply({"detail": "请求无效"}, 400)
        approve = isinstance(peek, dict) and peek.get("approve") is True
        kind = "approval" if approve else "device"
        body = await _signed(request, grant, kind)
        return await _execute(request, grant, kind, "dispatch",
                              {key: body.get(key) for key in ("dispatch_id", "approve", "digest")})
    return await _guarded(request, handle)


# —— 动态时间线（ADR-012）：与 Desktop「动态」同一份 ——

@router.get("/api/mobile/native/timeline")
async def timeline(request: Request):
    async def handle(grant):
        if not _trusted(grant):
            return _reply({"detail": "这台手机还没获得写入权限"}, 403)
        from src.gateway.app_relay_client import configured
        if configured():
            return await _relayed("/api/assistant/app-relay/timeline", {"limit": 60})
        from src.web import owner_ops
        status, data = await asyncio.to_thread(owner_ops.timeline, os.getcwd(), 60)
        return _reply(data, status)
    return await _guarded(request, handle)


@router.get("/api/mobile/native/access")
async def owner_access(request: Request):
    async def handle(grant):
        if not _trusted(grant):
            return _reply({"detail": "这台手机还没获得写入权限"}, 403)
        from src.gateway.app_relay_client import configured
        if configured():
            result = await _relayed("/api/assistant/app-relay/access", {})
        else:
            from src.gateway.owner_access import snapshot
            result = _reply(await asyncio.to_thread(snapshot, os.getcwd()))
        # Waiting on the resident service must not outlive local session/key revocation.
        sessions, session = native_session(request)
        sessions._check(session)
        if not writes_enabled() or not _trusted(grant) or not MobileDevices(os.getcwd()).is_active(grant["device"]["id"]):
            raise BrowserDenied()
        return result
    return await _guarded(request, handle)


@router.post("/api/mobile/native/goal-advance/resume")
async def resume_goal(request: Request):
    async def handle(grant):
        body = await _signed(request, grant, "device")
        return await _execute(request, grant, "device", "resume_goal", {"goal_id": body.get("goal_id")})
    return await _guarded(request, handle)


# —— 任务小组与旁聊（ADR-017 M3）：经本机专用接口转给常驻助理（小组调度器和会话都在那里） ——

_TEAM_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SID_RE = re.compile(r"[A-Za-z0-9_-]{1,80}")


def _read_only(path: str, body_of=lambda request: {}):
    async def route(request: Request):
        async def handle(grant):
            if not _trusted(grant):
                return _reply({"detail": "这台手机还没获得对话权限"}, 403)
            body = body_of(request)
            if body is None:
                return _reply({"detail": "没有这一项"}, 404)
            return await _relayed(path, body)
        return await _guarded(request, handle)
    return route


def _query(name: str, pattern: "re.Pattern[str]"):
    def read(request: Request):
        value = request.query_params.get(name, "")
        return {name: value} if pattern.fullmatch(value) else None
    return read


router.add_api_route("/api/mobile/native/teams", _read_only("/api/assistant/app-relay/teams"), methods=["GET"])
router.add_api_route("/api/mobile/native/team",
                     _read_only("/api/assistant/app-relay/team", _query("id", _TEAM_ID_RE)), methods=["GET"])
router.add_api_route("/api/mobile/native/side-chats", _read_only("/api/assistant/app-relay/side-chats"), methods=["GET"])
router.add_api_route("/api/mobile/native/side-chat",
                     _read_only("/api/assistant/app-relay/side-chat", _query("sid", _SID_RE)), methods=["GET"])


def _team_write(kind: str):
    """小组写操作：在群里说话、验收 / 退回要批准钥匙（Face ID），停止用日常钥匙；常驻助理会再验一遍。"""
    async def route(request: Request):
        async def handle(grant):
            await _signed(request, grant, kind)
            return await _relayed("/api/assistant/app-relay/team-op",
                                  {"envelope": await _envelope(request, grant, kind)})
        return await _guarded(request, handle)
    return route


router.add_api_route("/api/mobile/native/team/message", _team_write("approval"), methods=["POST"])
router.add_api_route("/api/mobile/native/team/decide", _team_write("approval"), methods=["POST"])
router.add_api_route("/api/mobile/native/team/stop", _team_write("device"), methods=["POST"])
