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

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from src.web import member_auth
from src.workflow.members.oidc import (
    OidcAuthError,
    OidcError,
    OidcNotFound,
    OidcService,
    discover_oidc_provider,
)

router = APIRouter(tags=["oidc"])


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
        {"providers": svc.list_admin_providers()},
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


@router.post("/api/auth/oidc/start")
async def start_oidc_login(request: Request, body: StartOidcBody):
    svc = _oidc_service()
    origin = str(request.base_url).rstrip("/")
    redirect_uri = f"{origin}/api/auth/oidc/callback"
    try:
        payload = svc.start_login(
            body.providerId,
            redirect_uri=redirect_uri,
            return_to=body.returnTo,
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
    resp.set_cookie(
        key=member_auth.MEMBER_COOKIE,
        value=result["sessionToken"],
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        max_age=30 * 24 * 3600,
        path="/",
    )
    resp.headers["Cache-Control"] = "no-store"
    return resp
