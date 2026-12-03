"""启动空列表、AI 密钥、自定义连接器、个人 Vault、私人日历、Wiki 与如实回答路由。"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from typing import Any, Dict, List, Literal, Optional
from fastapi import Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from src.web import app_views as views
from src.web import (
    app_calendar,
    app_channels,
    app_members,
    app_notice_inbox,
    app_personal_vault,
    app_staff,
    member_auth,
)
from src.workflow.members.channels import is_team_channel
from src.workflow.members.registry import MemberRegistry, is_member_id
from src.workflow.private_calendar import CalendarError, PrivateCalendar, date_range
from src.workflow.wiki import MAX_BODY, WikiError
from ._common import (
    _EMPTY,
    _NEEDS_OWNER,
    _NOT_MEMBER,
    _ORG,
    _body,
    _error,
    _known_agent,
    _no_store,
    _pkg,
    _staff_of,
    _team_receipt,
    _waiting_for,
    _who,
    _wiki_for,
)

router = member_auth.MemberAPIRouter()


def _honest_gate(request: Request, org_id: str, *, members_too: bool = False, write: bool = False):
    """读：所有者或（members_too 时）在册成员；改：所有者，且带所有者证明。"""
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if who.is_member and not members_too:
        return _error(403, "forbidden", "这里只有所有者能用")
    if who.is_owner and write and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", _NEEDS_OWNER)
    return None


def _agent_gate(request: Request, org_id: str, agent_id: str, **kwargs):
    refused = _honest_gate(request, org_id, **kwargs)
    if refused is not None:
        return refused
    if not _known_agent(org_id, agent_id):
        return _error(404, "not_found", "没有这个 agent")
    return None


# 密钥申请：合同里密钥只能交到 agent 那台电脑上（环境变量、文件、浏览器登录框），这里的 agent 没有电脑，
# 也就从不发起密钥申请。没有申请可看、可交、可拒。
_NO_SECRET_REQUEST = "这里的 agent 还没有电脑可用，从不要密钥：没有这条申请"


@router.get(_ORG + "/secret-requests/{request_id}", member=member_auth.ALLOW)
@router.post(_ORG + "/secret-requests/{request_id}/decline", member=member_auth.ALLOW)
@router.post(_ORG + "/secret-requests/{request_id}/deliver", member=member_auth.ALLOW)
@router.post(_ORG + "/secret-requests/{request_id}/vault", member=member_auth.ALLOW)
async def secret_request(org_id: str, request_id: str, request: Request):
    refused = _honest_gate(request, org_id, members_too=True)
    return refused or _error(404, "secret.not_found", _NO_SECRET_REQUEST)


@router.get(_ORG + "/agents/{agent_id}/secrets")
async def agent_secrets(org_id: str, agent_id: str, request: Request):
    refused = _agent_gate(request, org_id, agent_id)
    return refused or _no_store({"secrets": []})            # 没有电脑，也就没有交到电脑上的密钥


@router.delete(_ORG + "/agents/{agent_id}/secrets/{name}")
async def remove_agent_secret(org_id: str, agent_id: str, name: str, request: Request):
    refused = _agent_gate(request, org_id, agent_id, write=True)
    return refused or _error(404, "secret.not_found", "这个 agent 的电脑上没有这项密钥")


# 保险库连接（1Password、Bitwarden 之类的外部密码库同步）：这里没有
@router.post(_ORG + "/vault/connections", member=member_auth.ALLOW)
async def connect_vault(org_id: str, request: Request):
    refused = _honest_gate(request, org_id, members_too=True, write=True)
    return refused or _error(409, "vault.connections_unavailable", "这里还不能连外部的密码库：用「导入密码」或「导入 .env」")


@router.patch(_ORG + "/vault/connections/{connection_id}", member=member_auth.ALLOW)
@router.delete(_ORG + "/vault/connections/{connection_id}", member=member_auth.ALLOW)
@router.post(_ORG + "/vault/connections/{connection_id}/sync", member=member_auth.ALLOW)
async def vault_connection(org_id: str, connection_id: str, request: Request):
    refused = _honest_gate(request, org_id, members_too=True, write=True)
    return refused or _error(404, "not_found", "没有这个密码库连接")


# 每个 agent 一个浏览器、它的电脑和桌面：要等连接电脑那条线
_NO_MACHINE = "这个 agent 没有接电脑，没有浏览器和桌面可用"


@router.put(_ORG + "/agents/{agent_id}/browser", member=member_auth.ALLOW)
async def set_agent_browser_sites(org_id: str, agent_id: str, request: Request):
    from src.agents.tools.server_browser import server_browser_enabled
    refused = _agent_gate(request, org_id, agent_id, members_too=True, write=True)
    if refused is not None:
        return refused
    if await asyncio.to_thread(server_browser_enabled):
        return _error(409, "browser.sites_unavailable",
                      "还不能按 agent 限定网站：服务器上的浏览器开放除受限站点外的所有公开网站，点击和输入每步都要确认")
    return _error(409, "computer.unavailable", _NO_MACHINE)


@router.post(_ORG + "/agents/{agent_id}/browser/open", member=member_auth.ALLOW)
@router.post(_ORG + "/agents/{agent_id}/browser/stop", member=member_auth.ALLOW)
@router.post(_ORG + "/agents/{agent_id}/browser/restart", member=member_auth.ALLOW)
@router.post(_ORG + "/agents/{agent_id}/browser-profile/request", member=member_auth.ALLOW)
@router.put(_ORG + "/agents/{agent_id}/computer/target", member=member_auth.ALLOW)
async def agent_machine_action(org_id: str, agent_id: str, request: Request):
    refused = _agent_gate(request, org_id, agent_id, members_too=True, write=True)
    return refused or _error(409, "computer.unavailable", _NO_MACHINE)


@router.put(_ORG + "/agents/{agent_id}/browser-profile")
async def set_agent_browser_profile(org_id: str, agent_id: str, request: Request):
    refused = _agent_gate(request, org_id, agent_id, write=True)
    return refused or _error(404, "not_found", "没有浏览器档案可选")


@router.get(_ORG + "/agents/{agent_id}/{screen}/control", member=member_auth.ALLOW)
async def agent_screen_control(org_id: str, agent_id: str, screen: Literal["browser", "desktop"], request: Request):
    refused = _agent_gate(request, org_id, agent_id, members_too=True)
    return refused or _no_store({"canControl": False})


@router.get(_ORG + "/agents/{agent_id}/desktop/picture", member=member_auth.ALLOW)
async def agent_desktop_picture(org_id: str, agent_id: str, request: Request):
    refused = _agent_gate(request, org_id, agent_id, members_too=True)
    return refused or _error(404, "desktop.no_machine", _NO_MACHINE)


# 浏览器档案、人工接手、AI 订阅账号：都在连接的电脑上，现在没有
@router.get(_ORG + "/browser-profiles", member=member_auth.ALLOW)
async def browser_profiles(org_id: str, request: Request):
    refused = _honest_gate(request, org_id, members_too=True)
    return refused or _no_store({"profiles": []})


@router.post(_ORG + "/browser-profiles", member=member_auth.ALLOW)
async def create_browser_profile(org_id: str, request: Request):
    refused = _honest_gate(request, org_id, members_too=True, write=True)
    return refused or _error(409, "computer.unavailable", "共享的浏览器档案要在连接的电脑上，现在还没有")


@router.patch(_ORG + "/browser-profiles/{profile_id}", member=member_auth.ALLOW)
@router.delete(_ORG + "/browser-profiles/{profile_id}", member=member_auth.ALLOW)
@router.post(_ORG + "/browser-profiles/{profile_id}/takeover", member=member_auth.ALLOW)
@router.post(_ORG + "/browser-profiles/{profile_id}/handback", member=member_auth.ALLOW)
@router.post(_ORG + "/browser-profiles/{profile_id}/open", member=member_auth.ALLOW)
@router.get(_ORG + "/browser/handoffs/{handoff_id}", member=member_auth.ALLOW)
@router.post(_ORG + "/browser/handoffs/{handoff_id}/cancel", member=member_auth.ALLOW)
@router.post(_ORG + "/browser/handoffs/{handoff_id}/control", member=member_auth.ALLOW)
@router.post(_ORG + "/browser/handoffs/{handoff_id}/done", member=member_auth.ALLOW)
@router.post(_ORG + "/browser/handoffs/{handoff_id}/failed", member=member_auth.ALLOW)
async def browser_record_missing(org_id: str, request: Request):
    refused = _honest_gate(request, org_id, members_too=True)
    # 服务器上的浏览器没有屏幕，没人能接手；连接的电脑上的浏览器还没有
    return refused or _error(404, "not_found", "没有这个浏览器档案或接手请求")


@router.get(_ORG + "/ai-accounts", member=member_auth.ALLOW)
async def ai_accounts(org_id: str, request: Request):
    refused = _honest_gate(request, org_id, members_too=True)
    return refused or _no_store({"accounts": [], "computers": []})


@router.post(_ORG + "/ai-accounts/refresh", status_code=204, member=member_auth.ALLOW)
async def refresh_ai_accounts(org_id: str, request: Request):
    refused = _honest_gate(request, org_id, members_too=True, write=True)
    return refused or Response(status_code=204)            # 没有订阅账号，没有要刷新的


@router.put(_ORG + "/ai-accounts/{account_id}/serves", member=member_auth.ALLOW)
@router.post(_ORG + "/ai-accounts/{account_id}/take-back", member=member_auth.ALLOW)
async def ai_account_missing(org_id: str, account_id: str, request: Request):
    refused = _honest_gate(request, org_id, members_too=True, write=True)
    return refused or _error(404, "not_found", "没有这个 AI 订阅账号：订阅要在连接的电脑上登录，现在还没有")


@router.get("/api/app/machines/device/{user_code}")
@router.post("/api/app/machines/device/{user_code}/deny")
async def machine_device_missing(user_code: str, request: Request):
    return _error(404, "not_found", "没有这个设备码：电脑用配对码配对")


# 数据库：服务器没装 Postgres 驱动（依赖里没有），连不了；列表如实是空的
_NO_DATABASES = "这台服务器还不能连数据库（没装 Postgres 驱动）"


@router.get(_ORG + "/databases")
async def databases(org_id: str, request: Request):
    refused = _honest_gate(request, org_id)
    return refused or _no_store({"connections": []})


@router.post(_ORG + "/databases")
async def connect_database(org_id: str, request: Request):
    refused = _honest_gate(request, org_id, write=True)
    return refused or _error(409, "databases.unavailable", _NO_DATABASES)


@router.patch(_ORG + "/databases/{connection_id}")
@router.delete(_ORG + "/databases/{connection_id}")
@router.get(_ORG + "/databases/{connection_id}/tables")
@router.get(_ORG + "/databases/{connection_id}/databases")
async def database_connection(org_id: str, connection_id: str, request: Request):
    refused = _honest_gate(request, org_id, write=request.method != "GET")
    return refused or _error(404, "not_found", "没有这个数据库连接")


@router.get(_ORG + "/agents/{agent_id}/databases")
async def agent_databases(org_id: str, agent_id: str, request: Request):
    refused = _agent_gate(request, org_id, agent_id)
    return refused or _no_store({"databases": []})


@router.put(_ORG + "/agents/{agent_id}/databases/{connection_id}")
async def set_agent_database(org_id: str, agent_id: str, connection_id: str, request: Request):
    refused = _agent_gate(request, org_id, agent_id, write=True)
    return refused or _error(404, "not_found", "没有这个数据库连接")


# GitHub App：这台服务器没有注册 GitHub App（状态接口已如实回「装不了」）
_NO_GITHUB = "这台服务器还没有 GitHub App，连不了 GitHub"


@router.post(_ORG + "/github-app/install")
@router.post(_ORG + "/github-app/complete")
@router.post(_ORG + "/agent-imports/github")
async def github_app_action(org_id: str, request: Request):
    refused = _honest_gate(request, org_id, write=True)
    return refused or _error(409, "github.unavailable", _NO_GITHUB)


@router.delete(_ORG + "/github-app/installations/{installation_id}")
async def remove_github_installation(org_id: str, installation_id: str, request: Request):
    refused = _honest_gate(request, org_id, write=True)
    return refused or _error(404, "not_found", "没有这个 GitHub 安装")


@router.get(_ORG + "/github/repositories", member=member_auth.ALLOW)
async def github_repositories(org_id: str, request: Request):
    refused = _honest_gate(request, org_id, members_too=True)
    return refused or _no_store({"connected": False, "accounts": [], "truncated": False})


@router.get(_ORG + "/github/access")
async def github_access(org_id: str, request: Request):
    refused = _honest_gate(request, org_id)
    return refused or _no_store({"orgs": None, "manageUrl": None})


def _server_owner(request: Request):
    """服务器级的 GitHub App 设置：只有所有者（带所有者证明）。"""
    root = os.getcwd()
    if not member_auth.principal(request, root).is_owner:
        return _error(403, "forbidden", "这里只有所有者能用")
    if not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", _NEEDS_OWNER)
    return None


@router.post("/api/app/github-app/manifest")
async def github_app_manifest(request: Request):
    return _server_owner(request) or _error(409, "github.unavailable", "这台服务器还不能注册 GitHub App")


@router.delete("/api/app/github-app/settings")
async def remove_github_app_settings(request: Request):
    # 本来就没有 App：如实回「关着」的设置
    return _server_owner(request) or _no_store({"source": None, "slug": None, "htmlUrl": None, "state": "off",
                                                "canCreate": False})


# GitHub / Sentry 的服务级 webhook（事件触发的例行工作）：这里没有事件触发
def _webhook_off(provider: str) -> dict:
    return {"provider": provider, "id": None, "url": None, "secret": None, "receivedAt": None, "refusedAt": None,
            "secretSet": False, "canManage": False, "oneClick": False}


@router.get(_ORG + "/webhooks/{provider}", member=member_auth.ALLOW)
async def webhook_setup(org_id: str, provider: Literal["github", "sentry"], request: Request):
    refused = _honest_gate(request, org_id, members_too=True)
    return refused or _no_store(_webhook_off(provider))


@router.put(_ORG + "/webhooks/{provider}")
@router.put(_ORG + "/webhooks/{provider}/secret")
async def ensure_webhook(org_id: str, provider: Literal["github", "sentry"], request: Request):
    refused = _honest_gate(request, org_id, write=True)
    return refused or _error(409, "webhooks.unavailable",
                             "这里还没有按 GitHub / Sentry 事件触发的例行工作：用例行工作自己的 webhook 地址")


@router.post(_ORG + "/webhooks/github/repository")
async def add_github_webhook(org_id: str, request: Request):
    refused = _honest_gate(request, org_id, write=True)
    return refused or _error(409, "github.unavailable", _NO_GITHUB)


# 网页推送（Web Push）这里关着：登记浏览器订阅如实拒绝；取消登记只管自己的，没有就什么都不做
@router.post("/api/app/push/devices", member=member_auth.ALLOW)
async def register_push_device(request: Request):
    return _error(404, "web_push_off", "这台服务器没有开网页推送：手机通知用 iPhone App")


class _PushForget(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    token: str = Field(min_length=1, max_length=4000)


@router.post("/api/app/push/devices/forget", status_code=204, member=member_auth.ALLOW)
async def forget_push_device(body: _PushForget, request: Request):
    return Response(status_code=204)                         # 网页推送没登记过任何订阅：没有要停的


class _PushStale(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ids: List[str] = Field(max_length=100)


@router.post("/api/app/push/stale", member=member_auth.ALLOW)
async def stale_notices(body: _PushStale, request: Request):
    """这些通知里已经读过、完成、推迟或没有了的：浏览器据此关掉还挂着的通知。"""
    root = os.getcwd()
    who = member_auth.principal(request, root)
    try:
        waiting = await _waiting_for(root, who)
        stale = await asyncio.to_thread(app_notice_inbox.stale, root, body.ids, owner=who.is_owner,
                                        member_id=who.id if who.is_member and is_member_id(who.id) else None,
                                        waiting=waiting)
    except (OSError, ValueError):
        return _error(503, "unavailable", "通知记录暂时读不出来")
    return _no_store({"stale": stale})


def _register_empty(path: str, payload: Any) -> None:
    async def read(org_id: str):
        _pkg()._root(org_id)
        return json.loads(json.dumps(payload))

    read.__name__ = "empty_" + path.strip("/").replace("/", "_").replace("-", "_")
    router.add_api_route(_ORG + path, read, methods=["GET"], member=member_auth.empty(payload))


for _path, _payload in _EMPTY.items():
    _register_empty(_path, _payload)


# ── AI 密钥：所有者自己加的模型端点（见 app_credentials）──────────────────────

async def _credential_call(request: Request, org_id: str, action, *, sync: bool = False, read: bool = False):
    """只有所有者能看（只回末 4 位和地址）；改要带所有者证明。拒绝如实说明，密钥从不回给界面。"""
    from src.web import app_credentials
    root = _pkg()._root(org_id)
    if not member_auth.principal(request, root).is_owner:
        return _error(403, "forbidden", "AI 密钥只有所有者能看和改")
    if not read and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "改 AI 密钥需要已认证的所有者")
    try:
        result = await asyncio.to_thread(action, root) if sync else await action(root)
    except app_credentials.CredentialError as error:
        return _error(error.status, error.code, str(error))
    return JSONResponse(result, headers={"Cache-Control": "no-store"}) if result is not None \
        else Response(status_code=204)


@router.get(_ORG + "/pricing")
async def model_pricing(org_id: str, request: Request):
    from src.web import app_pricing
    return await _credential_call(request, org_id, app_pricing.view, sync=True, read=True)


@router.get(_ORG + "/pricing/catalog")
async def model_price_catalog(org_id: str, request: Request, q: str = Query("", max_length=160),
                              model: str = Query("", max_length=160)):
    from src.web import app_pricing
    return await _credential_call(request, org_id, lambda root: app_pricing.catalog_search(root, q, model),
                                  sync=True, read=True)


@router.post(_ORG + "/pricing/catalog/sync")
async def sync_model_prices(org_id: str, request: Request):
    from src.web import app_pricing
    return await _credential_call(request, org_id, app_pricing.sync)


@router.put(_ORG + "/pricing")
async def save_model_price(org_id: str, request: Request):
    from src.web import app_pricing
    body = await _body(request)
    return await _credential_call(request, org_id, lambda root: app_pricing.save(root, body), sync=True)


@router.get(_ORG + "/credentials")
async def credentials(org_id: str, request: Request):
    from src.web import app_credentials
    return await _credential_call(request, org_id, lambda root: {"credentials": app_credentials.listing(root)},
                                  sync=True, read=True)


@router.post(_ORG + "/credentials")
async def add_credential(org_id: str, request: Request):
    from src.web import app_credentials
    body = await _body(request)
    return await _credential_call(request, org_id, lambda root: app_credentials.add(root, body))


@router.post(_ORG + "/credentials/endpoint-models")
async def credential_endpoint_models(org_id: str, request: Request):
    from src.web import app_credentials
    body = await _body(request)
    return await _credential_call(request, org_id, lambda _root: app_credentials.endpoint_models(body or {}))


@router.get(_ORG + "/credentials/decisions-backup")
async def get_decisions_backup(org_id: str, request: Request):
    from src.web import app_credentials
    return await _credential_call(request, org_id, lambda root: {
        "configured": app_credentials.decisions_backup_key(root) is not None,
    }, sync=True)


@router.put(_ORG + "/credentials/decisions-backup")
async def set_decisions_backup(org_id: str, request: Request):
    from src.web import app_credentials
    body = await _body(request)
    return await _credential_call(request, org_id, lambda root: app_credentials.set_decisions_backup(root, body),
                                  sync=True)


@router.put(_ORG + "/credentials/{credential_id}/models")
async def credential_models(org_id: str, credential_id: str, request: Request):
    from src.web import app_credentials
    body = await _body(request)
    return await _credential_call(request, org_id, lambda root: app_credentials.set_models(
        root, credential_id, (body or {}).get("models")))


@router.post(_ORG + "/credentials/{credential_id}/rotate")
async def rotate_credential(org_id: str, credential_id: str, request: Request):
    from src.web import app_credentials
    body = await _body(request)
    return await _credential_call(request, org_id, lambda root: app_credentials.rotate(root, credential_id, body or {}))


@router.post(_ORG + "/credentials/{credential_id}/check")
async def check_credential(org_id: str, credential_id: str, request: Request):
    from src.web import app_credentials
    return await _credential_call(request, org_id, lambda root: app_credentials.check(root, credential_id))


@router.post(_ORG + "/credentials/{credential_id}/make-default")
async def default_credential(org_id: str, credential_id: str, request: Request):
    from src.web import app_credentials
    return await _credential_call(request, org_id, lambda root: app_credentials.make_default(root, credential_id),
                                  sync=True)


@router.post(_ORG + "/credentials/{credential_id}/remove-copies")
async def credential_copies(org_id: str, credential_id: str, request: Request):
    from src.web import app_credentials
    return await _credential_call(request, org_id, lambda root: app_credentials.remove_copies(root, credential_id),
                                  sync=True)


@router.delete(_ORG + "/credentials/{credential_id}", status_code=204)
async def remove_credential(org_id: str, credential_id: str, request: Request, purge: str = "", release: str = ""):
    from src.web import app_credentials

    def run(root):
        app_credentials.remove(root, credential_id, purge=purge == "true", release=release == "true")
        return None
    return await _credential_call(request, org_id, run, sync=True)


# ── 连接器：所有者接的自定义 MCP 服务（见 workflow/workbench/custom_connectors）──

async def _connector_call(request: Request, org_id: str, action, *, read: bool = False):
    """只有所有者：地址和工具能看，改要带所有者证明。"""
    from src.workflow.workbench import custom_connectors
    root = _pkg()._root(org_id)
    if not member_auth.principal(request, root).is_owner:
        return _error(403, "forbidden", "连接器只有所有者能看和改")
    if not read and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "改连接器需要已认证的所有者")
    try:
        result = await action(root)
    except custom_connectors.ConnectorError as error:
        return _error(error.status, error.code, str(error))
    return JSONResponse(result, headers={"Cache-Control": "no-store"}) if result is not None \
        else Response(status_code=204)


@router.get(_ORG + "/connectors/custom")
async def custom_connector_list(org_id: str, request: Request):
    from src.web import app_connectors
    from src.workflow.workbench import custom_connectors

    async def run(root):
        return await asyncio.to_thread(
            lambda: {"servers": [app_connectors.server(item) for item in custom_connectors.servers(root)]})
    return await _connector_call(request, org_id, run, read=True)


@router.post(_ORG + "/connectors/custom")
async def custom_connector_connect(org_id: str, request: Request):
    from src.web import app_connectors
    from src.workflow.workbench import custom_connectors
    body = await _body(request)

    async def run(root):
        result = await custom_connectors.connect(root, body)
        if "server" in result:
            result = {**result, "server": app_connectors.server(result["server"])}
        return result
    return await _connector_call(request, org_id, run)


@router.post(_ORG + "/connectors/custom/{server_id}/refresh")
async def custom_connector_refresh(org_id: str, server_id: str, request: Request):
    from src.web import app_connectors
    from src.workflow.workbench import custom_connectors

    async def run(root):
        return app_connectors.server(await custom_connectors.refresh(root, server_id))
    return await _connector_call(request, org_id, run)


@router.put(_ORG + "/connectors/custom/{server_id}/tools")
async def custom_connector_tools(org_id: str, server_id: str, request: Request):
    from src.web import app_connectors
    from src.workflow.workbench import custom_connectors
    body = await _body(request)

    async def run(root):
        return app_connectors.server(await asyncio.to_thread(custom_connectors.save_tools, root, server_id, body))
    return await _connector_call(request, org_id, run)


@router.delete(_ORG + "/connectors/custom/{server_id}", status_code=204)
@router.delete(_ORG + "/connectors/{server_id}", status_code=204)
async def connector_disconnect(org_id: str, server_id: str, request: Request):
    from src.workflow.workbench import custom_connectors

    async def run(root):
        await asyncio.to_thread(custom_connectors.disconnect, root, server_id)
    return await _connector_call(request, org_id, run)


@router.patch(_ORG + "/connectors/{server_id}")
async def connector_rename(org_id: str, server_id: str, request: Request):
    from src.web import app_connectors
    from src.workflow.workbench import custom_connectors
    body = await _body(request)

    async def run(root):
        label = body.get("label") if isinstance(body, dict) else None
        return app_connectors.connection(await asyncio.to_thread(custom_connectors.rename, root, server_id, label))
    return await _connector_call(request, org_id, run)


async def _connector_unsupported(request: Request, org_id: str):
    from src.web import app_connectors
    from src.workflow.workbench import custom_connectors

    async def run(_root_path):
        raise custom_connectors.ConnectorError("connector.unsupported", app_connectors.UNSUPPORTED, 409)
    return await _connector_call(request, org_id, run)


@router.post(_ORG + "/connectors")
async def connector_with_key(org_id: str, request: Request):
    """官方目录是空的：不存一份用不上的连接。"""
    return await _connector_unsupported(request, org_id)


@router.post(_ORG + "/connectors/oauth/complete")
async def connector_oauth_complete(org_id: str, request: Request):
    return await _connector_unsupported(request, org_id)


@router.post(_ORG + "/connectors/{connector}/oauth/start")
async def connector_oauth_start(org_id: str, connector: str, request: Request):
    return await _connector_unsupported(request, org_id)


@router.get(_ORG + "/github-app", member=member_auth.ALLOW)
async def github_app_info(org_id: str, request: Request):
    """Report the unsupported installation state so Desktop can show its off status."""
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if who.is_owner and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "读取服务器的 GitHub App 状态需要已认证的所有者")
    setup = ({"source": None, "slug": None, "htmlUrl": None, "state": "off", "canCreate": False}
             if who.is_owner else None)
    return JSONResponse({"installable": False, "installations": [], "setup": setup, "ownerCreates": False},
                        headers={"Cache-Control": "no-store"})


# ── 个人 Vault：无原值读取，不参与 Agent 工具或共享 ────────────────────────────

_VAULT = _ORG + "/vault"


_VAULT_ITEMS = _VAULT + "/items"


_VAULT_ITEM = _VAULT_ITEMS + "/{item_id}"


_VAULT_HEADERS = {"Cache-Control": "no-store"}


async def _vault_body(request: Request, limit: int) -> dict:
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise app_personal_vault.VaultError(415, "vault.invalid", "个人 Vault 只接受 JSON 请求")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > limit:
            raise app_personal_vault.too_large()
        raw.extend(chunk)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        raise app_personal_vault.VaultError(422, "vault.invalid", "个人 Vault 请求格式无效")
    return body


async def _vault_call(request: Request, org_id: str, action, *, body_limit: int = 0):
    root = _pkg()._root(org_id)
    loopback = {"127.0.0.1", "::1"}
    local = (request.url.scheme == "http" and request.url.hostname in loopback and request.client
             and request.client.host in loopback and not any(header in request.headers for header in (
                 "forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto",
             )))
    if request.url.scheme != "https" and not local:
        return _error(403, "vault.secure_transport_required", "个人 Vault 需要 HTTPS 或本机回环连接")
    who = _who(request, root)
    if who is None or (who.is_owner and not app_staff.owner_proof(request)):
        return _error(403, "forbidden", "个人 Vault 需要已验证的空间身份")
    account = None if who.is_owner else request.state.member_account["id"]

    def call(body):
        if _who(request, root) != who:
            raise app_personal_vault.VaultError(403, "forbidden", "当前身份不能使用个人 Vault")
        return action(app_personal_vault.PersonalVault(root, who.id, member_account=account), body)

    try:
        body = await _vault_body(request, body_limit) if body_limit else None
        result = await asyncio.to_thread(call, body)
        if result is None:
            return Response(status_code=204, headers=_VAULT_HEADERS)
        return JSONResponse(result, headers=_VAULT_HEADERS)
    except app_personal_vault.VaultError as error:
        return _error(error.status, error.code, str(error))


@router.get(_VAULT, member=member_auth.ALLOW)
async def vault_overview(org_id: str, request: Request):
    return await _vault_call(request, org_id, lambda vault, _: vault.overview())


@router.get(_VAULT_ITEM, member=member_auth.ALLOW)
async def vault_item(org_id: str, item_id: str, request: Request):
    return await _vault_call(request, org_id, lambda vault, _: vault.item(item_id))


@router.post(_VAULT + "/import", member=member_auth.ALLOW)
async def vault_import_csv(org_id: str, request: Request):
    return await _vault_call(request, org_id, lambda vault, body: vault.import_csv(body),
                             body_limit=app_personal_vault.MAX_CSV_BODY)


@router.post(_VAULT + "/keys", member=member_auth.ALLOW)
async def vault_import_keys(org_id: str, request: Request):
    return await _vault_call(request, org_id, lambda vault, body: vault.import_keys(body),
                             body_limit=app_personal_vault.MAX_KEYS_BODY)


@router.post(_VAULT_ITEMS, member=member_auth.ALLOW)
async def vault_create(org_id: str, request: Request):
    return await _vault_call(request, org_id, lambda vault, body: vault.create(body),
                             body_limit=app_personal_vault.MAX_BODY)


@router.patch(_VAULT_ITEM, member=member_auth.ALLOW)
async def vault_update(org_id: str, item_id: str, request: Request):
    return await _vault_call(request, org_id, lambda vault, body: vault.update(item_id, body),
                             body_limit=app_personal_vault.MAX_BODY)


@router.delete(_VAULT_ITEM, status_code=204, member=member_auth.ALLOW)
async def vault_remove(org_id: str, item_id: str, request: Request):
    return await _vault_call(request, org_id, lambda vault, _: vault.remove(item_id))


@router.get(_ORG + "/mail/providers", member=member_auth.ALLOW)
async def mail_providers(org_id: str, request: Request):
    from src.workflow.members.mailboxes import PRESETS
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    # 团队邮箱只有所有者能接（主人 2026-11-24 定）；Gmail / Outlook（Composio）这里没有
    return {"composio": False, "imap": who.is_owner, "presets": PRESETS if who.is_owner else []}


async def _mail_call(org_id: str, request: Request, action, *, status: int = 200, read: bool = False):
    """团队邮箱：只给所有者；改要带所有者证明（读和 AI 密钥一样不要求，列表里没有授权码）。
    连接失败回 422，code 是界面认的 MailConnectError。"""
    from src.plugins.mail import MailError
    from src.workflow.members.mailboxes import MailboxError
    root = _pkg()._root(org_id)
    if not member_auth.principal(request, root).is_owner:
        return _error(403, "forbidden", "团队邮箱只有所有者能管")
    if not read and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "团队邮箱只有已认证的所有者能改")
    try:
        result = await asyncio.to_thread(action, root)
    except MailError as error:
        return _error(422, error.code, str(error))
    except MailboxError as error:
        return _error(error.status, error.code, str(error))
    except OSError:
        return _error(503, "unavailable", "邮箱登记暂时读不出来")
    if result is None:
        return Response(status_code=204)
    return JSONResponse(result, status_code=status, headers={"Cache-Control": "no-store"})


@router.get(_ORG + "/mail/accounts", member=member_auth.empty({'accounts': []}))
async def mail_accounts(org_id: str, request: Request):
    from src.web import app_mail
    return await _mail_call(org_id, request, lambda root: {"accounts": app_mail.accounts(root)}, read=True)


@router.post(_ORG + "/mail/accounts/imap")
async def connect_mail_imap(org_id: str, body: Dict[str, Any], request: Request):
    from src.web import app_mail
    return await _mail_call(org_id, request, lambda root: {"account": app_mail.connect(root, body)})


@router.post(_ORG + "/mail/accounts/composio")
async def connect_mail_composio(org_id: str, request: Request):
    root = _pkg()._root(org_id)
    if not member_auth.principal(request, root).is_owner or not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", "团队邮箱只有已认证的所有者能管")
    return _error(409, "mail.composio_unavailable", "这里没有 Gmail / Outlook 的一键连接：用 IMAP 和客户端专用密码接")


@router.patch(_ORG + "/mail/accounts/{account_id}")
async def update_mail_account(org_id: str, account_id: str, body: Dict[str, Any], request: Request):
    from src.web import app_mail
    return await _mail_call(org_id, request, lambda root: {"account": app_mail.update(root, account_id, body)})


@router.delete(_ORG + "/mail/accounts/{account_id}", status_code=204)
async def disconnect_mail_account(org_id: str, account_id: str, request: Request):
    from src.workflow.members.mailboxes import Mailboxes
    return await _mail_call(org_id, request, lambda root: Mailboxes(root).remove(account_id))


@router.get(_ORG + "/mail/accounts/{account_id}/folders")
async def mail_folders(org_id: str, account_id: str, request: Request):
    from src.web import app_mail
    return await _mail_call(org_id, request, lambda root: {"folders": app_mail.folders(root, account_id)},
                            read=True)


@router.get(_ORG + "/mail/accounts/{account_id}/suggested-addresses")
async def mail_suggested_addresses(org_id: str, account_id: str, request: Request):
    from src.web import app_mail
    return await _mail_call(org_id, request, lambda root: {
        "addresses": app_mail.suggested_addresses(root, account_id)}, read=True)


def _mailbox_staff(root: str, agent_id: str) -> str:
    from src.workflow.members.mailboxes import MailboxError
    staff_id = _staff_of(root, agent_id)
    if staff_id is None:
        raise MailboxError(404, "not_found", "没有这个 agent（主助理用的是自己的邮件插件）")
    return staff_id


@router.get(_ORG + "/agents/{agent_id}/mail")
async def agent_mail(org_id: str, agent_id: str, request: Request):
    from src.web import app_mail
    return await _mail_call(org_id, request, lambda root: {
        "mailboxes": app_mail.agent_mailboxes(root, _mailbox_staff(root, agent_id))}, read=True)


@router.put(_ORG + "/agents/{agent_id}/mail/{account_id}")
async def set_agent_mail(org_id: str, agent_id: str, account_id: str, body: Dict[str, Any], request: Request):
    from src.web import app_mail
    return await _mail_call(org_id, request, lambda root: app_mail.set_agent(
        root, _mailbox_staff(root, agent_id), account_id, body))


# ── 私人日历 ──────────────────────────────────────────────────────────────

_CALENDAR = _ORG + "/calendar"


async def _calendar_call(org_id, request, action, *, listing=False, create=False):
    root = _pkg()._root(org_id)
    actor = _who(request, root)
    if actor is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if actor.is_owner and not app_staff.owner_proof(request):
        if listing and not views.owner_connection():
            return app_calendar.calendar_range()
        return _error(403, "owner_proof_required", "私人日历需要已认证的同源会话")

    def execute():
        if actor.is_member:
            permissions = app_members.permission_keys(root, actor)
            if not permissions:
                return _error(403, "forbidden", _NOT_MEMBER)
            if create and "post" not in permissions:
                return _error(403, "forbidden", "你没有创建日程的权限")
        return action(PrivateCalendar(root, actor), actor)

    try:
        return await asyncio.to_thread(execute)
    except CalendarError as error:
        return _error(error.status, error.code, str(error))
    except (OSError, sqlite3.Error):
        return _error(409, "calendar.unavailable", "无法读取或保存日历记录")
    except OverflowError:
        return _error(400, "calendar.invalid", "日程日期超出范围")
    except ValueError as error:
        return _error(400, "calendar.invalid", str(error))


@router.get(_CALENDAR, member=member_auth.ALLOW)
async def calendar_list(org_id: str, request: Request, start: Optional[str] = Query(None, alias="from"),
                        to: Optional[str] = None, timezone: Optional[str] = None):
    return await _calendar_call(org_id, request, lambda calendar, actor: app_calendar.listing(
        calendar, actor, *date_range(start, to),
        timezone if timezone is not None else app_calendar.workspace_timezone(calendar.root),
        civil_dates=timezone is not None), listing=True)


@router.post(_CALENDAR + "/events", status_code=201, member=member_auth.ALLOW)
async def calendar_create(org_id: str, request: Request, body: Dict[str, Any]):
    return await _calendar_call(org_id, request, lambda calendar, _actor: calendar.create(
        body, app_calendar.workspace_timezone(calendar.root)), create=True)


@router.patch(_CALENDAR + "/events/{event_id}", member=member_auth.ALLOW)
async def calendar_update(org_id: str, event_id: str, request: Request, body: Dict[str, Any]):
    return await _calendar_call(org_id, request, lambda calendar, _actor: calendar.update(event_id, body))


@router.delete(_CALENDAR + "/events/{event_id}", member=member_auth.ALLOW)
async def calendar_delete(org_id: str, event_id: str, request: Request, scope: str | None = None,
                          occurrence_start: str | None = Query(None, alias="occurrenceStart")):
    result = await _calendar_call(org_id, request, lambda calendar, _actor: calendar.delete(
        event_id, scope=scope, occurrence_start=occurrence_start))
    return result if isinstance(result, Response) else Response(status_code=204)


# ── Wiki ───────────────────────────────────────────────────────────────────

_WIKI = _ORG + "/wiki"


class _WikiMessageSource(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["message"]
    channelId: str = Field(min_length=1, max_length=128)
    messageId: str = Field(min_length=1, max_length=128)


class _WikiAppend(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: str = Field(min_length=1, max_length=MAX_BODY)
    source: _WikiMessageSource


async def _wiki_call(request, org_id, action, *, listing=False, source=None, read_body=None):
    from src.workflow.members.registry import Damaged, Missing, Refused

    root = _pkg()._root(org_id)
    actor = _who(request, root)
    if actor is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if actor.is_owner and not app_staff.owner_proof(request):
        if listing and not views.owner_connection():
            return {"pages": []}
        return _error(403, "owner_proof_required", "Wiki 需要已认证的同源会话")

    def wiki_for_reader():
        return _wiki_for(root, actor)

    def execute():
        if source is None:
            wiki = wiki_for_reader()
            return action(wiki, raw) if read_body is not None else action(wiki)
        if not is_team_channel(source.channelId):
            return _error(409, "wiki_source_unsupported", "目前只能从加入的公开团队频道摘录消息")
        with app_channels.channels(root).public_message(actor, source.channelId, source.messageId) as message:
            return action(wiki_for_reader(), message)

    try:
        raw = await read_body(request) if read_body is not None else None
        return await asyncio.to_thread(execute)
    except WikiError as error:
        return _error(error.status, error.code, str(error))
    except Missing:
        return _error(404, "wiki_source_not_found", "没有这个来源消息")
    except Refused as error:
        return _error(409, "wiki_source_unsupported", str(error))
    except (Damaged, OSError, sqlite3.Error, ValueError):
        return _error(409, "unavailable", "无法读取或保存 Wiki 记录")


@router.get(_WIKI + "/pages", member=member_auth.ALLOW)
async def wiki_pages(org_id: str, request: Request, deleted: bool = False):
    return await _wiki_call(request, org_id, lambda wiki: wiki.listing(deleted=deleted), listing=True)


@router.get(_WIKI + "/graph", member=member_auth.ALLOW)
async def wiki_graph(org_id: str, request: Request):
    return await _wiki_call(request, org_id, lambda wiki: wiki.graph())


@router.get(_WIKI + "/reads", member=member_auth.ALLOW)
async def wiki_reads(org_id: str, request: Request):
    # There is no agent Wiki reader, so no agent usage can contribute to this ranking.
    return await _wiki_call(request, org_id, lambda _wiki: [])


@router.get(_WIKI + "/search", member=member_auth.ALLOW)
async def search_wiki(org_id: str, request: Request, q: str = ""):
    return await _wiki_call(request, org_id, lambda wiki: wiki.search(q))


@router.get(_WIKI + "/folder-audience")
async def wiki_folder_audience(org_id: str, request: Request, folder: str = ""):
    return await _wiki_call(request, org_id, lambda wiki: wiki.folder_audience(folder))


@router.put(_WIKI + "/folder-audience")
async def narrow_wiki_folder_audience(org_id: str, body: Dict[str, Any], request: Request):
    return await _wiki_call(request, org_id, lambda wiki: wiki.narrow_folder_audience(body))


async def _wiki_import_body(request: Request) -> bytearray:
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise WikiError(415, "invalid", "Markdown 导入只接受 JSON 请求")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > _pkg()._MAX_WIKI_IMPORT_BYTES:
            raise WikiError(413, "wiki_import_too_large", "Markdown 导入批次太大")
        raw.extend(chunk)
    return raw


@router.post(_WIKI + "/import", member=member_auth.ALLOW)
async def import_wiki_notes(org_id: str, request: Request):
    def import_notes(wiki, raw):
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            raise WikiError(422, "invalid", "Markdown 导入请求格式无效")
        return wiki.import_notes(data)

    return await _wiki_call(request, org_id, import_notes, read_body=_wiki_import_body)


@router.get(_WIKI + "/import/github")
async def preview_wiki_github(org_id: str, request: Request, url: str = Query(..., max_length=2048)):
    from src.web import app_wiki_github

    def plan(wiki):
        if not wiki.reader.actor.is_owner:
            raise WikiError(403, "forbidden", "GitHub 导入需要通过认证的工作区所有者")
        return app_wiki_github.parse_link(url)

    target = await _wiki_call(request, org_id, plan)
    if isinstance(target, Response):
        return target
    try:
        data = await app_wiki_github.fetch_notes(target)
    except WikiError as error:
        return _error(error.status, error.code, str(error))
    return Response(data, media_type="application/zip",
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.post(_WIKI + "/pages", status_code=201, member=member_auth.ALLOW)
async def create_wiki_page(org_id: str, body: Dict[str, Any], request: Request):
    return await _wiki_call(request, org_id, lambda wiki: wiki.create(body))


@router.get(_WIKI + "/pages/{slug}", member=member_auth.ALLOW)
async def wiki_page(org_id: str, slug: str, request: Request):
    return await _wiki_call(request, org_id, lambda wiki: wiki.get(slug))


@router.put(_WIKI + "/pages/{slug}", member=member_auth.ALLOW)
async def update_wiki_page(org_id: str, slug: str, body: Dict[str, Any], request: Request):
    return await _wiki_call(request, org_id, lambda wiki: wiki.update(slug, body))


@router.post(_WIKI + "/pages/{slug}/append", member=member_auth.ALLOW)
async def append_wiki_page(org_id: str, slug: str, body: _WikiAppend, request: Request):
    return await _wiki_call(request, org_id, lambda wiki, message: wiki.append(slug, body.text, message),
                            source=body.source)


@router.delete(_WIKI + "/pages/{slug}", status_code=204, member=member_auth.ALLOW)
async def remove_wiki_page(org_id: str, slug: str, request: Request):
    return await _wiki_call(request, org_id, lambda wiki:
                            _team_receipt(lambda: wiki.remove(slug)))


@router.post(_WIKI + "/pages/{slug}/rename", member=member_auth.ALLOW)
@router.post(_WIKI + "/pages/{slug}/move", member=member_auth.ALLOW)
@router.post(_WIKI + "/pages/{slug}/pin", member=member_auth.ALLOW)
@router.post(_WIKI + "/pages/{slug}/lock", member=member_auth.ALLOW)
@router.post(_WIKI + "/pages/{slug}/context", member=member_auth.ALLOW)
async def change_wiki_page(org_id: str, slug: str, body: Dict[str, Any], request: Request):
    action = request.url.path.rsplit("/", 1)[1]
    attribute = {"rename": "title", "move": "folder", "pin": "pinned", "lock": "locked", "context": "on"}[action]
    if set(body) != {attribute}:
        return _error(400, "invalid", f"必须提供 {attribute}")
    value = body[attribute]
    if action == "context":
        if type(value) is not bool:
            return _error(400, "invalid", "必须指定是否进入上下文")
        return await _wiki_call(request, org_id, lambda wiki: wiki.context(slug, value))
    return await _wiki_call(request, org_id, lambda wiki: wiki.change(slug, attribute, value))


@router.put(_WIKI + "/pages/{slug}/audience")
async def narrow_wiki_audience(org_id: str, slug: str, body: Dict[str, Any], request: Request):
    return await _wiki_call(request, org_id, lambda wiki: wiki.narrow_audience(slug, body))


@router.get(_WIKI + "/pages/{slug}/history", member=member_auth.ALLOW)
async def wiki_history(org_id: str, slug: str, request: Request):
    return await _wiki_call(request, org_id, lambda wiki: wiki.history(slug))


@router.get(_WIKI + "/pages/{slug}/versions/{version}", member=member_auth.ALLOW)
async def wiki_version(org_id: str, slug: str, version: int, request: Request):
    return await _wiki_call(request, org_id, lambda wiki: wiki.version(slug, version))


@router.put(_WIKI + "/bulk/agents", member=member_auth.ALLOW)
async def set_wiki_page_agents(org_id: str, body: Dict[str, Any], request: Request):
    root = _pkg()._root(org_id)

    def known_agents():
        try:
            return frozenset(row["id"] for row in app_channels.channel_agents(root).values())   # 派活的 agent 才读得到
        except (OSError, ValueError):
            return frozenset()
    return await _wiki_call(request, org_id, lambda wiki: wiki.set_agents(body, known_agents=known_agents()))


@router.post(_WIKI + "/bulk/delete", member=member_auth.ALLOW)
async def remove_wiki_pages(org_id: str, body: Dict[str, Any], request: Request):
    return await _wiki_call(request, org_id, lambda wiki: wiki.remove_many(body))


@router.post(_WIKI + "/trash/restore", member=member_auth.ALLOW)
async def restore_wiki_pages(org_id: str, body: Dict[str, Any], request: Request):
    if set(body) != {"ids"}:
        return _error(400, "invalid", "请选择要恢复的页面")
    return await _wiki_call(request, org_id, lambda wiki: wiki.restore(body["ids"]))


@router.post(_WIKI + "/trash/purge")
async def purge_wiki_pages(org_id: str, body: Dict[str, Any], request: Request):
    return await _wiki_call(request, org_id, lambda wiki: wiki.purge(body))


# ── 日历的邀请与 agent 的日程提议、提醒、团队模板、沙箱设置（如实回答或照实读取）──────────

def _owner_only(request: Request, org_id: str):
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if who.is_owner and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", _NEEDS_OWNER)
    return None


class _Rsvp(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    status: Literal["accepted", "declined", "tentative", "yes", "no", "maybe"]


@router.post(_ORG + "/calendar/events/{event_id}/rsvp")
async def calendar_rsvp(org_id: str, event_id: str, body: _Rsvp, request: Request):
    """日历只有自己的日程，没有发给别人的邀请：没有可回复的邀请。"""
    return _owner_only(request, org_id) or _error(404, "calendar.invitation_not_found", "这里的日程都是自己的，没有要回复的邀请")


@router.post(_ORG + "/calendar/proposals/{proposal_id}/confirm")
@router.post(_ORG + "/calendar/proposals/{proposal_id}/dismiss")
async def calendar_proposal(org_id: str, proposal_id: str, request: Request):
    """agent 还不会提日程提议：没有这条提议。"""
    return _owner_only(request, org_id) or _error(404, "calendar.proposal_not_found", "没有这条日程提议")


@router.get(_ORG + "/reminders")
async def reminders(org_id: str, request: Request):
    """提醒还没有单独的存储：空列表（日程和例行工作在日历里）。"""
    return _owner_only(request, org_id) or JSONResponse({"reminders": []}, headers={"Cache-Control": "no-store"})


@router.post(_ORG + "/reminders")
async def create_reminder(org_id: str, body: Dict[str, Any], request: Request):
    return _owner_only(request, org_id) or _error(409, "reminder.unavailable",
                                                  "单独的提醒还没有：可以在日历里建日程，或让助理排一条例行工作")


@router.delete(_ORG + "/reminders/{reminder_id}")
async def delete_reminder(org_id: str, reminder_id: str, request: Request):
    return _owner_only(request, org_id) or _error(404, "reminder.not_found", "没有这条提醒")


@router.get(_ORG + "/team-templates")
async def team_templates(org_id: str, request: Request, locale: str = Query("", max_length=16)):
    """还没有现成的团队模板：空列表（agent 在新建页一个个建）。"""
    return _owner_only(request, org_id) or JSONResponse({"templates": []}, headers={"Cache-Control": "no-store"})


@router.post(_ORG + "/team-templates/{template_id}/use")
async def use_team_template(org_id: str, template_id: str, request: Request):
    return _owner_only(request, org_id) or _error(404, "team_template.not_found", "没有这个团队模板")


def _sandbox_settings() -> Dict[str, Any]:
    """照实：命令执行开关只在服务的环境里（VORTOONE_ENABLE_SHELL，全仓唯一一处）；跑命令前确认门每次都问人。"""
    from src.sandbox.policy import shell_enabled
    # 超时取命令工具的默认值（agents/shell.py:run_command 的 300 秒），这里没有另外的上限
    return {"enabled": shell_enabled(), "execTimeoutSeconds": 300, "maxTimeoutSeconds": 300, "requireApproval": True}


@router.get(_ORG + "/sandbox-settings")
async def sandbox_settings(org_id: str, request: Request):
    refused = _owner_only(request, org_id)
    if refused or _who(request, _pkg()._root(org_id)).is_member:
        return refused or _error(403, "forbidden", "沙箱设置只有所有者能看")
    return JSONResponse(_sandbox_settings(), headers={"Cache-Control": "no-store"})


@router.put(_ORG + "/sandbox-settings")
async def save_sandbox_settings(org_id: str, body: Dict[str, Any], request: Request):
    """这里改不了：开关只在服务的环境里设，确认门由内核决定（不在界面上另开一个免确认的口子）。
    提交的和现在一样就照原样回。"""
    refused = _owner_only(request, org_id)
    if refused or _who(request, _pkg()._root(org_id)).is_member:
        return refused or _error(403, "forbidden", "沙箱设置只有所有者能改")
    current = _sandbox_settings()
    if set(body) - {"enabled", "execTimeoutSeconds", "requireApproval"}:
        return _error(400, "invalid", "只接受 enabled、execTimeoutSeconds、requireApproval")
    if any(body[key] != current[key] for key in body):
        return _error(409, "sandbox.settings_fixed",
                      "命令执行的开关在服务的环境里设（VORTOONE_ENABLE_SHELL），跑命令前每次都要人确认，这里不能改")
    return JSONResponse(current, headers={"Cache-Control": "no-store"})


# ── 第二批如实回答（2026-11-24）：这里还没有对应能力的，回 4xx 或空，不存一份不生效的数据 ──

def _owner_gate(request: Request, org_id: str, *, members_too: bool = False):
    """所有者要所有者证明；成员只有 members_too 时能进。返回拒绝的响应或 None。"""
    root = _pkg()._root(org_id)
    who = _who(request, root)
    if who is None:
        return _error(403, "forbidden", _NOT_MEMBER)
    if who.is_owner and not app_staff.owner_proof(request):
        return _error(403, "owner_proof_required", _NEEDS_OWNER)
    if who.is_member and not members_too:
        return _error(403, "forbidden", "这里只有所有者能用")
    return None


def _report_prefs() -> Dict[str, Any]:
    """常驻助理的早报（每日卡）和周日晚报（带一周总结，每周卡）。时间在服务环境里设
    （VORTOONE_ASSISTANT_REPORT_TIMES），没有转发地址或 IM 时两张都不发。"""
    from src.scheduling.assistant_watch import report_times, watch_enabled
    times = report_times() or ["09:00", "21:00"]
    on = watch_enabled()
    first, last = times[0], times[-1]
    return {"weekOff": not on, "day": 0, "weekHour": int(last.split(":")[0]), "dayOff": not on,
            "dayHour": int(first.split(":")[0]), "digestOff": False, "remindOff": False,
            "timezone": "UTC", "dayTimezone": "UTC", "switches": []}


@router.get(_ORG + "/team-week")
async def team_week(org_id: str, request: Request):
    return _owner_gate(request, org_id) or _no_store(_report_prefs())


@router.put(_ORG + "/team-week")
async def set_team_week(org_id: str, body: Dict[str, Any], request: Request):
    """早晚报的时间和开关在服务环境里设：和现在一样照原样回，否则如实 409。"""
    refused = _owner_gate(request, org_id)
    if refused:
        return refused
    current = _report_prefs()
    if any(key not in current or body[key] != current[key] for key in body):
        return _error(409, "team_week.fixed", "早晚报的时间在服务的环境里设（VORTOONE_ASSISTANT_REPORT_TIMES），这里改不了")
    return _no_store(current)


@router.post(_ORG + "/team-week/{message_id}")
async def act_on_team_week(org_id: str, message_id: str, body: Dict[str, Any], request: Request):
    return _owner_gate(request, org_id) or _error(404, "team_week.not_found", "早晚报里没有可以直接照做的条目")


@router.get(_ORG + "/agents/{agent_id}/merge-repositories")
async def merge_repositories(org_id: str, agent_id: str, request: Request):
    """不经审批卡就合并的仓库：没有。合并一律要人确认。"""
    return _owner_gate(request, org_id) or _no_store({"repositories": []})


@router.put(_ORG + "/agents/{agent_id}/merge-repositories")
async def set_merge_repositories(org_id: str, agent_id: str, body: Dict[str, Any], request: Request):
    refused = _owner_gate(request, org_id)
    if refused:
        return refused
    if body.get("repositories") != []:
        return _error(409, "repositories.merge_needs_approval", "合并一律要人确认，这里不开免审批合并")
    return _no_store({"repositories": []})


class _AgentCommandApproval(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    commandApproval: Literal["always", "low_risk_auto", "never"]


@router.put(_ORG + "/agents/{agent_id}/mission-command-approval")
async def set_agent_mission_command_approval(org_id: str, agent_id: str, body: _AgentCommandApproval,
                                             request: Request):
    """agent 以后的 Mission 默认怎么审批命令：只有「每次都问」，和 Mission 自己的设置一致。"""
    refused = _owner_gate(request, org_id)
    if refused:
        return refused
    if body.commandApproval != "always":
        return _error(409, "mission.approval_fixed", "Mission 里需要确认的操作每次都问，不提供自动放行")
    return _no_store({"commandApproval": "always"})


@router.delete(_ORG + "/agents/{agent_id}/holds/{hold_id}")
async def stop_agent_hold(org_id: str, agent_id: str, hold_id: str, request: Request):
    """agent 在连接的电脑上开着的程序：这里没有（等连接电脑线）。"""
    return _owner_gate(request, org_id) or _error(404, "hold.not_found", "这个 agent 没有开着的程序")


@router.get(_ORG + "/agents/{agent_id}/for-you")
async def agent_for_you(org_id: str, agent_id: str, request: Request, limit: int = Query(20, ge=1, le=100)):
    """agent 主动替人整理的东西还没有：空。"""
    return _owner_gate(request, org_id) or _no_store({"items": [], "monthCount": 0})


@router.get(_ORG + "/imports")
async def import_sources(org_id: str, request: Request):
    return _owner_gate(request, org_id) or _no_store({"sources": []})


@router.post(_ORG + "/imports")
async def apply_import(org_id: str, body: Dict[str, Any], request: Request):
    """从别的应用整包导入 agent 还没有：如实 409（Wiki、技能各有自己的导入）。"""
    return _owner_gate(request, org_id) or _error(409, "import.unavailable",
                                                  "整包导入还没有：Wiki、技能可以在各自的页面导入")


@router.post(_ORG + "/imports/files")
async def import_file(org_id: str, request: Request):
    return _owner_gate(request, org_id) or _error(409, "import.unavailable", "整包导入还没有")


@router.get(_ORG + "/blocks/{block_id}/state")
@router.put(_ORG + "/blocks/{block_id}/state")
@router.post(_ORG + "/blocks/{block_id}/draw")
async def block_state(org_id: str, block_id: str, request: Request):
    """可以多人一起改的互动块还没有（频道卡片是投票和选择卡，各有自己的接口）。"""
    return _owner_gate(request, org_id, members_too=True) or _error(404, "block.not_found", "没有这个互动块")


@router.post(_ORG + "/actions/{action_id}/undo")
@router.post(_ORG + "/actions/{action_id}/redo")
async def agent_action(org_id: str, action_id: str, request: Request):
    """agent 的操作回执还没有：没有可以撤销或重做的。"""
    return _owner_gate(request, org_id) or _error(404, "action.not_found", "没有这条操作回执")


@router.get(_ORG + "/action-cards/{message_id}")
async def action_card(org_id: str, message_id: str, request: Request):
    return _owner_gate(request, org_id) or _error(404, "action_card.not_found", "没有这张操作卡")


@router.post(_ORG + "/action-cards/{message_id}/{decision}")
async def decide_action_card(org_id: str, message_id: str, decision: str, request: Request):
    return _owner_gate(request, org_id) or _error(404, "action_card.not_found", "没有这张操作卡")


@router.post(_ORG + "/memories/{memory_id}/revert")
async def revert_memory(org_id: str, memory_id: str, request: Request):
    """记忆没有留旧版本：没法退回。要改就直接编辑或删掉。"""
    return _owner_gate(request, org_id) or _error(409, "memory.no_history", "记忆没有留旧版本，请直接编辑或删掉")


@router.post(_ORG + "/task-manager/continue")
async def task_manager_continue(org_id: str, body: Dict[str, Any], request: Request):
    """跳过额度、让同一件事接着做还没有：额度等待由额度设置决定。"""
    return _owner_gate(request, org_id) or _error(409, "task.continue_unavailable",
                                                  "还不能跳过额度接着做：可以调高额度，或停下再重新派")


@router.post(_ORG + "/team/channel-move")
async def propose_channel_move(org_id: str, body: Dict[str, Any], request: Request):
    return _owner_gate(request, org_id) or _error(409, "channel_move.unavailable",
                                                  "agent 还不会提议搬移频道：可以直接在频道设置里改分类")


@router.post("/api/app/organizations")
async def create_organization(request: Request):
    """一台服务只有一个家：这里不能再建新的空间。"""
    return _error(409, "organization.single_home", "这台服务只有一个家，不能再建新的空间")


@router.post("/api/app/feedback/files")
async def upload_feedback_file(request: Request):
    """反馈暂时只收文字：图片、视频请描述一下，或直接发给所有者。"""
    return _error(409, "feedback.files_unavailable", "反馈暂时只收文字，附件还不能上传")


@router.delete("/api/app/feedback/files/{file_id}")
async def drop_feedback_file(file_id: str, request: Request):
    return _error(404, "feedback.file_not_found", "没有这个附件")


@router.post("/api/app/feedback/offers/{message_id}")
async def feedback_offer(message_id: str, body: Dict[str, Any], request: Request):
    """agent 主动提出的反馈报告还没有：没有这条。"""
    return _error(404, "feedback.offer_not_found", "没有这条反馈提议")


# ── 零散的如实回答（2026-11-24）──────────────────────────────────────────────────

@router.post(_ORG + "/approvals/{approval_id}/cancel")
async def cancel_approval(org_id: str, approval_id: str, request: Request):
    """撤回一项提前批准、还没到时候执行的操作：这里没有提前批准（每次都当场问）。"""
    return _owner_gate(request, org_id) or _error(409, "approval.not_ahead", "这里没有提前批准的操作：每一项都在当时问你")


@router.post(_ORG + "/autonomy-proposals/{signal_id}")
async def decide_costly_proposal(org_id: str, signal_id: str, body: Dict[str, Any], request: Request):
    """agent 主动提出、没人要求的高花费工作：还没有这种提议。"""
    return _owner_gate(request, org_id) or _error(404, "autonomy_proposal.not_found", "没有这条提议")


@router.post(_ORG + "/routines/{routine_id}/continue")
async def continue_routine_usage(org_id: str, routine_id: str, request: Request):
    """额度快用完时暂停的那一次「现在接着做」：额度等待由额度设置决定，这里不跳过。"""
    return _owner_gate(request, org_id) or _error(409, "routine.continue_unavailable",
                                                  "不能跳过额度接着做：调高额度后它会自己接着做，或者停下再重新运行")


class _AgentStyle(BaseModel):
    model_config = ConfigDict(extra="allow")


@router.put(_ORG + "/me/agent-style")
async def set_agent_style(org_id: str, body: _AgentStyle, request: Request):
    """按个人改 agent 跟你说话的方式还没有：agent 的口吻在它自己的设置里（对所有人一样）。"""
    return _owner_gate(request, org_id, members_too=True) or _error(
        409, "agent_style.unavailable", "还不能按个人改 agent 说话的方式：口吻在 agent 自己的设置里")


@router.post(_ORG + "/vault/items/{item_id}/move")
async def move_vault_item(org_id: str, item_id: str, body: Dict[str, Any], request: Request):
    """保险库没有文件夹：没有可以移去的地方。"""
    return _owner_gate(request, org_id) or _error(409, "vault.no_folders", "保险库没有文件夹，条目不用移动")


class _EmailUndo(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    token: str = Field(min_length=1, max_length=200)


@router.post("/api/app/email-undo")
async def undo_email_change(body: _EmailUndo, request: Request):
    """「不是我改的」：从旧邮箱收到的通知点进来（可能没登录）。换回旧邮箱，所有登录都结束。"""
    from src.workflow.members.accounts import Damaged, EmailHeld, LinkGone, MemberAccounts
    if not member_auth.same_origin(request):
        return _error(403, "forbidden", "这里现在不能撤回")
    root = os.getcwd()
    try:
        _, member_id, restored = await asyncio.to_thread(MemberAccounts(root).undo_email, body.token)
        if member_id:
            await asyncio.to_thread(MemberRegistry(root).set_member_email, member_id, restored)
    except LinkGone as error:
        return _error(404, "email.undo_gone", str(error))
    except EmailHeld as error:
        return _error(409, "email.held", str(error))
    except (Damaged, OSError):
        return _error(503, "unavailable", "暂时撤回不了")
    return JSONResponse({"email": restored}, headers={"Cache-Control": "no-store"})
