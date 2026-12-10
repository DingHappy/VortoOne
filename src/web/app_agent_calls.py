"""agent 在话题里 @ agent（ADR-038 第 4 步）：按角色卡放行、6 轮刹车、权限按最初发起人封顶。

- **谁能叫谁**：角色卡「交给谁」两个方向都算（开发交给测试，测试也能退回给开发）；频道牵头人是 agent 时，
  它能叫这个频道里的任何 agent。没写卡的 agent 不能被 agent 叫，也不能叫别人。主助理不被 agent 叫。
- **刹车**：同一话题里最后一次有人说话之后，agent 被 agent 叫起来满 6 次就暂停，在话题里请人看一眼
  （频道牵头人是人时找他，否则找发起这件事的人，否则所有者）；那个人说一句，计数归零。
- **发起人封顶**：被叫的 agent 按这件事最初那个人的身份办事（成员发起的一路都是成员权限，写代码的 agent、
  所有者个人订阅的 agent 照旧叫不动）。被叫的 agent 读到的叫它的话是外部内容。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from src.agents.principal import MEMBER, OWNER, Principal
from src.web import app_views as views

log = logging.getLogger(__name__)
BRAKE_ROUNDS = 6


def _store(root: str):
    from src.workflow.members.agent_relays import AgentRelays
    from src.workflow.members.registry import MemberRegistry
    return AgentRelays(MemberRegistry(root).directory)


def actor_of(root: str, initiator: Optional[str]) -> Principal:
    return Principal(MEMBER, initiator, root) if initiator else Principal(OWNER, views.owner_id(root), root)


def _cards(root: str) -> Dict[str, Any]:
    from src.web.app_team_cards import effective_cards
    return effective_cards(root)["cards"]


def may_call(root: str, channel_id: str, caller: str, callee: str, cards: Optional[Dict[str, Any]] = None) -> bool:
    """caller、callee 是 agent 的 handle。"""
    cards = cards if cards is not None else _cards(root)
    caller_id, callee_id = views.member_agent_id(root, caller), views.member_agent_id(root, callee)
    lead = str((cards.get(f"channel:{channel_id}") or {}).get("lead") or "")
    if lead == f"agent:{caller_id}":
        return True
    mine, theirs = cards.get(f"agent:{caller_id}") or {}, cards.get(f"agent:{callee_id}") or {}
    if not mine.get("role") or not theirs.get("role"):
        return False
    return theirs["role"] in (mine.get("handoff") or []) or mine["role"] in (theirs.get("handoff") or [])


def last_human(root: str, service, channel_id: str, thread: str) -> str:
    """话题里最后一条人说的话的时间（不算框架以所有者名义代发的）；没有返回空串。"""
    owner = Principal(OWNER, views.owner_id(root), root)
    rows = service.messages(owner, channel_id, thread=thread, limit=100)
    people = [row for row in rows if (row.get("author") or {}).get("type") == "person"]
    skip = _store(root).framework_posts(row["id"] for row in people)
    stamps = [str(row.get("createdAt") or "") for row in people if row["id"] not in skip]
    return max(stamps) if stamps else ""


def check_brake(root: str, service, channel_id: str, thread: str, caller: str,
                initiator: Optional[str]) -> bool:
    """还能叫返回 True；到了上限返回 False（这一段第一次到时在话题里请人看一眼）。"""
    since = last_human(root, service, channel_id, thread)
    store = _store(root)
    if store.rounds_since(channel_id, thread, since) < BRAKE_ROUNDS:
        return True
    if store.pause_once(channel_id, thread, since):
        _ask_for_a_look(root, service, channel_id, thread, caller, initiator)
    return False


def _ask_for_a_look(root: str, service, channel_id: str, thread: str, caller: str, initiator: Optional[str]) -> None:
    from src.web.app_team_tools import _people_handles
    from src.workflow.members.registry import Damaged, Missing, Refused
    handles = _people_handles(root)
    lead = str((_cards(root).get(f"channel:{channel_id}") or {}).get("lead") or "")
    who = (handles.get(lead[7:]) if lead.startswith("person:") else "") or (
        handles.get(initiator) if initiator else "") or handles.get(views.owner_id(root)) or "owner"
    text = (f"【暂停】这个话题里 agent 之间已经连续来回 {BRAKE_ROUNDS} 轮、没人参与，先停下。"
            f"@{who} 请看一眼：回一句（或 @ 要接着做的 agent）后它们再继续。")
    try:
        from src.web import app_channels
        note = app_channels.channels(root).post_as_agent(channel_id, caller, views.member_agent_id(root, caller),
                                                         text, thread=thread, client=f"brake:{channel_id}:{thread}:{who}")
        notify_owner(root, note)
    except (Missing, Damaged, Refused, OSError, ValueError):
        log.info("刹车提醒没发出", exc_info=True)


def owner_mentioned(root: str, message: Dict[str, Any]) -> bool:
    """agent 发的这条里 @ 了所有者（成员被 @ 由成员推送巡检负责，见 scheduling/member_push.py）。"""
    from src.web.app_mentions import _token
    from src.web.app_team_tools import _people_handles
    if (message.get("author") or {}).get("type") != "agent":
        return False
    handle = _people_handles(root).get(views.owner_id(root))
    return bool(handle and _token(handle).search(str(message.get("body") or "")))


def notify_owner(root: str, message: Dict[str, Any]) -> None:
    """agent @ 所有者（交接、请拍板、点名）时推到所有者手机（ADR-038 第 11 节第 3 条）。
    走所有者的通知投递器：安静时段攒着；按话题去重，同一话题一小时内多次 @ 只推一条；不放消息原文。"""
    import asyncio

    from src.scheduling.notices import make_notifier
    if not owner_mentioned(root, message):
        return
    topic = f"{message.get('channelId')}:{message.get('threadId') or message.get('id')}"
    notify = make_notifier(root, source=f"channel-mention:{topic}", mobile_category="replies")
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(notify("有 agent 在频道话题里 @了你，打开 VortoOne 查看"))
    _PENDING.add(task)
    task.add_done_callback(_PENDING.discard)


_PENDING: set = set()


def relay(root: str, message: Dict[str, Any], *, caller: str, initiator: Optional[str]) -> Dict[str, Any]:
    """agent 发出的一条消息里 @ 了别的 agent：放行的叫起来（要在事件循环线程里调用）。
    返回 {"called": [...], "refused": [...], "paused": bool}。"""
    from src.gateway.audit import append_audit
    from src.web import app_channel_agents, app_channels
    from src.web.app_channel_agents import MAIN_CHANNEL_AGENT
    outcome: Dict[str, Any] = {"called": [], "refused": [], "paused": False}
    channel_id = str(message.get("channelId") or "")
    thread = str(message.get("threadId") or message.get("id") or "")
    if not channel_id or not message.get("body"):
        return outcome
    try:
        notify_owner(root, message)
    except Exception:  # noqa: BLE001 —— 推送是附加的，不影响接力
        log.info("没能推给所有者", exc_info=True)
    service = app_channels.channels(root)
    actor = actor_of(root, initiator)
    try:
        mentioned = app_channel_agents.mentioned(root, service, actor, channel_id, str(message["body"]))
    except Exception:  # noqa: BLE001
        log.info("读不出 @ 了谁", exc_info=True)
        return outcome
    targets = [handle for handle in mentioned if handle not in (caller, MAIN_CHANNEL_AGENT)]
    if not targets:
        return outcome
    cards = _cards(root)
    allowed = [handle for handle in targets if may_call(root, channel_id, caller, handle, cards)]
    outcome["refused"] = [handle for handle in targets if handle not in allowed]
    print("DBG", caller, targets, allowed, {k: v for k, v in cards.items() if k.startswith("agent:")})
    if not allowed:
        return outcome
    if not check_brake(root, service, channel_id, thread, caller, initiator):
        outcome["paused"] = True
        return outcome
    _store(root).record(channel_id, thread, caller, allowed, str(message["id"]), initiator)
    append_audit(root, {"category": "decision", "decision": "allowed", "decision_source": "agent",
                        "operation": "agent 在话题里叫 agent", "operation_kind": "execute", "agent": caller,
                        "callees": allowed, "channel": channel_id, "message": message["id"],
                        "initiator": initiator or views.owner_id(root)})
    app_channel_agents.call(root, service, actor, channel_id, message, handles=allowed)
    outcome["called"] = allowed
    return outcome


def describe(outcome: Dict[str, Any]) -> str:
    """给发消息的 agent 看的一句话。"""
    parts: List[str] = []
    if outcome.get("called"):
        parts.append("已叫 " + "、".join(f"@{handle}" for handle in outcome["called"]) + " 接着做")
    if outcome.get("refused"):
        parts.append("、".join(f"@{handle}" for handle in outcome["refused"])
                     + " 没被叫起来：按角色卡你们之间没有交接关系，要人 @ 它")
    if outcome.get("paused"):
        parts.append(f"话题里 agent 之间已经连续 {BRAKE_ROUNDS} 轮没人参与，先停下等人看")
    return ("；".join(parts) + "。") if parts else ""
