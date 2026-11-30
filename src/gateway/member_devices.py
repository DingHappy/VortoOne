"""成员自己的手机登记（ADR-033 第 1、3、4 条）。

每个成员一本，和所有者的手机登记（``gateway/mobile_devices.py``）分开存：
``<状态目录>/members/devices/<成员 id>/grants.json``。读推送目标、认凭据都只打开这一个人的那一本，
漏写一处筛选的后果只会是「推不到」，不会是「推错人」。

配对沿用 ``MobilePairing``：手机自己生成凭据，服务端只存摘要；成员在自己的 Desktop 上开放配对窗口，
手机扫的二维码里带着成员 id 和窗口 id，开始配对时两样都要对得上；批准时还要核对码一致。批准只在
这个成员自己的 Desktop 会话里做（由 Web 层核对是谁在调），所有者也批不了。

凭据的范围是 ``member:inbox``，写在每条记录里并在读取时核对。
"""
from __future__ import annotations

import hmac
import os
import shutil
from pathlib import Path
from typing import Callable
import time

from src.gateway.mobile_pairing import MobilePairing, PairingDenied
from src.utils.state_dir import state_dir
from src.workflow.members.registry import is_member_id

MEMBER_SCOPE = "member:inbox"
MAX_PHONES = 5


def devices_directory(root: str, member_id: str) -> Path:
    if not is_member_id(member_id):
        raise ValueError("成员 id 无效")
    return state_dir(root) / "members" / "devices" / member_id


class MemberDevices(MobilePairing):
    scope = MEMBER_SCOPE
    max_active = MAX_PHONES

    def __init__(self, root: str, member_id: str, *, clock: Callable[[], float] = time.time):
        super().__init__(root, clock=clock)
        self.member_id = member_id
        self.directory = devices_directory(root, member_id)
        self.path = self.directory / "grants.json"

    def _directories(self, *, create: bool = False) -> None:
        devices = self.directory.parent
        if devices.parent.is_symlink() or devices.is_symlink():
            from src.gateway.mobile_devices import MobileStoreError
            raise MobileStoreError("设备授权目录不可用")
        if create:
            devices.mkdir(mode=0o700, parents=True, exist_ok=True)
        super()._directories(create=create)

    def open_window(self) -> str:
        """开放配对窗口（5 分钟），返回窗口 id：它和成员 id 一起放进 Desktop 上的二维码。"""
        self.window(True)
        data = self._load()
        if data is None or data["pairing_window"] is None:
            raise ValueError("配对窗口没有打开")
        return data["pairing_window"]["id"]

    def window_id(self) -> str | None:
        data = self._load()
        window = data["pairing_window"] if data else None
        return window["id"] if window and self.clock() < window["expires_at"] else None

    def start(self, request_id: str, name: str, token: str, window_id: str = "") -> dict:  # type: ignore[override]
        """手机开始配对：窗口 id 要和这个成员此刻开放的窗口一致，否则一律当作没有这个窗口。"""
        current = self.window_id()
        if not isinstance(window_id, str) or not current or not hmac.compare_digest(
                current.encode("ascii"), window_id.encode("utf-8")):
            raise PairingDenied("配对二维码已失效，请在电脑上重新添加手机")
        return super().start(request_id, name, token)

    def revoke_all(self) -> int:
        """成员被移出时调用：所有设备立刻撤销，关掉配对窗口，等着的配对一律拒绝。返回撤销了几台。"""
        if self._load() is None:
            return 0
        with self._lock():
            data = self._load()
            if data is None:
                return 0
            now, count = int(self.clock()), 0
            for item in data["devices"]:
                if item["revoked_at"] is None:
                    item["revoked_at"] = now
                    count += 1
            data["pairing_window"] = None
            for item in data["pairings"]:
                if item["status"] == "pending":
                    item["status"] = "rejected"
            self._save(data)
            return count

    def active(self) -> list[dict]:
        """还有效（没撤销、没到期）的设备，带上最近一次登记推送的时间。给所有者看的也是这一份：不含核对码和推送内容。"""
        data, now = self._load(), self.clock()
        return [self.public(item) | {"push_on": bool(item.get("push")),
                                     "push_refreshed_at": (item.get("push") or {}).get("refreshed_at")}
                for item in (data["devices"] if data else [])
                if item["revoked_at"] is None and now < item["expires_at"]]


def member_stores(root: str) -> list[str]:
    """登记过手机的成员 id（不跟随符号链接）。"""
    base = state_dir(root) / "members" / "devices"
    if not base.is_dir() or base.is_symlink():
        return []
    return sorted(entry.name for entry in base.iterdir()
                  if is_member_id(entry.name) and entry.is_dir() and not entry.is_symlink())


def claim_push_token(root: str, token: str, *, keep_member: str | None) -> None:
    """一个推送令牌（一台手机上的一次安装）只挂在一个人名下（ADR-033 第 3 条）。

    登记到某个成员名下时（``keep_member`` 是他），从所有者那本和其他成员那本里摘掉；登记到所有者名下时
    （``keep_member`` 为 None），从所有成员那本里摘掉。这样一台手机换了身份就不会再收到原来那个人的通知。"""
    from src.gateway.mobile_devices import MobileDevices
    if keep_member is not None:
        MobileDevices(root).drop_push_token(token)
    for member_id in member_stores(root):
        if member_id != keep_member:
            MemberDevices(root, member_id).drop_push_token(token)


def delete_store(root: str, member_id: str) -> bool:
    """个人空间删掉时，这个成员的手机登记也整个删掉。不跟随符号链接。返回删没删。"""
    directory = devices_directory(root, member_id)
    if directory.is_symlink():
        directory.unlink()
        return True
    if not directory.exists():
        return False
    if os.name != "nt" and not shutil.rmtree.avoids_symlink_attacks:
        raise OSError("这台机器上删目录不能保证不跟随符号链接")
    shutil.rmtree(directory)
    return True


__all__ = ["MAX_PHONES", "MEMBER_SCOPE", "MemberDevices", "PairingDenied", "claim_push_token", "delete_store",
           "devices_directory", "member_stores"]
