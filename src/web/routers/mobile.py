"""移动端路由共享辅助函数（鉴权前提、安全传输与只读快照投影）。

旧版移动端 v1（`/api/mobile/v1/*`）、旧配对（`/api/mobile/pairing*`）与设备管理
（`/api/mobile/devices*`）共 11 条无客户端调用路由已按 ADR-043 Phase 0 退役；
现役移动端接口统一走 `/api/mobile/v2/*`（外加 iPhone 仍复用的原生 OAuth 与成员收件箱路由）。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import ipaddress

from fastapi import HTTPException, Request, Response

from src.utils.state_dir import state_dir
from src.web.auth import get_api_token, is_authed


def _private(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


def _secure_transport(request: Request) -> None:
    from src.web.trusted_transport import is_private_unix_transport

    if is_private_unix_transport(request.scope):
        return
    try:
        peer = ipaddress.ip_address(request.client.host if request.client else "")
        loopback_peer = peer.is_loopback or bool(
            getattr(peer, "ipv4_mapped", None) and peer.ipv4_mapped.is_loopback
        )
    except ValueError:
        loopback_peer = False
    if request.url.scheme != "https" and not (
        loopback_peer
        and request.url.hostname
        in {
            "localhost",
            "127.0.0.1",
            "::1",
        }
    ):
        raise HTTPException(403, "设备接口需要 HTTPS", headers={"Cache-Control": "no-store"})


def _admin(request: Request, response: Response) -> None:
    _private(response)
    _secure_transport(request)
    if not get_api_token() or not is_authed(request):
        raise HTTPException(403, "需要已配置的管理员鉴权")
    # A cross-site page must not provision a grant using an existing cookie.
    origin = request.headers.get("origin")
    if origin and origin != str(request.base_url).rstrip("/"):
        raise HTTPException(403, "设备管理需要同源请求")


def _profile(root: str) -> dict:
    from src.memory.assistant_profile import load_profile

    # Preserve the original profile's default-name semantics, omit persona/SOUL.
    return {"name": load_profile(root)["name"]}


def _main_chat(root: str) -> dict:
    from src.gateway.main_conversation import main_chat_key

    key = main_chat_key(root)
    if key is None and (state_dir(root) / "main_chat.json").exists():
        raise ValueError("unreadable main-chat registration")
    return {"sid": key[4:] if key else None}


async def _source(reader, root: str) -> dict:
    try:
        data = await asyncio.to_thread(reader, root)
    except Exception:
        # An unavailable source must not turn into a successful empty result.
        return {"status": "unavailable", "checked_at": None, "data": None}
    return {"status": "current", "checked_at": datetime.now(timezone.utc).isoformat(), "data": data}


async def read_mobile_snapshot(root: str, instance_id: str):
    sources = await asyncio.gather(
        *(_source(reader, root) for reader in (_profile, _main_chat))
    )
    return {
        "schema_version": 1,
        "instance_id": instance_id,
        "sources": dict(zip(("profile", "main_chat"), sources)),
    }
