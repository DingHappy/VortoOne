"""成员的界面实时连接：仅订阅已加入的团队频道、本人发起的专员对话和他自己的私人助理。

连上以后订阅本人收件箱的按人事件通道（``workflow/members/inbox_events``，ADR-032）：
写入新条目、``@我`` 提及、成员间私聊、已读/完成变更或待批确认变化时立刻唤醒，有新的未读条目推一条
``notification.upserted``（Desktop 据此在顶部提示、响一声，窗口在后台时弹系统通知），未读/待批数变了推
``notification.counts``；另保留低频兜底对账（``INBOX_POLL_SECONDS``）覆盖跨进程写入与推迟到期。只读他自己的那一份。

不接主人的主会话桥，不接全空间广播。会话和办事级别在每轮以及每次推送前重读，撤销立即收口。
"""
from __future__ import annotations

import asyncio
import logging
import json
from contextlib import suppress
from datetime import datetime, timezone
from typing import Callable, Optional, Tuple

from fastapi import WebSocketDisconnect

from src.agents.principal import MEMBER, Principal
from src.gateway import app_protocol as F
from src.web import (app_channels, app_member_assistant, app_members, app_presence, app_staff,
                     app_views as views, member_auth)
from src.workflow.members import inbox_events
from src.workflow.members.registry import Damaged, MemberRegistry, Missing, Refused


INBOX_POLL_SECONDS = 60.0       # 低频兜底对账间隔（正常变更由 inbox_events 按人即时唤醒）


async def _inbox_page(root: str, actor) -> Optional[dict]:
    """他此刻的收件箱（与 GET …/notifications 同一份）。读不出来返回 None，这一轮不推。"""
    from src.web import app_mentions, app_notice_inbox, app_waiting, app_work_inbox
    try:
        waiting = app_waiting.live_approvals(root, actor)      # 读会话侧的内存记录：留在事件循环线程
        if actor.is_owner:
            waiting += await asyncio.to_thread(app_waiting.staff_proposal_approvals, root)
    except (Damaged, OSError, ValueError):
        return None                                            # 例如界面偏好损坏：这一轮不推，连接照常

    def read():
        mentions = app_mentions.items(root, actor)
        # The realtime diff needs every visible request so pagination cannot look like removal.
        work = app_work_inbox.items(root, actor)
        with MemberRegistry(root).while_actor_current(actor):
            return app_notice_inbox.page(root, "all", 0, None, member_id=actor.id if actor.is_member else None,
                                         waiting=waiting, mentions=mentions, work=work)
    try:
        return await asyncio.to_thread(read)
    except (Refused, Damaged, app_notice_inbox.InboxUnavailable, app_mentions.MentionsUnavailable, OSError, ValueError):
        return None


def _request_visible(root: str, actor: Principal, request: dict) -> bool:
    service = app_channels.channels(root)
    try:
        with service.registry.while_actor_current(actor) as state, service.history.database() as conn:
            row, _, _, _ = service.person_mentions.load(conn, state, actor, request["id"])
            return row["revision"] == request["revision"]
    except (Refused, Missing, Damaged, OSError):
        return False


async def watch_inbox(socket, root: str, actor: Principal, session_valid: Callable[[], bool],
                      subscription: inbox_events.InboxSubscription) -> None:
    """Send changes from the authenticated person's current inbox projection."""
    from src.web.app_member_push import work_alert_allowed
    from src.web.app_work_inbox import KINDS

    def projected(item):
        return item.get("request") is not None or item["kind"] in KINDS

    previous = counts = None
    while session_valid():
        subscription.clear()
        try:
            page = await _inbox_page(root, actor)
        except Exception:  # noqa: BLE001 - a failed reminder read cannot break the connection
            logging.getLogger(__name__).warning("收件箱提醒这一轮没读出来", exc_info=True)
            page = None
        if page is not None and session_valid():
            current = {item["id"]: item for item in page["items"] if not actor.is_owner or projected(item)}
            if previous is not None:
                work_alert = False
                if any(item["kind"] in KINDS and previous.get(item_id) != item
                       for item_id, item in current.items()):
                    work_alert = await asyncio.to_thread(work_alert_allowed, root, actor, datetime.now(timezone.utc))
                    checked = await _inbox_page(root, actor)
                    if checked is None:
                        await subscription.wait(timeout=INBOX_POLL_SECONDS)
                        continue
                    page = checked
                    current = {item["id"]: item for item in page["items"] if not actor.is_owner or projected(item)}
                for item_id, item in current.items():
                    before = previous.get(item_id)
                    request = item.get("request")
                    new = before is None and item["doneAt"] is None
                    can_alert = item["kind"] != "mission_blocked" or bool(item["source"].get("ciRunId"))
                    alert = new and (item["readAt"] is None or work_alert and item["kind"] in KINDS and can_alert)
                    if not alert and not (projected(item) and item != before):
                        continue
                    if request and not await asyncio.to_thread(_request_visible, root, actor, request):
                        continue
                    if not session_valid():
                        return
                    await socket.send_json(F.make_app_frame(F.EVENT, scope="user", event=F.user_event(
                        "notification.upserted", notification=item, alert=alert)))
                for item_id in previous.keys() - current.keys():
                    if not projected(previous[item_id]):
                        continue
                    if not session_valid():
                        return
                    await socket.send_json(F.make_app_frame(F.EVENT, scope="user", event=F.user_event(
                        "notification.removed", id=item_id)))
            now = {"unread": page["counts"]["unread"], "waiting": page["counts"]["waiting"]}
            if counts is not None and now != counts and session_valid():
                await socket.send_json(F.make_app_frame(F.EVENT, scope="user", event=F.user_event(
                    "notification.counts", **now)))
            previous, counts = current, now
        await subscription.wait(timeout=INBOX_POLL_SECONDS)


