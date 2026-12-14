"""Web 层鉴权与执行开关（安全默认值）。

设计原则：本地开发不被打扰，但默认不裸奔危险能力。
- 鉴权：仅当设置了环境变量 VORTOONE_API_TOKEN 时强制校验
  （Bearer 或 X-API-Token）；未设则放行（配合默认仅绑 127.0.0.1）。
  这样既不破坏本地 UI，又能在对外暴露时一键加固。
- 危险的宿主机命令执行端点默认禁用，需显式 VORTOONE_ENABLE_SHELL=1。
"""

import hmac
from pathlib import Path
from typing import Optional

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from src.gateway.computer_protocol import TRANSFER_PATH


def resolve_within(base, rel) -> Optional[Path]:
    """把 rel 安全解析到 base 目录内；越界返回 None。**实现在 src/utils/paths，全仓唯一一份。**

    这里保留同名函数只为不动存量调用点。原先本模块有一份独立实现，与 agents/memory 那两份
    **漂移过**：空串返回 base 本身（调用方写的是 `is None` 判拒，于是空串过了闸）、
    且不捕 OSError（软链环时异常穿出围栏，安全判定函数抛异常是 fail-open 的形状）。
    现在统一到最严的那套。
    """
    from src.utils.paths import resolve_within as _fence

    return _fence(base, rel)


def get_api_token() -> str:
    from src.env_compat import env_compat
    return env_compat("VORTOONE_API_TOKEN", "AUTODEV_API_TOKEN", "").strip()


# 登录后种下的 httpOnly Cookie 名——token 走 Cookie（浏览器）/ Authorization 头（程序化），
# **绝不再进 URL**（审计 P0#4：?token= 会被 access log / referer / 分享链接泄漏，且 allow-scripts
# 制品 iframe 的脚本能从 location 外带）。
SESSION_COOKIE = "vortocode_session"


# 公开下载页只读取发行元数据。仅放行已登记的读取方法。
PUBLIC_DOWNLOAD_ROUTES = frozenset({("GET", "/api/desktop/latest")})


# 鉴权豁免：页面 HTML 外壳（本身不含数据，数据走各自需鉴权的 API）、API 文档、健康检查、
# 登录/状态端点（必须能在鉴权前访问，否则没法登录）。
# 浏览器对话台与 PWA 已于 2026-10-17 退役，流水线审批台 /review 于 2026-12-04 退役；剩下的页面只有服务首页 /。
# /api/auth/handover/<一次性交接码>：Desktop 外壳换登录用，凭码本身校验（routers/app_api.py）；
# 发码的 POST /api/auth/handover 不在此列，仍要主人令牌。
# /api/app/invitations/<邀请令牌>…：收到邀请的人还没有账号，凭令牌本身看邀请；接受邀请那一条由路由自己
# 核对成员会话（routers/app_api.py）。这个前缀下没有任何按空间读数据的接口。
_EXEMPT_PREFIXES = ("/docs", "/redoc", "/openapi.json", "/static", "/api/auth/handover/",
                    "/api/app/invitations/",
                    # 例行工作的 webhook 触发地址：凭地址里的随机串（和签名）进，不认登录（routine_hooks.py）
                    "/api/routine-hooks/")
