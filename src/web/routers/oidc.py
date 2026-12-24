"""企业通用 OIDC 单点登录 HTTP 路由（ADR-043 Phase 3 / D4）。

边界约束：
- ``GET /api/auth/oidc/providers``、``POST /api/auth/oidc/start``、``GET /api/auth/oidc/callback``
  用于登录前发起与回调，仅暴露启用的提供方名称与授权跳转，绝不泄露 ``client_secret``。
- ``/api/auth/oidc/admin/*`` 不在认证豁免表内，严格仅允许已认证的工作空间所有者配置企业 SSO。
- 回调登录成功仅签发成员会话 Cookie（``MEMBER_COOKIE``），绝不授予所有者权限。
"""

from __future__ import annotations

import os
from typing import Optional
from urllib.parse import urlencode

from fastapi import HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from src.web import member_auth
from src.workflow.members.oidc import (
    OidcAuthError,
    OidcError,
    OidcNotFound,
    OidcService,
    discover_oidc_provider,
    list_oidc_presets,
)

router = member_auth.MemberAPIRouter(tags=["oidc"])


def _oidc_service() -> OidcService:
    return OidcService(os.getcwd())


def _require_owner(request: Request) -> None:
    if getattr(request.state, "member_account", None) is not None:
        raise HTTPException(status_code=403, detail="仅工作空间所有者可配置企业 OIDC 单点登录")


def _translate_error(err: Exception) -> HTTPException:
    if isinstance(err, OidcNotFound):
        return HTTPException(status_code=404, detail=str(err))
    if isinstance(err, OidcAuthError):
        return HTTPException(status_code=401, detail=str(err))
    if isinstance(err, OidcError):
        return HTTPException(status_code=400, detail=str(err))
    return HTTPException(status_code=500, detail="OIDC 服务内部错误")


class UpsertOidcProviderBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: Optional[str] = Field(default=None, max_length=64)
    name: str = Field(min_length=1, max_length=80)
    issuer: str = Field(min_length=8, max_length=512)
    clientId: str = Field(min_length=1, max_length=256)
    clientSecret: Optional[str] = Field(default=None, max_length=512)
    authorizationEndpoint: Optional[str] = Field(default=None, max_length=512)
    tokenEndpoint: Optional[str] = Field(default=None, max_length=512)
    jwksUri: Optional[str] = Field(default=None, max_length=512)
    userinfoEndpoint: str = Field(default="", max_length=512)
    scopes: str = Field(default="openid profile email", max_length=256)
    allowedDomains: list[str] = Field(default_factory=list, max_length=50)
    autoProvision: bool = False
    enabled: bool = True
    discover: bool = False


class StartOidcBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    providerId: str = Field(min_length=1, max_length=64)
    returnTo: str = Field(default="/workbench", max_length=512)
    desktopRequestId: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9_-]{43}$")


class DesktopOpenBody(BaseModel):
    challenge: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


class DesktopRequestBody(BaseModel):
    requestId: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


class DesktopRedeemBody(BaseModel):
    verifier: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


def _desktop_origin(request: Request) -> None:
    if not member_auth.same_origin(request):
        raise HTTPException(status_code=403, detail="请从工作空间页面发起桌面登录")


@router.post("/api/auth/desktop/open")
async def desktop_open(request: Request, body: DesktopOpenBody):
    _desktop_origin(request)
    try:
        opened = _oidc_service().open_desktop(body.challenge)
    except OidcError as err:
        raise _translate_error(err) from None
    return JSONResponse(opened, headers={"Cache-Control": "no-store"})


def _desktop_confirmation(request: Request, body: DesktopRequestBody, *, confirm: bool):
    if not getattr(request.state, "member_account", None):
        raise HTTPException(status_code=403, detail="请先完成企业登录")
    try:
        code = _oidc_service().desktop_code(
            body.requestId, request.cookies.get(member_auth.MEMBER_COOKIE, ""), confirm=confirm
        )
    except OidcAuthError as err:
        raise _translate_error(err) from None
    return JSONResponse({"ok": True} if confirm else {"code": code}, headers={"Cache-Control": "no-store"})


@router.post("/api/auth/desktop/request", member=member_auth.ALLOW)
async def desktop_request(request: Request, body: DesktopRequestBody):
    return _desktop_confirmation(request, body, confirm=False)


@router.post("/api/auth/desktop/handoff", member=member_auth.ALLOW)
async def desktop_handoff(request: Request, body: DesktopRequestBody):
    return _desktop_confirmation(request, body, confirm=True)


@router.post("/api/auth/desktop/redeem")
async def desktop_redeem(request: Request, body: DesktopRedeemBody):
    _desktop_origin(request)
    token = _oidc_service().redeem_desktop(body.verifier)
    response = JSONResponse({"signedIn": bool(token)}, headers={"Cache-Control": "no-store"})
    if token:
        member_auth.set_cookie(request, response, token)
    return response


@router.get("/api/auth/oidc/providers")
async def public_oidc_providers():
    svc = _oidc_service()
    return JSONResponse(
        {"providers": svc.list_public_providers()},
        headers={"Cache-Control": "no-store"},
    )


