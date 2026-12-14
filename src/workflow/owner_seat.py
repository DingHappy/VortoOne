"""所有者转让的第 4 项：交出座位（ADR-039 第 3 步，docs/MULTI_ADMIN_TRANSFER_DESIGN.md 第 4 节、第 6 节第 4 项）。

座位本身（``workspace_owner_id``）不变，频道、看板、审计里的「所有者」跟着座位归新人。这里把挂在座位上、属于前任
这个人的凭据全部收回：

- 所有者账号整个清掉（名字、邮箱、密码），开一个给新所有者的认领链接；电脑权限随之收回（信任代次换新，
  所有者连的电脑和本机浏览器的证明一起失效）；
- 所有者的手机全部撤销（旧版手机授权和 Mobile Gateway v2 的所有者会话），新所有者重新配对；
- 生成新的主人令牌。令牌放在服务器的环境变量或 ``.env`` 里，只有管服务器的人能改，这里只生成新值、交给调用方
  打在发起人的终端里；换上并重启以后，旧令牌和所有已发的登录 Cookie（它就是令牌本身）立即失效；
- 写进团队审计：开始前写一条，写不进就不动手；做完再写一条。只记类别和数量，不记链接和令牌。

要先停服务：和导出、搬家同一把维护锁。认领链接和新令牌都是密钥，只返回给调用方，不进日志、不进审计。
"""
from __future__ import annotations

import secrets
from typing import Any, Dict

from src.utils.home_maintenance import home_maintenance


class SeatError(RuntimeError):
    """座位交不出去：审计写不进，或者某一处读不了。"""


def _revoke_owner_phones(root: str) -> int:
    from src.gateway.mobile_devices import MobileDevices
    from src.gateway.mobile_v2_sessions import MobileV2Sessions

    count = 0
    legacy = MobileDevices(root)
    for device in legacy.list()["devices"]:
        if device.get("revoked_at") is None:
            legacy.revoke(device["id"])
            count += 1
    sessions = MobileV2Sessions(root)
    for device in sessions.list_devices(role="owner"):
        if sessions.revoke(device["deviceId"], role="owner"):
            count += 1
    return count


def _audit(root: str, operation: str, **details: Any) -> bool:
    from src.gateway.audit import append_audit

    return append_audit(root, {"category": "event", "operation": operation, "actor_kind": "owner",
                               "via": "owner-handover", **details}, durable=True)


def hand_over_seat(root: str) -> Dict[str, Any]:
    """交出座位的几步本身，不拿维护锁、不写审计：给 ``owner-handover`` 在同一把锁里和导出、清除组合用。"""
    from src.workflow.members.owner_account import OwnerAccount

    phones = _revoke_owner_phones(root)
    claim, expires = OwnerAccount(root).hand_over()
    return {"claim": {"token": claim, "expires": expires}, "token": secrets.token_urlsafe(32),
            "phones_revoked": phones}


def reset_owner_seat(root: str) -> Dict[str, Any]:
    """交出座位。返回 ``claim``（给新所有者的认领令牌与过期时刻）、``token``（新的主人令牌）和撤销的数量。
    认领令牌和新令牌都是密钥：调用方只打在发起人自己的终端里。"""
    with home_maintenance(root, require_stopped=True):
        if not _audit(root, "所有者转让：开始交出座位"):
            raise SeatError("团队审计写不进去，没有动座位")
        seat = hand_over_seat(root)
        recorded = _audit(root, "所有者转让：座位已交出", phones_revoked=seat["phones_revoked"],
                          owner_account="cleared", computer_trust="revoked", owner_token="rotated")
    return {**seat, "audit_recorded": recorded}