_EXEMPT_EXACT = {"/",
                 "/api/health", "/api/health/quick",
                 "/api/auth/login", "/api/auth/logout", "/api/auth/status",
                 # 新版 Desktop 界面在登录前要读的服务信息与登录入口（routers/app_api.py）：不含任何数据
                 "/api/instance", "/api/app/auth-config", "/api/app/sign-in-options",
                 "/api/auth/sign-in/email", "/api/auth/sign-out",
                 # 成员凭邀请注册、凭重置链接改密码：各自核对邀请令牌 / 重置令牌
                 "/api/auth/sign-up/email", "/api/auth/reset-password",
                 # 自己找回密码：只在配好发信时发重置信，有没有这个账号都回同一句话（routers/app_api.py）
                 "/api/auth/request-password-reset",
                 # 「不是我改的邮箱」：从旧邮箱的通知链接打开，可能没登录；这里还不能改邮箱，只回「没有要撤回的」
                 "/api/app/email-undo",
                 # 新邮箱里的确认链接：凭链接里的一次性令牌，不要求登录（routers/app_api.py）
                 "/api/app/account/email/confirm",
                 # 另一台设备凭一次性登录换登录：核对它自己的一次性凭据（members/one_time.py）
                 "/api/auth/sign-in/one-time-token",
                 # 装好时的一次性认领链接（members/owner_account.py）：核对它自己的认领令牌
                 "/api/auth/owner-claim",
                 # 小智语音端点用自己的专用令牌（routers/voice.py），不收也不放行主 API 令牌
                 "/api/voice/mcp",
                 # 运维心跳报到与运维消息同样只认自己的专用令牌（routers/ops_heartbeat.py）
                 "/api/ops/heartbeat", "/api/ops/notice",
                 # 手机 App 对话的本机转发：只认专用令牌 + 回环来源（routers/app_relay.py）
                 "/api/assistant/app-relay/turn", "/api/assistant/app-relay/status",
                 "/api/assistant/app-relay/card", "/api/assistant/app-relay/chat",
                 "/api/assistant/app-relay/access",
                 '/api/assistant/app-relay/staff-actions', '/api/assistant/app-relay/staff-action',
                 # AI 应用接入（routers/ai_apps.py）：发现文档与 OAuth 端点各自核对授权码、令牌；
                 # /mcp 只认它自己发的 Bearer 令牌（主人令牌在那里不算数）。没设主人令牌时这一套整个关着
                 "/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp",
                 "/.well-known/oauth-authorization-server", "/.well-known/openid-configuration",
                 "/api/oauth/authorize", "/api/oauth/token", "/api/oauth/register", "/api/oauth/revoke",
                 "/mcp", "/mcp/"}


