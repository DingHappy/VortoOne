"""成员的手机（ADR-033 第 1、4 条）：成员在自己的 Desktop 上添加、批准、移除手机；所有者能看、能撤销。

- 成员这一组（``/me/phones``）只给在册成员，所有者的手机仍在「在手机上打开」里用 VortoTech 账号登录。
  写入都在 ``MemberRegistry.while_member_active`` 里做：移出成员和批准他的手机不会交错。
- 所有者这一组（``/members/{id}/phones``）只给设备名、登记和到期时间、最近一次登记推送的时间，
  不给核对码，也没有推送内容可给。
- 「能不能添加」要两样都在：手机入口地址（``VORTOONE_MOBILE_PUBLIC_ORIGIN``）配好了，并且打开了
  ``VORTOONE_MEMBER_PHONES=1``（手机 App 支持成员登录、手机入口放行成员路由之后才打开）。没打开时
  能看、能移除，不能开放配对窗口。
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from src.gateway.member_devices import MAX_PHONES, MemberDevices
from src.workflow.members.registry import MemberRegistry, Missing

QR_VERSION = 1


class PhonesUnavailable(RuntimeError):
    """这台服务还不能给成员添加手机（见模块说明）。"""


def _iso(stamp: Optional[int]) -> Optional[str]:
    return None if stamp is None else datetime.fromtimestamp(stamp, timezone.utc).isoformat()


def phone_origin() -> Optional[str]:
    """手机入口地址；没打开成员手机或地址没配好时是 None。"""
    if os.getenv("VORTOONE_MEMBER_PHONES", "").strip() != "1":
        return None
    from src.gateway.account_access import account_origin
    try:
        return account_origin(os.getenv("VORTOONE_MOBILE_PUBLIC_ORIGIN", ""))
    except ValueError:
        return None


def _device(item: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": item["id"], "name": item["name"], "createdAt": _iso(item["created_at"]),
            "expiresAt": _iso(item["expires_at"]), "pushOn": item["push_on"]}


def overview(root: str, member_id: str) -> Dict[str, Any]:
    store = MemberDevices(root, member_id)
    devices = [_device(item) for item in store.active()]
    origin = phone_origin()
    pairing = store.overview()
    window = store.window_id()
    opened = None
    if window and origin and pairing["window_expires_at"]:
        qr = json.dumps({"v": QR_VERSION, "origin": origin, "member": member_id, "window": window},
                        separators=(",", ":"))
        opened = {"qr": qr, "expiresAt": _iso(pairing["window_expires_at"])}
    requests = [{"id": item["id"], "name": item["name"], "code": item["code"], "expiresAt": _iso(item["expires_at"]),
                 "status": item["status"]} for item in pairing["pairings"] if item["status"] == "pending"]
    return {"devices": devices, "max": MAX_PHONES,
            "pairing": {"available": origin is not None, "open": opened, "requests": requests}}


def set_pairing(root: str, who: Any, open_window: bool) -> Dict[str, Any]:
    store = MemberDevices(root, who.id)
    with MemberRegistry(root).while_member_active(who):
        if open_window:
            if phone_origin() is None:
                raise PhonesUnavailable("手机 App 还不能用成员账号登录")
            store.open_window()
        else:
            store.window(False)
    return overview(root, who.id)


def decide(root: str, who: Any, request_id: str, code: str, approve: bool) -> Dict[str, Any]:
    store = MemberDevices(root, who.id)
    with MemberRegistry(root).while_member_active(who):
        store.decide(request_id, code, approve)
    return overview(root, who.id)


def revoke(root: str, who: Any, device_id: str) -> Dict[str, Any]:
    store = MemberDevices(root, who.id)
    with MemberRegistry(root).while_member_active(who):
        store.revoke(device_id)
    return overview(root, who.id)


def _in_roster(root: str, member_id: str) -> None:
    if member_id not in (MemberRegistry(root).snapshot().get("members") or {}):
        raise Missing("没有这个成员")


def member_phones(root: str, member_id: str) -> Dict[str, Any]:
    """所有者看某个成员的手机：只列还有效的，不含核对码和推送内容。"""
    _in_roster(root, member_id)
    phones = [{"id": item["id"], "name": item["name"], "createdAt": _iso(item["created_at"]),
               "expiresAt": _iso(item["expires_at"]), "pushRefreshedAt": _iso(item["push_refreshed_at"])}
              for item in MemberDevices(root, member_id).active()]
    return {"phones": phones}


def revoke_member_phone(root: str, member_id: str, device_id: str) -> Dict[str, Any]:
    _in_roster(root, member_id)
    MemberDevices(root, member_id).revoke(device_id)
    return member_phones(root, member_id)


__all__ = ["PhonesUnavailable", "decide", "member_phones", "overview", "phone_origin", "revoke", "revoke_member_phone", "set_pairing"]
