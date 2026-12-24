"""新版 Desktop 界面那条连接（/api/ws）的出站帧。

它和 /ws 的会话协议（protocol.py）是两条不同的线：这里每个空间一条连接、按对话订阅，
帧的名字和字段按界面的客户端合同（frontend/packages/client/src/realtime/connection.ts）。
规矩与 protocol.make_event 相同：出站帧只能经 make_app_frame 构造，类型和字段先在 OUTBOUND 登记，
缺必填或出现未登记字段即抛错。
"""

from __future__ import annotations

from typing import Any, Dict, Tuple

from src.gateway.protocol import ProtocolError

EVENT = "event"
READY = "ready"
PONG = "pong"
SUBSCRIBED = "subscribed"
UNSUBSCRIBED = "unsubscribed"
ERROR = "error"

# 类型 → (必填字段, 可选字段)
OUTBOUND: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    READY: (("orgId", "userId"), ()),
    PONG: ((), ()),
    SUBSCRIBED: (("channelId",), ()),
    UNSUBSCRIBED: (("channelId",), ()),
    ERROR: (("code",), ("channelId", "agentId")),
    # 对话事件带 channelId；给某个人的事件（收件箱）带 scope="user"。两者恰好一个，见 make_app_frame。
    EVENT: (("event",), ("channelId", "scope")),
}

# 给某个人的事件（scope="user"）：类型 → (必填字段, 可选字段)。由 user_event 校验。
USER_EVENTS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "notification.upserted": (("notification",), ("alert",)),
    "notification.removed": (("id",), ()),
    "notification.counts": (("unread", "waiting"), ()),
}

# 对话里的事件：类型 → (必填字段, 可选字段)。channelId 由 make_channel_event 统一带上。
_RUN = ("threadId", "runId", "agentId")
EVENTS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "message.created": (("messageId", "message"), ("threadId", "agentRunId", "authorUserId")),
    "channel.read": (("userId", "lastReadAt"), ()),
    "message.reactions": (("messageId", "reactions"), ()),
    "thread.updated": (("threadId", "change"), ()),
    "agent.run": ((*_RUN, "status"), ("error", "triggerMessageId", "startedAt")),
    "agent.typing": (_RUN, ()),
    "agent.delta": ((*_RUN, "assistantPreview", "seq", "text"), ()),
    "agent.tool": ((*_RUN, "tool"), ("toolUseId", "detail", "failed")),
    "run.finished": ((*_RUN, "status"), ("error",)),
    "approval.created": (("approval",), ()),
    "approval.decided": (("approval",), ()),
}


def make_app_frame(kind: str, **fields: Any) -> Dict[str, Any]:
    spec = OUTBOUND.get(kind)
    if spec is None:
        raise ProtocolError(f"未登记的界面连接帧类型: {kind!r}")
    required, optional = spec
    clean = {key: value for key, value in fields.items() if value is not None}
    missing = [key for key in required if key not in clean]
    if missing:
        raise ProtocolError(f"界面连接帧 {kind} 缺必填字段: {missing}")
    unknown = [key for key in clean if key not in set(required) | set(optional)]
    if unknown:
        raise ProtocolError(f"界面连接帧 {kind} 有未登记字段: {unknown}（先在 app_protocol.OUTBOUND 登记）")
    if kind == EVENT and ("channelId" in clean) == ("scope" in clean):
        raise ProtocolError("事件帧要么带 channelId（对话事件），要么带 scope（给某个人的事件），只能二选一")
    if kind == EVENT and "scope" in clean and clean["scope"] != "user":
        raise ProtocolError(f"未登记的事件范围: {clean['scope']!r}")
    return {"type": kind, **clean}


def user_event(kind: str, **fields: Any) -> Dict[str, Any]:
    """一条校验过的给某个人的事件，交给 make_app_frame(EVENT, scope="user", event=…) 发出。"""
    spec = USER_EVENTS.get(kind)
    if spec is None:
        raise ProtocolError(f"未登记的个人事件类型: {kind!r}")
    required, optional = spec
    clean = {key: value for key, value in fields.items() if value is not None}
    missing = [key for key in required if key not in clean]
    if missing:
        raise ProtocolError(f"个人事件 {kind} 缺必填字段: {missing}")
    unknown = [key for key in clean if key not in set(required) | set(optional)]
    if unknown:
        raise ProtocolError(f"个人事件 {kind} 有未登记字段: {unknown}（先在 app_protocol.USER_EVENTS 登记）")
    return {"type": kind, **clean}


def channel_event(channel_id: str, kind: str, **fields: Any) -> Dict[str, Any]:
    """一条校验过的对话事件，交给 make_app_frame(EVENT, …) 发出。
    tool=None 表示工具调用结束，是合同的一部分，所以保留。"""
    spec = EVENTS.get(kind)
    if spec is None:
        raise ProtocolError(f"未登记的对话事件类型: {kind!r}")
    required, optional = spec
    clean = {key: value for key, value in fields.items() if value is not None or key == "tool"}
    missing = [key for key in required if key not in clean]
    if missing:
        raise ProtocolError(f"对话事件 {kind} 缺必填字段: {missing}")
    unknown = [key for key in clean if key not in set(required) | set(optional)]
    if unknown:
        raise ProtocolError(f"对话事件 {kind} 有未登记字段: {unknown}（先在 app_protocol.EVENTS 登记）")
    return {"type": kind, "channelId": channel_id, **clean}


# /ws/workbench 使用 event 作为判别字段，保留与 /api/ws 不同的线协议。
WORKBENCH_OUTBOUND: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "subscribed": (("deskId",), ()),
    "error": (("detail",), ("status",)),
    "prompt.accepted": (("sessionId", "turnId", "state"), ()),
    "pty.output": (("sessionId", "dataB64"), ()),
    "session.state": (("sessionId", "state"), ("turnId", "exitCode", "usage")),
    "session.event": (("sessionId", "seq", "eventType", "payload"), ("turnId",)),
    "diff.dirty": (("sessionId", "deskId"), ("changedFiles", "additions", "deletions")),
}


def make_workbench_frame(event: str, **fields: Any) -> Dict[str, Any]:
    spec = WORKBENCH_OUTBOUND.get(event)
    if spec is None:
        raise ProtocolError(f"未登记的工作台事件: {event!r}")
    required, optional = spec
    if any(fields.get(k) is None for k in required) or fields.keys() - set(required) - set(optional):
        raise ProtocolError(f"工作台事件 {event} 字段不符合协议")
    # 工具刚写入时仅通知缓存失效，回合结束拿到完整 Diff 后再发送统计。
    if event == "diff.dirty" and fields.keys() & set(optional):
        if any(fields.get(k) is None for k in optional):
            raise ProtocolError("工作树 Diff 统计字段必须成组发送")
    return {"event": event, **fields}