# 手机端自带凭据的路由：不走管理员令牌，改由路由自己的依赖校验（设备令牌、配对窗口 + 逐次证明、
# 账号登录 Cookie 或原生会话）。只放精确的 (方法, 路径)，绝不按 /api/mobile 前缀放行；
# 设备管理、配对审批与账号登记始终只认管理员。tests/unit/test_mobile_auth_exemptions.py 钉住。
MOBILE_SELF_AUTHENTICATED = frozenset({
    # 成员的手机（ADR-033）：配对凭据证明；之后是成员手机凭据，只在他自己那本登记里认
    ("POST", "/api/mobile/member/pairing/start"), ("POST", "/api/mobile/member/pairing/status"),
    ("POST", "/api/mobile/member/pairing/cancel"), ("GET", "/api/mobile/member/inbox"),
    ("POST", "/api/mobile/member/inbox/read"), ("POST", "/api/mobile/member/push"),
    ("GET", "/api/mobile/member/devices"), ("POST", "/api/mobile/member/logout"),
    # 已配对设备的只读概览（设备令牌）
    ("GET", "/api/mobile/v1/bootstrap"), ("GET", "/api/mobile/v1/snapshot"),
    # 配对：限时窗口 + 每次请求的凭据证明
    ("POST", "/api/mobile/pairing/start"), ("POST", "/api/mobile/pairing/status"),
    ("POST", "/api/mobile/pairing/cancel"),
    # 手机浏览器：账号登录回调与 HttpOnly 会话
    ("GET", "/api/mobile/browser/status"), ("GET", "/api/mobile/browser/bootstrap"),
    ("GET", "/api/mobile/browser/snapshot"), ("POST", "/api/mobile/browser/logout"),
    ("POST", "/api/mobile/account/login"), ("GET", "/api/mobile/account/callback"),
    # 原生 App：PKCE 交接票据与原生会话
    ("GET", "/api/mobile/native/authorize"), ("POST", "/api/mobile/native/exchange"),
    ("GET", "/api/mobile/native/bootstrap"), ("GET", "/api/mobile/native/snapshot"),
    ("POST", "/api/mobile/native/logout"),
    # 原生 App 作为主人终端的写入：原生会话 + 设备签名，默认关闭
    ("POST", "/api/mobile/native/keys"), ("POST", "/api/mobile/native/push"),
    # 对话：发送与批卡要设备签名；读取要求钥匙已被信任；经本机专用接口转给常驻助理（ADR-012）
    ("POST", "/api/mobile/native/chat/send"), ("GET", "/api/mobile/native/chat/turn"),
    ("GET", "/api/mobile/native/chat"), ("POST", "/api/mobile/native/chat/card"),
    # 普通专员卡片：受信设备读取，签名具体决定；高级别卡片只读（L6）
    ('GET', '/api/mobile/native/staff/actions'), ('POST', '/api/mobile/native/staff/action'),
    ("GET", "/api/mobile/native/access"),
    # Mobile Gateway v2（ADR-036）：精确静态白名单，统一 v2m_ 移动会话与硬件签名校验
    ("GET", "/api/mobile/v2/discovery"),
    ("POST", "/api/mobile/v2/session/exchange"),
    ("POST", "/api/mobile/v2/session/email"),
    ("POST", "/api/mobile/v2/session/owner-token"),
    ("POST", "/api/mobile/v2/session/logout"),
    ("POST", "/api/mobile/v2/account/bind-platform"),
    ("GET", "/api/mobile/v2/bootstrap"),
    ("GET", "/api/mobile/v2/conversations"),
    ("POST", "/api/mobile/v2/dms/open"),
    ("POST", "/api/mobile/v2/channels/create"),
    ("POST", "/api/mobile/v2/channels/join"),
    ("POST", "/api/mobile/v2/channels/read"),
    ("POST", "/api/mobile/v2/channels/mute"),
    ("GET", "/api/mobile/v2/messages"),
    ("POST", "/api/mobile/v2/messages/send"),
    ("GET", "/api/mobile/v2/thread"),
    ("POST", "/api/mobile/v2/messages/reaction"),
    ("GET", "/api/mobile/v2/notifications"),
    ("POST", "/api/mobile/v2/notifications/read"),
    ("GET", "/api/mobile/v2/approvals"),
    # 管理员只读（ADR-039 第 4 步）：用量与团队审计，按权限项由主服务判断
    ("GET", "/api/mobile/v2/usage"), ("GET", "/api/mobile/v2/usage/person"), ("GET", "/api/mobile/v2/audit"),
    ("POST", "/api/mobile/v2/approvals/decide"),
    ("GET", "/api/mobile/v2/discussion"),
    ("POST", "/api/mobile/v2/discussions/decide"),
    ("POST", "/api/mobile/v2/discussions/send-back"),
    ("POST", "/api/mobile/v2/discussions/stop"),
    ("GET", "/api/mobile/v2/goal"),
    ("POST", "/api/mobile/v2/goals/control"),
    ("POST", "/api/mobile/v2/goals/decide"),
    ("POST", "/api/mobile/v2/goals/deliveries"),
    ("POST", "/api/mobile/v2/keys"),
    ("POST", "/api/mobile/v2/push"),
    ("GET", "/api/mobile/v2/devices"),
    ("POST", "/api/mobile/v2/devices/revoke"),
    ("GET", "/api/mobile/v2/notification-prefs"),
    ("POST", "/api/mobile/v2/notification-prefs"),
    ("POST", "/api/mobile/v2/invitations/create"),
    ("GET", "/api/mobile/v2/workbench"),
    ("GET", "/api/mobile/v2/document"),
    ("GET", "/api/mobile/v2/document/file"),
    ("POST", "/api/mobile/v2/attachments/upload"),
})


# Computers use only these exact HTTP exchanges before owner authentication.
COMPUTER_SELF_AUTHENTICATED = frozenset({
    ("GET", "/api/computers/identity"),
    ("POST", "/api/computers/pair"),
    ("POST", "/api/computers/native-pair"),
    ("PUT", TRANSFER_PATH),
    ("GET", TRANSFER_PATH),
})


