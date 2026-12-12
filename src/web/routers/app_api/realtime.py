"""新版界面 WebSocket 实时连接（/api/ws）路由。"""
from __future__ import annotations

import asyncio
import json
import os
from typing import Dict
from fastapi import Response, WebSocket, WebSocketDisconnect
from src.gateway import app_protocol as F
from src.web import app_views as views
from src.web import app_channels, app_staff, member_auth
from ._common import _codex_channel, _pkg

router = member_auth.MemberAPIRouter()


# ── 实时连接 ─────────────────────────────────────────────────────────────────

@router.websocket("/api/ws")
async def app_socket(websocket: WebSocket):
    """每个空间一条连接。订阅与主助理的私聊后，经桥收到这段会话的消息、运行状态和审批事件；
    实时只是尽力而为，界面在重连和订阅确认后会重新读取，内容以读取为准。"""
    from src.web.auth import ws_token_ok
    from src.web import app_member_realtime, app_presence
    from src.agents.principal import OWNER, Principal
    from src.workflow.members import inbox_events
    root = os.getcwd()
    owner = ws_token_ok(websocket)
    member = None if owner else app_member_realtime.identity(websocket, root)
    if (not owner and member is None) or websocket.query_params.get("orgId") != views.home_id(root):
        await websocket.close(code=1008)
        return
    if member is not None:
        await app_member_realtime.serve(websocket, root, member)
        return
    await websocket.accept()
    bridge = None
    watches: Dict[str, asyncio.Task] = {}
    actor = Principal(OWNER, views.owner_id(root), root)

    def team_session_valid():
        return app_staff.owner_proof(websocket)

    owner_authenticated = team_session_valid()
    presence = app_presence.connected(root, actor.id) if owner_authenticated or not views.owner_connection() else None
    inbox_sub = inbox_events.subscribe(root, actor.id) if owner_authenticated else None
    inbox = asyncio.create_task(app_member_realtime.watch_inbox(
        websocket, root, actor, team_session_valid, inbox_sub,
    )) if inbox_sub is not None else None
    try:
        await websocket.send_json(F.make_app_frame(F.READY, orgId=views.home_id(root), userId=actor.id))
        while True:
            try:
                frame = json.loads(await websocket.receive_text())
            except ValueError:
                continue
            kind = frame.get("type") if isinstance(frame, dict) else None
            if kind == "ping":
                await websocket.send_json(F.make_app_frame(F.PONG))
            elif kind == "subscribe":
                channel = str(frame.get("channelId") or "")
                if channel.startswith("codexdm_"):
                    codex = await _codex_channel(views.home_id(root), channel, websocket)
                    if isinstance(codex, Response):
                        code = "owner_proof_required" if codex.status_code == 403 else "not_found"
                        await websocket.send_json(F.make_app_frame(F.ERROR, code=code, channelId=channel))
                    else:
                        if channel not in watches:
                            watches[channel] = asyncio.create_task(app_staff.watch(
                                websocket, root, codex[1], codex_session=codex[2]))
                        await websocket.send_json(F.make_app_frame(F.SUBSCRIBED, channelId=channel))
                elif app_channels.is_streamed_channel(channel):
                    if not team_session_valid():
                        await websocket.send_json(F.make_app_frame(F.ERROR, code="owner_proof_required", channelId=channel))
                    else:
                        await app_channels.subscribe_channel(websocket, root, actor, channel, watches,
                                                             session_valid=team_session_valid)
                elif views.is_main_dm(root, channel):
                    bridge = await _pkg().main_chat_bridge(root)
                    bridge.subscribe(websocket, local_owner=views.local_approval_allowed(websocket))
                    await websocket.send_json(F.make_app_frame(F.SUBSCRIBED, channelId=channel))
                elif views.member_for_channel(root, channel) and not app_staff.owner_proof(websocket):
                    await websocket.send_json(
                        F.make_app_frame(F.ERROR, code="owner_proof_required", channelId=channel))
                elif views.member_for_channel(root, channel):
                    if channel not in watches:
                        watches[channel] = asyncio.create_task(
                            app_staff.watch(websocket, root, views.member_for_channel(root, channel)))
                    await websocket.send_json(F.make_app_frame(F.SUBSCRIBED, channelId=channel))
                else:
                    await websocket.send_json(F.make_app_frame(F.ERROR, code="not_found", channelId=channel))
            elif kind == "unsubscribe":
                channel = str(frame.get("channelId") or "")
                if bridge is not None and views.is_main_dm(root, channel):
                    bridge.unsubscribe(websocket)
                watch = watches.pop(channel, None)
                if watch is not None:
                    watch.cancel()
                await websocket.send_json(F.make_app_frame(F.UNSUBSCRIBED, channelId=channel))
    except WebSocketDisconnect:
        return
    finally:
        if presence is not None:
            app_presence.disconnected(presence)
        if inbox_sub is not None:
            inbox_sub.close()
        tasks = [*watches.values()]
        if inbox is not None:
            tasks.append(inbox)
        for watch in tasks:
            watch.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if bridge is not None:
            bridge.unsubscribe(websocket)
