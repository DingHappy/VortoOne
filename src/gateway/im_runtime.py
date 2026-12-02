"""Lightweight runtime hooks shared by web tasks and the embedded IM bridge.

This module intentionally has no dependency on web routers or concrete IM
services. It is the narrow registration point that keeps the task runtime from
knowing whether owner notifications are delivered by Telegram, DingTalk, or
some later channel.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable

OwnerNotifier = Callable[[str], Awaitable[object]]

_OWNER_NOTIFIER: OwnerNotifier | None = None
_NOTIFIER_GENERATION = object()


def set_owner_notifier(notifier: OwnerNotifier | None) -> None:
    """Register/unregister the current best-effort owner notification sink."""
    global _OWNER_NOTIFIER, _NOTIFIER_GENERATION
    _OWNER_NOTIFIER = notifier
    _NOTIFIER_GENERATION = object()


_OWNER_MEDIA_SENDER = None          # 与 _OWNER_NOTIFIER 同构：桥起来时注册，停时注销
_MEDIA_GENERATION = object()


def set_owner_media_sender(sender) -> None:
    """注册"给 owner 发媒体"的出口（签名 async (path, caption, kind) -> bool）。"""
    global _OWNER_MEDIA_SENDER, _MEDIA_GENERATION
    _OWNER_MEDIA_SENDER = sender
    _MEDIA_GENERATION = object()
    from src.agents.tools.media import set_owner_media_sender as register_sender
    register_sender(send_owner_media if sender is not None else None)


async def send_owner_media(path: str, caption: str = "", kind: str = "image") -> bool:
    """把一张图/一个文件发给已配对 owner。没有桥或通道不支持 → False（调用方降级成文本）。

    **收件人恒为 owner**，不接受调用方指定——这是它能作为出站面的前提：目标固定，
    与 web_fetch 那种"URL 由模型决定"的真外传通道性质不同。
    """
    if _OWNER_MEDIA_SENDER is None:
        return False
    try:
        return bool(await _OWNER_MEDIA_SENDER(str(path), str(caption), str(kind)))
    except Exception:  # noqa: BLE001 —— 发媒体失败不该掀翻调用方
        return False


def owner_notify_url() -> str:
    """同机持有 IM 的那个服务（本进程没有 IM 桥时，通知交给它转发）。"""
    return os.getenv("VORTOONE_OWNER_NOTIFY_URL", "").strip().rstrip("/")


def owner_delivery_configured() -> bool:
    """Whether this Runtime has an owner IM route or expects an IM bridge."""
    return bool(_OWNER_NOTIFIER is not None or owner_notify_url() or os.getenv("VORTOONE_IM", "").strip())


async def relay_owner_notice(text: str, *, source: str = "relay", timed: bool = False) -> bool:
    """POST 到 owner_notify_url 的 /api/im/notify。对端只在本地投递、不再转发，所以不会成环。

    ``timed``：主人定了时间的提醒，对端不按它自己的安静时段攒着。"""
    url = owner_notify_url()
    if not url:
        return False
    import aiohttp

    token = os.getenv("VORTOONE_API_TOKEN", "").strip()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15), trust_env=False) as client:
            payload = {"text": str(text), "source": source, **({"timed": True} if timed else {})}
            async with client.post(f"{url}/api/im/notify", json=payload, headers=headers) as response:
                return response.status < 400
    except Exception:  # noqa: BLE001 - notification failures must not break schedulers
        return False


async def notify_owner(text: str, *, relay: bool = True, timed: bool = False) -> bool:
    """Send a best-effort owner notification: this process's bridge, else the configured relay."""
    if _OWNER_NOTIFIER is None:
        if not relay:
            return False
        return await (relay_owner_notice(text, timed=True) if timed else relay_owner_notice(text))
    try:
        await _OWNER_NOTIFIER(str(text))
        return True
    except Exception:  # noqa: BLE001 - notification failures must not break schedulers
        return False


_OWNER_CONFIRM_SENDER = None       # 桥起来时注册 adapter.send_confirm：发带「批准 / 拒绝」按钮的消息
_CONFIRM_GENERATION = object()


def set_owner_confirm_sender(sender) -> None:
    """Register/unregister the bridge's button sender (same lifecycle as the owner notifier)."""
    global _OWNER_CONFIRM_SENDER, _CONFIRM_GENERATION
    _OWNER_CONFIRM_SENDER = sender
    _CONFIRM_GENERATION = object()


def register_owner_routes(notifier, confirm, media):
    """Identity-scoped cleanup: an old owner cannot clear a newer registration."""
    global _OWNER_NOTIFIER, _OWNER_CONFIRM_SENDER, _OWNER_MEDIA_SENDER
    global _NOTIFIER_GENERATION, _CONFIRM_GENERATION, _MEDIA_GENERATION
    previous = (_OWNER_NOTIFIER, _OWNER_CONFIRM_SENDER, _OWNER_MEDIA_SENDER,
                _NOTIFIER_GENERATION, _CONFIRM_GENERATION, _MEDIA_GENERATION)
    try:
        set_owner_notifier(notifier)
        set_owner_confirm_sender(confirm)
        set_owner_media_sender(media)
    except BaseException:
        _OWNER_NOTIFIER, _OWNER_CONFIRM_SENDER, _OWNER_MEDIA_SENDER = previous[:3]
        _NOTIFIER_GENERATION, _CONFIRM_GENERATION, _MEDIA_GENERATION = previous[3:]
        try:
            from src.agents.tools.media import set_owner_media_sender as restore_media
            restore_media(send_owner_media if _OWNER_MEDIA_SENDER is not None else None)
        except Exception:
            pass
        raise
    generations = (_NOTIFIER_GENERATION, _CONFIRM_GENERATION, _MEDIA_GENERATION)

    def release():
        if _NOTIFIER_GENERATION is generations[0]:
            set_owner_notifier(None)
        if _CONFIRM_GENERATION is generations[1]:
            set_owner_confirm_sender(None)
        if _MEDIA_GENERATION is generations[2]:
            set_owner_media_sender(None)

    return release


async def notify_owner_confirm(text: str, confirm_id: str, *, relay: bool = True) -> bool:
    """推一条带「批准 / 拒绝」按钮的通知；本进程没有桥（或通道不支持按钮）就退回纯文字通知。

    按钮点击由桥直接处理（只认 owner，不经过模型），见 ImBridge 的 callback 分支。
    """
    if _OWNER_CONFIRM_SENDER is None:
        return await notify_owner(text, relay=relay)
    try:
        await _OWNER_CONFIRM_SENDER(str(text), str(confirm_id))
        return True
    except Exception:  # noqa: BLE001 - fall back to plain text rather than dropping the notice
        return await notify_owner(text, relay=relay)


def start_confirmation_notice(message: str) -> asyncio.Task | None:
    """Remind the owner without granting another channel approval authority.

    The requesting client retains the confirmation future. Its caller cancels
    unfinished delivery when that confirmation closes, preventing late reminders.
    """
    if _OWNER_NOTIFIER is None:
        return None
    text = ("⚠ VortoOne 需要操作确认，请回到发起请求的客户端允许或拒绝。\n"
            "这条消息仅作提醒，在 TG 回复不会批准这项操作。\n" + str(message)[:1000])
    return asyncio.create_task(notify_owner(text))
