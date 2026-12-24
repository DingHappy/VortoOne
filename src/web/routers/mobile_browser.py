"""手机入口就绪探测与原生 OAuth 回调（旧浏览器 BFF 路由已按 ADR-043 Phase 0 退役）。"""

from __future__ import annotations

import html
import os
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from src.gateway.account_service import AccountRejected, AccountUnavailable
from src.gateway.mobile_browser import (
    BrowserCapacity,
    BrowserDenied,
    BrowserNotReady,
    MobileBrowserSessions,
    SESSION_TTL,
    browser_config,
)
from src.gateway.mobile_devices import MobileStoreError

router = APIRouter(tags=["mobile-browser"])
_PRIVATE = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


def native_return(values: dict):
    # A loaded document ends the original account form's CSP redirect chain.
    destination = html.escape("vortocode-mobile-auth://callback?" + urlencode(values), quote=True)
    return HTMLResponse(
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
        f'<meta http-equiv="refresh" content="0;url={destination}">'
        f'<title>返回 VortoOne</title><body><a href="{destination}">返回 VortoOne App</a></body></html>',
        headers={
            **_PRIVATE,
            "Content-Security-Policy": "default-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
        },
    )


def manager(request: Request) -> MobileBrowserSessions:
    if not hasattr(request.app.state, "mobile_browser"):
        request.app.state.mobile_browser = MobileBrowserSessions()
    return request.app.state.mobile_browser


def config(request: Request, *, post=False):
    value = browser_config(os.getcwd())
    guard_origin(request, value, post=post)
    return value


def guard_origin(request: Request, value, *, post=False):
    if str(request.base_url).rstrip("/") != value.origin:
        raise BrowserNotReady("访问地址与手机入口配置不一致")
    origin = request.headers.get("origin")
    if (
        (post and origin != value.origin)
        or (origin and origin != value.origin)
        or request.headers.get("sec-fetch-site") == "cross-site"
    ):
        raise BrowserDenied("请从手机入口发起此操作")


def failure(error, response=None):
    if isinstance(error, (BrowserDenied, AccountRejected)):
        code, message = 401, "登录或设备授权已失效，请重新登录"
    elif isinstance(error, BrowserCapacity):
        code, message = 429, "登录请求繁忙，请稍后重试"
    else:
        code, message = 503, "账号连接暂不可用，请稍后重试"
    return JSONResponse({"detail": message}, status_code=code, headers=_PRIVATE)


@router.get("/api/mobile/browser/status")
async def status(request: Request):
    try:
        current = config(request)
        sessions = manager(request)
        context_secret = sessions.context(current, request.cookies.get(current.context_cookie, ""))
        session = sessions.find(current.root, request.cookies)
        signed_in = False
        if session:
            try:
                manager(request)._check(session)
                signed_in = True
            except BrowserDenied:
                pass
        data = {
            "schema_version": 1,
            "ready": True,
            "signed_in": signed_in,
            "account_origin": current.issuer,
            "discovery_scope": "current_runtime",
        }
        if signed_in:
            data.update(instance_id=current.instance_id, name=current.name)
        response = JSONResponse(data, headers=_PRIVATE)
        response.set_cookie(
            current.context_cookie,
            context_secret,
            max_age=SESSION_TTL,
            httponly=True,
            secure=current.origin.startswith("https:"),
            samesite="lax",
            path="/api/mobile",
        )
        if not signed_in:
            response.delete_cookie(current.session_cookie, path="/api/mobile")
        return response
    except BrowserNotReady as error:
        return JSONResponse(
            {"schema_version": 1, "ready": False, "signed_in": False, "message": str(error)},
            headers=_PRIVATE,
        )
    except (BrowserDenied, AccountUnavailable, MobileStoreError) as error:
        return failure(error)


@router.get("/api/mobile/account/callback")
async def callback(request: Request):
    try:
        # OAuth navigation comes from the account origin; only callback state/cookie binds it.
        current = browser_config(os.getcwd())
        if str(request.base_url).rstrip("/") != current.origin:
            raise BrowserDenied()
        if len(request.query_params.getlist("state")) != 1:
            raise BrowserDenied()
        pending = manager(request).claim(
            current, request.query_params["state"], request.cookies.get(current.login_cookie, "")
        )
    except (BrowserDenied, BrowserNotReady, MobileStoreError):
        return JSONResponse(
            {"detail": "登录回调无效，请从手机入口重新登录"}, status_code=400, headers=_PRIVATE
        )
    try:
        if request.query_params.get("error"):
            raise BrowserDenied()
        if len(request.query_params.getlist("code")) != 1:
            raise BrowserDenied()
        if not pending.native_challenge:
            raise BrowserDenied()
        secret = await manager(request).complete(pending, request.query_params["code"])
        ticket = manager(request).native_ticket(pending, secret)
        response = native_return({"ticket": ticket, "state": pending.native_state})
    except (BrowserDenied, AccountRejected, AccountUnavailable, MobileStoreError, ValueError):
        response = native_return({"error": "login_failed", "state": pending.native_state})
    response.delete_cookie(current.login_cookie, path="/api/mobile/account")
    return response
