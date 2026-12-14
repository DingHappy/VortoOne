"""Mobile Gateway v2 到常驻主服务的受控回环内部桥核验（ADR-036）。

只认回环来源 + 共享回环中继密钥（或同进程内存一次性密钥）+ 60 秒有效 HMAC 证明 + 明确白名单路径。
成员调用绝不通过所有者 `_token_ok`，始终经 `member_auth.admit` 的 fail-closed 策略；
所有者调用仅对白名单协作与审批路径生效，且不暴露主服务 600+ 管理与文件系统路由。
"""
from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import os
import re
from typing import Optional

from src.gateway.mobile_v2_sessions import Role, verify_bridge_principal

RELAY_HEADER = "x-vortoone-mobile-relay"
ROLE_HEADER = "x-vortoone-mobile-role"
MEMBER_HEADER = "x-vortoone-mobile-member"
DEVICE_HEADER = "x-vortoone-mobile-device"
PROOF_HEADER = "x-vortoone-mobile-proof"

_RELAY_TOKEN_ENV = "VORTOONE_APP_RELAY_TOKEN"
_ORG = r"/api/app/organizations/[A-Za-z0-9_.-]+"

# 严格白名单：只允许移动协作与审批所需的 /api/app/* 子集和 /api/ws
_BRIDGE_ALLOWLIST = tuple(
    re.compile(pattern + r"\Z")
    for pattern in (
        r"/api/app/me",
        r"/api/app/me/unread",
        rf"{_ORG}",
        rf"{_ORG}/members",
        rf"{_ORG}/people",
        rf"{_ORG}/agents",
        rf"{_ORG}/agent-status",
        rf"{_ORG}/team",
        rf"{_ORG}/dms",
        rf"{_ORG}/channels",
        rf"{_ORG}/channels/[A-Za-z0-9_.:-]+/(join|read|mute|messages|members|card)",
        # 频道附件：手机上传和电脑同一道门（能发言 + 上传文件），取用读得到这个对话即可
        rf"{_ORG}/channels/[A-Za-z0-9_.:-]+/attachments",
        rf"{_ORG}/channels/[A-Za-z0-9_.:-]+/attachments/chatt_[a-f0-9]{{32}}",
        rf"{_ORG}/messages/[A-Za-z0-9_.:-]+/reactions",
        rf"{_ORG}/threads",
        rf"{_ORG}/threads/[A-Za-z0-9_.:-]+",
        rf"{_ORG}/notifications",
        rf"{_ORG}/notifications/count",
        rf"{_ORG}/notifications/read-all",
        rf"{_ORG}/notifications/[A-Za-z0-9_.:-]+/read",
        rf"{_ORG}/approvals",
        rf"{_ORG}/approvals/[A-Za-z0-9_.:~-]+",
        rf"{_ORG}/approvals/[A-Za-z0-9_.:~-]+/(approve|refuse)",
        rf"{_ORG}/channels/[A-Za-z0-9_.:-]+/discussions/dsc_[a-f0-9]{{32}}",
        rf"{_ORG}/channels/[A-Za-z0-9_.:-]+/discussions/dsc_[a-f0-9]{{32}}/(stop|decide|send-back)",
        rf"{_ORG}/notification-prefs",
        rf"{_ORG}/invitations",
        rf"{_ORG}/active-runs",
        rf"{_ORG}/missions",
        rf"{_ORG}/missions/[A-Za-z0-9_.:-]+",
        rf"{_ORG}/missions/[A-Za-z0-9_.:-]+/deliveries",
        # 话题目标（ADR-038 第 7 步）：手机上开始 / 暂停 / 继续 / 停止、拍板、验收；设目标与拍板人管理不经手机
        rf"{_ORG}/threads/[A-Za-z0-9_.:-]+/mission",
        rf"{_ORG}/missions/[A-Za-z0-9_-]+/(start|pause|resume|stop|decisions)",
        rf"{_ORG}/missions/[A-Za-z0-9_-]+/decisions/approve-provisional",
        rf"{_ORG}/missions/[A-Za-z0-9_-]+/decisions/[A-Za-z0-9_-]+/choose",
        rf"{_ORG}/missions/[A-Za-z0-9_-]+/deliveries/[A-Za-z0-9_-]+/(accept|changes)",
        rf"{_ORG}/proposals",
        rf"{_ORG}/routines",
        rf"{_ORG}/artifacts",
        rf"{_ORG}/artifacts/files",
        rf"{_ORG}/artifacts/[A-Za-z0-9_.:-]+",
        rf"{_ORG}/artifacts/[A-Za-z0-9_.:-]+/file",
        rf"{_ORG}/wiki/pages",
        rf"{_ORG}/wiki/pages/[^/?#]+",
        r"/api/ws",
    )
)