def ct_eq(candidate: str, token: str) -> bool:
    """常时比较（防时序侧信道）——token 校验点专用。

    encode 成 bytes 兜底：candidate 是攻击者可控输入，裸 hmac.compare_digest(str, str)
    遇非 ASCII 会抛 TypeError → 500。surrogatepass 一并兜住孤代理（如 U+D800）——虽经
    Starlette 的 latin-1 头/Cookie 解码不可达，但不留「任何输入都不抛」的破绽。长度不同
    亦安全（长度本非机密）。仅当本机对外暴露（99 服务器）时侧信道才有网络路径，故收紧。
    """
    return hmac.compare_digest(candidate.encode("utf-8", "surrogatepass"),
                               token.encode("utf-8", "surrogatepass"))


def _token_ok(request) -> bool:
    if request.headers.get("x-vortoone-mobile-relay"):
        from src.web.mobile_v2_bridge import resolve_mobile_v2_bridge
        bridge = resolve_mobile_v2_bridge(request)
        if bridge is not None:
            return bridge.role == "owner"
        return False
    token = get_api_token()
    if not token:
        return True  # 未配置 token：本地开发放行
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer ") and ct_eq(auth[7:].strip(), token):   # 程序化客户端：Authorization 头
        return True
    if ct_eq(request.headers.get("x-api-token", "").strip(), token):
        return True
    return ct_eq(request.cookies.get(SESSION_COOKIE, "").strip(), token)  # 浏览器：登录后 httpOnly Cookie


def is_authed(request) -> bool:
    """当前请求是否已鉴权（供 /api/auth/status 与前端登录门判断）。"""
    return _token_ok(request)


async def auth_middleware(request, call_next):
    """仅当配置了 VORTOONE_API_TOKEN 时，对非豁免路径强制校验。"""
    path = request.url.path
    exempt = (path in _EXEMPT_EXACT or path.startswith(_EXEMPT_PREFIXES)
              or (request.method, path) in MOBILE_SELF_AUTHENTICATED
              or (request.method, path) in COMPUTER_SELF_AUTHENTICATED
              or (request.method, path) in PUBLIC_DOWNLOAD_ROUTES)
    refused = 0
    if not exempt and not _token_ok(request):
        # 主人令牌没过：成员的会话只在它自己的白名单接口上算数（web/member_auth.py），其余一律不放行
        from src.web.member_auth import admit
        refused = admit(request)
    if isinstance(refused, (dict, list)):      # 对成员回固定的空结构，不进处理函数
        response = JSONResponse(refused)
    elif refused:
        response = JSONResponse({"detail": "Unauthorized" if refused == 401 else "Forbidden"}, status_code=refused)
    else:
        response = await call_next(request)
    computer_data = path.startswith("/api/computers/") or (
        path.startswith("/api/app/organizations/") and any(
            f"/{part}" in path for part in ("machines", "computer-pairings")))
    app_path = path.removeprefix("/api/app/organizations/")
    private_app_data = app_path != path and app_path.partition("/")[2].partition("/")[0] in {
        "channels", "archived-channels", "channel-categories", "messages", "threads", "unread-threads", "wiki", "notifications", "calendar", "polls", "choices"}
    if path.startswith("/api/mobile/") or computer_data or private_app_data:
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
    return response


def require_shell() -> None:
    """危险的宿主机执行入口调用此函数；未显式开启则拒绝（fail-closed）。"""
    from src.sandbox.policy import shell_enabled

    if not shell_enabled():
        raise HTTPException(
            status_code=403,
            detail=("宿主机命令执行已默认禁用。如确需启用，请在可信环境中"
                    "设置环境变量 VORTOONE_ENABLE_SHELL=1。"),
        )


def ws_token_ok(websocket) -> bool:
    """WebSocket 鉴权：未配置 token 放行，否则校验 Bearer 头或**同源握手自带的 Cookie**（不再收 ?token=）。"""
    if websocket.headers.get("x-vortoone-mobile-relay"):
        from src.web.mobile_v2_bridge import resolve_mobile_v2_bridge
        bridge = resolve_mobile_v2_bridge(websocket)
        return bridge is not None and bridge.role == "owner"
    token = get_api_token()
    if not token:
        return True
    auth = websocket.headers.get("authorization", "")
    if auth.startswith("Bearer ") and ct_eq(auth[7:].strip(), token):
        return True
    return ct_eq(websocket.cookies.get(SESSION_COOKIE, "").strip(), token)
