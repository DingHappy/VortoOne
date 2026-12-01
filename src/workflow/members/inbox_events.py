"""成员收件箱的按人事件投递通道（进程内实时唤醒）。

此前成员的 Desktop ``/api/ws`` 每 10 秒轮询一次自己的收件箱（``app_member_realtime``）。
本模块提供轻量的按 ``(规范化工作区根路径, 成员 id)`` 唤醒订阅表：

- 成员收件箱（``member_inbox``）、``@我`` 状态（``app_mentions``）、成员间私聊（``direct_messages``）、
  团队频道 ``@`` 提及与已读（``channels``）、成员私人助理待批确认（``app_member_assistant``）以及
  代批确认变更（``app_bridge``）在写入成功后立即通知对应成员；
- 仅传递「某位成员的收件箱可能有变化」的唤醒信号，不跨成员共享载荷，实际推送前仍由
  ``app_member_realtime`` 按该成员当前会话与权限重新读取并校验；
- 线程安全：同步工作线程、后台巡检和事件循环线程均可调用 ``notify_*``。
"""
from __future__ import annotations

import asyncio
import os
import threading
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

_LOCK = threading.Lock()
_SUBSCRIBERS: Dict[Tuple[str, str], Set["InboxSubscription"]] = {}


def _canonical_root(root: str) -> str:
    return os.path.realpath(str(root or ""))


class InboxSubscription:
    """单个成员实时连接的收件箱唤醒句柄，退出时务必 ``close()`` 或用 ``with`` 块释放。"""

    def __init__(
        self,
        root_key: str,
        member_id: str,
        loop: asyncio.AbstractEventLoop,
        *,
        is_channel_watched: Optional[Callable[[str], bool]] = None,
    ) -> None:
        self.root_key = root_key
        self.member_id = member_id
        self._loop = loop
        self._event = asyncio.Event()
        self._is_channel_watched = is_channel_watched
        self._closed = False

    def clear(self) -> None:
        """在读取收件箱之前清掉旧信号，确保读盘期间新到的事件不会被吞掉。"""
        self._event.clear()

    def _wake_on_loop(self, channel_id: Optional[str]) -> None:
        if self._closed:
            return
        if channel_id is not None and self._is_channel_watched is not None:
            if self._is_channel_watched(channel_id):
                return
        self._event.set()

    def signal(self, *, channel_id: Optional[str] = None) -> bool:
        """跨线程安全地唤醒订阅方；事件循环已关闭时返回 False 供清理。"""
        if self._closed or self._loop.is_closed():
            return False
        try:
            self._loop.call_soon_threadsafe(self._wake_on_loop, channel_id)
        except RuntimeError:
            return False
        return True

    async def wait(self, timeout: Optional[float] = None) -> bool:
        """等待下一次唤醒；超时返回 False，收到唤醒信号返回 True。"""
        if timeout is None:
            await self._event.wait()
            return True
        if timeout <= 0:
            return self._event.is_set()
        try:
            await asyncio.wait_for(self._event.wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        key = (self.root_key, self.member_id)
        with _LOCK:
            bucket = _SUBSCRIBERS.get(key)
            if bucket is not None:
                bucket.discard(self)
                if not bucket:
                    _SUBSCRIBERS.pop(key, None)

    def __enter__(self) -> "InboxSubscription":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def subscribe(
    root: str,
    member_id: str,
    *,
    is_channel_watched: Optional[Callable[[str], bool]] = None,
) -> InboxSubscription:
    """在当前事件循环上登记一位成员的收件箱实时唤醒。"""
    loop = asyncio.get_running_loop()
    root_key = _canonical_root(root)
    member = str(member_id or "").strip()
    sub = InboxSubscription(root_key, member, loop, is_channel_watched=is_channel_watched)
    if member:
        with _LOCK:
            _SUBSCRIBERS.setdefault((root_key, member), set()).add(sub)
    return sub


def _deliver(targets: List[InboxSubscription], *, channel_id: Optional[str] = None) -> int:
    delivered = 0
    dead: List[InboxSubscription] = []
    for sub in targets:
        if sub.signal(channel_id=channel_id):
            delivered += 1
        else:
            dead.append(sub)
    for sub in dead:
        sub.close()
    return delivered


def notify_member(root: str, member_id: str, *, channel_id: Optional[str] = None) -> int:
    """立即唤醒指定成员在本工作区上的所有在线实时连接。"""
    member = str(member_id or "").strip()
    if not member:
        return 0
    key = (_canonical_root(root), member)
    with _LOCK:
        targets = list(_SUBSCRIBERS.get(key) or ())
    return _deliver(targets, channel_id=channel_id) if targets else 0


def notify_members(root: str, member_ids: Iterable[str], *, channel_id: Optional[str] = None) -> int:
    """批量唤醒多位指定成员（自动去重）。"""
    unique = {str(mid or "").strip() for mid in member_ids}
    unique.discard("")
    if not unique:
        return 0
    root_key = _canonical_root(root)
    targets: List[InboxSubscription] = []
    with _LOCK:
        for member in unique:
            bucket = _SUBSCRIBERS.get((root_key, member))
            if bucket:
                targets.extend(bucket)
    return _deliver(targets, channel_id=channel_id) if targets else 0


def notify_workspace(root: str, *, exclude: Optional[str] = None) -> int:
    """唤醒本工作区上除 ``exclude`` 外的全部在线成员连接（用于代批确认等工作区级变化）。"""
    root_key = _canonical_root(root)
    excluded = str(exclude or "").strip()
    targets: List[InboxSubscription] = []
    with _LOCK:
        for (rk, member), bucket in _SUBSCRIBERS.items():
            if rk == root_key and (not excluded or member != excluded):
                targets.extend(bucket)
    return _deliver(targets) if targets else 0


def active_subscriber_count(root: Optional[str] = None, member_id: Optional[str] = None) -> int:
    """当前登记的在线订阅数（用于诊断与测试，核对断连后无泄漏）。"""
    root_key = _canonical_root(root) if root is not None else None
    member = str(member_id).strip() if member_id is not None else None
    with _LOCK:
        total = 0
        for (rk, mid), bucket in _SUBSCRIBERS.items():
            if root_key is not None and rk != root_key:
                continue
            if member is not None and mid != member:
                continue
            total += len(bucket)
        return total


def reset() -> None:
    """测试用：清空进程内所有收件箱订阅。"""
    with _LOCK:
        for bucket in _SUBSCRIBERS.values():
            for sub in bucket:
                sub._closed = True
        _SUBSCRIBERS.clear()