@router.get("/api/auth/oidc/admin/providers")
async def admin_list_oidc_providers(request: Request):
    _require_owner(request)
    svc = _oidc_service()
    return JSONResponse(
        {"providers": svc.list_admin_providers(), "presets": list_oidc_presets()},
        headers={"Cache-Control": "no-store"},
    )


@router.post("/api/auth/oidc/admin/providers", status_code=201)
async def admin_upsert_oidc_provider(request: Request, body: UpsertOidcProviderBody):
    _require_owner(request)
    svc = _oidc_service()
    try:
        auth_ep = body.authorizationEndpoint or ""
        tok_ep = body.tokenEndpoint or ""
        jwks_uri = body.jwksUri or ""
        userinfo_ep = body.userinfoEndpoint or ""
        issuer = body.issuer
        if body.discover or not (auth_ep and tok_ep and jwks_uri):
            discovered = await discover_oidc_provider(body.issuer)
            issuer = discovered["issuer"]
            auth_ep = auth_ep or discovered["authorization_endpoint"]
            tok_ep = tok_ep or discovered["token_endpoint"]
            jwks_uri = jwks_uri or discovered["jwks_uri"]
            userinfo_ep = userinfo_ep or discovered["userinfo_endpoint"]
        rec = svc.upsert_provider(
            provider_id=body.id,
            name=body.name,
            issuer=issuer,
            client_id=body.clientId,
            client_secret=body.clientSecret,
            authorization_endpoint=auth_ep,
            token_endpoint=tok_ep,
            jwks_uri=jwks_uri,
            userinfo_endpoint=userinfo_ep,
            scopes=body.scopes,
            allowed_domains=body.allowedDomains,
            auto_provision=body.autoProvision,
            enabled=body.enabled,
        )
        return JSONResponse(
            {"provider": rec.to_admin_dict()},
            status_code=201,
            headers={"Cache-Control": "no-store"},
        )
    except Exception as err:
        raise _translate_error(err) from None


@router.delete("/api/auth/oidc/admin/providers/{provider_id}", status_code=204)
async def admin_delete_oidc_provider(request: Request, provider_id: str):
    _require_owner(request)
    svc = _oidc_service()
    try:
        svc.delete_provider(provider_id)
        return Response(status_code=204)
    except Exception as err:
        raise _translate_error(err) from None


@router.get("/api/auth/oidc/admin/identities")
async def admin_list_oidc_identities(request: Request):
    _require_owner(request)
    svc = _oidc_service()
    return JSONResponse(
        {"identities": svc.list_bound_identities()},
        headers={"Cache-Control": "no-store"},
    )


@router.delete("/api/auth/oidc/admin/identities/{member_id}")
async def admin_unbind_oidc_identity(request: Request, member_id: str):
    _require_owner(request)
    svc = _oidc_service()
    try:
        result = svc.unbind_member_identity(member_id)
    except Exception as err:
        raise _translate_error(err) from None
    try:
        from src.web import app_views
        from src.workflow.workbench_space.store import WorkbenchStore

        WorkbenchStore(os.getcwd()).append_audit(
            owner_subject=app_views.owner_id(os.getcwd()),
            org_id="",
            action="oidc_identity_unbound",
            resource_ref=f"member:{member_id}",
            metadata={
                "issuer": result["issuer"],
                "auth_mode": result["authMode"],
                "revoked_sessions": result["revokedSessions"],
            },
        )
    except Exception:
        pass
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.post("/api/auth/oidc/start")
async def start_oidc_login(request: Request, body: StartOidcBody):
    from src.web.routers.ai_apps import server_url

    svc = _oidc_service()
    if body.desktopRequestId:
        _desktop_origin(request)
    origin = (server_url(request) or str(request.base_url)).rstrip("/")
    redirect_uri = f"{origin}/api/auth/oidc/callback"
    try:
        payload = svc.start_login(
            body.providerId,
            redirect_uri=redirect_uri,
            return_to=body.returnTo,
            desktop_request_id=body.desktopRequestId,
        )
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})
    except Exception as err:
        raise _translate_error(err) from None


@router.get("/api/auth/oidc/callback")
async def oidc_callback(
    request: Request,
    state: str = Query(default="", max_length=256),
    code: str = Query(default="", max_length=2048),
    error: str = Query(default="", max_length=128),
):
    if error:
        qs = urlencode({"oidc_error": error})
        return RedirectResponse(f"/login?{qs}", status_code=303)
    svc = _oidc_service()
    try:
        result = await svc.complete_login(state=state, code=code)
    except Exception as err:
        http_err = _translate_error(err)
        qs = urlencode({"oidc_error": str(http_err.detail)[:160]})
        return RedirectResponse(f"/login?{qs}", status_code=303)

    resp = RedirectResponse(result["returnTo"], status_code=303)
    member_auth.set_cookie(request, resp, result["sessionToken"])
    resp.headers["Cache-Control"] = "no-store"
    return resp