# 只读白名单（ADR-039 第 4 步）：这些路径同一个地址既能读也能改（如用量上限），手机上先只放行读
_BRIDGE_READ_ONLY = tuple(
    re.compile(pattern + r"\Z")
    for pattern in (
        rf"{_ORG}/audit",
        rf"{_ORG}/usage/(report|weekly|plans|people|limits)",
        rf"{_ORG}/usage/people/[A-Za-z0-9_.:-]+",
    )
)
_READ_METHODS = frozenset({"GET", "HEAD"})


@dataclass(frozen=True)
class MobileBridgeCaller:
    role: Role
    member_id: Optional[str]
    device_id: str


def _is_loopback(connection) -> bool:
    client = getattr(connection, "client", None)
    host = getattr(client, "host", "") if client is not None else ""
    if host in {"127.0.0.1", "::1", "localhost", "testclient"}:
        # testclient 仅由 Starlette/httpx ASGITransport 同进程调用产生；仍必须持有进程内密钥
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _allowed_path(path: str, method: str = "") -> bool:
    if ".." in path.split("/") or "%2e" in path.lower() or "%2f" in path.lower():
        return False
    if any(pattern.match(path) for pattern in _BRIDGE_ALLOWLIST):
        return True
    return method.upper() in _READ_METHODS and any(pattern.match(path) for pattern in _BRIDGE_READ_ONLY)


def resolve_mobile_v2_bridge(connection) -> Optional[MobileBridgeCaller]:
    """核验是否来自受信任的 Mobile Gateway v2 回环内部桥；不通过一律返回 None。"""
    headers = getattr(connection, "headers", None)
    if headers is None:
        return None
    presented = str(headers.get(RELAY_HEADER, "")).strip()
    if not presented:
        return None
    if not _is_loopback(connection):
        return None

    path = str(getattr(getattr(connection, "url", None), "path", "") or "")
    if not _allowed_path(path, str(getattr(connection, "method", "") or "")):
        return None

    from src.web.auth import ct_eq

    matched_secret = ""
    env_secret = os.getenv(_RELAY_TOKEN_ENV, "").strip()
    app = getattr(connection, "app", None)
    state = getattr(app, "state", None) if app is not None else None
    inprocess_secret = str(getattr(state, "mobile_v2_inprocess_token", "") or "").strip()

    if inprocess_secret and ct_eq(presented, inprocess_secret):
        matched_secret = inprocess_secret
    elif env_secret and ct_eq(presented, env_secret):
        matched_secret = env_secret
    else:
        return None

    role_raw = str(headers.get(ROLE_HEADER, "")).strip()
    if role_raw not in {"owner", "member"}:
        return None
    role: Role = "owner" if role_raw == "owner" else "member"
    member_id = str(headers.get(MEMBER_HEADER, "")).strip() or None
    if role == "member" and not member_id:
        return None
    if role == "owner":
        member_id = None
    device_id = str(headers.get(DEVICE_HEADER, "")).strip()
    proof = str(headers.get(PROOF_HEADER, "")).strip()
    if not device_id or not proof:
        return None

    if not verify_bridge_principal(
        relay_token=matched_secret,
        role=role,
        member_id=member_id,
        device_id=device_id,
        proof=proof,
    ):
        return None
    return MobileBridgeCaller(role=role, member_id=member_id, device_id=device_id)