def identity(socket, root: str) -> Optional[Tuple[str, str]]:
    if not member_auth.same_origin(socket):
        return None
    try:
        found = member_auth.account(socket)
        member = member_auth.member_id(found)
    except (ValueError, OSError):
        return None
    return (member, str(found["id"])) if member and found else None


async def serve(socket, root: str, bound: Tuple[str, str], *, interval: float = 1.0) -> None:
    actor = Principal(MEMBER, bound[0], root)

    def session_valid():
        return identity(socket, root) == bound

    def permitted(channel: str) -> Optional[str]:
        if not session_valid():
            return None
        if app_member_assistant.is_own_channel(root, actor, channel):
            return app_member_assistant.HANDLE
        try:
            staff = views.member_for_channel(root, channel)
            if staff and app_members.member_staff(root, actor, views.member_agent_id(root, staff)) == staff:
                return staff
        except (ValueError, OSError):
            pass
        return None

    class PrivateSocket:
        async def send_json(self, frame):
            # to_thread 读取后再查一次，不能把读盘期间已撤销的内容推给旧订阅。
            if not permitted(frame["channelId"]):
                await socket.close(code=1008)
                raise WebSocketDisconnect(code=1008)
            await socket.send_json(F.make_app_frame(F.EVENT, channelId=frame["channelId"], event=frame["event"]))

    class OwnSocket:
        async def send_json(self, frame):
            # 自己的私人助理：会话换人或退出就停，不把内容推给旧连接
            if not session_valid() or not permitted(frame["channelId"]):
                await socket.close(code=1008)
                raise WebSocketDisconnect(code=1008)
            await socket.send_json(F.make_app_frame(F.EVENT, channelId=frame["channelId"], event=frame["event"]))

    await socket.accept()
    watches = {}
    inbox_sub = inbox_events.subscribe(root, actor.id, is_channel_watched=watches.__contains__)
    inbox = asyncio.create_task(watch_inbox(socket, root, actor, session_valid, inbox_sub))
    pending_receive: Optional[asyncio.Task[str]] = None
    presence = app_presence.connected(root, actor.id)
    try:
        await socket.send_json(F.make_app_frame(F.READY, orgId=views.home_id(root), userId=bound[0]))
        while True:
            if not session_valid() or any(not permitted(channel) for channel in watches
                                          if not app_channels.is_streamed_channel(channel)):
                await socket.close(code=1008)
                return
            if pending_receive is None:
                pending_receive = asyncio.create_task(socket.receive_text())
            # A permission tick must not cancel a receive that already claimed an incoming frame.
            ready, _ = await asyncio.wait((pending_receive,), timeout=interval)
            if not ready:
                continue
            received = pending_receive
            pending_receive = None
            raw = received.result()
            if not session_valid():
                await socket.close(code=1008)
                return
            try:
                frame = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(frame, dict):
                continue
            kind, channel = frame.get("type"), str(frame.get("channelId") or "")
            if kind == "ping":
                await socket.send_json(F.make_app_frame(F.PONG))
            elif kind == "subscribe":
                if app_member_assistant.is_own_channel(root, actor, channel):
                    # 他自己的私人助理（ADR-032）：只要会话还是他本人就推，换人或退出立即停
                    await socket.send_json(F.make_app_frame(F.SUBSCRIBED, channelId=channel))
                    if channel not in watches:
                        watches[channel] = asyncio.create_task(app_member_assistant.watch(
                            OwnSocket(), root, actor.id, interval=interval))
                    continue
                if app_channels.is_streamed_channel(channel):
                    await app_channels.subscribe_channel(socket, root, actor, channel, watches,
                                                         session_valid=session_valid, interval=interval)
                    continue
                staff = permitted(channel)
                if not staff:
                    await socket.send_json(F.make_app_frame(F.ERROR, code="not_found", channelId=channel))
                    continue
                await socket.send_json(F.make_app_frame(F.SUBSCRIBED, channelId=channel))
                if channel not in watches:
                    watches[channel] = asyncio.create_task(app_staff.watch(
                        PrivateSocket(), root, staff, interval=interval, viewer=bound[0]))
            elif kind == "unsubscribe":
                task = watches.pop(channel, None)
                if task:
                    task.cancel()
                    with suppress(asyncio.CancelledError, WebSocketDisconnect):
                        await task
                await socket.send_json(F.make_app_frame(F.UNSUBSCRIBED, channelId=channel))
    except WebSocketDisconnect:
        pass
    finally:
        inbox_sub.close()
        app_presence.disconnected(presence)
        pending = [*watches.values(), inbox]
        if pending_receive is not None:
            pending.append(pending_receive)
        for task in pending:
            task.cancel()
        for task in pending:
            with suppress(asyncio.CancelledError, WebSocketDisconnect):
                await task
