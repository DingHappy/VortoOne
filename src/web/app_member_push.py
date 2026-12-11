"""成员手机推送的 Web 这一半（ADR-033 第 5 条）。

- 给调度层登记「某个成员此刻有哪几条可以推」（``app_notice_inbox.push_candidates``，与他 Desktop 上的收件箱同一份）；
- 「设置 › 通知」里成员自己的推送设置：三类开关和安静时段。
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Dict, List, Optional

from src.agents.principal import MEMBER, OWNER, Principal
from src.utils.ids import workspace_owner_id


def work_alert_allowed(root, actor, now):
    """Desktop background alerts follow the existing non-urgent replies preferences."""
    from src.gateway.mobile_devices import MobileDevices, MobileStoreError
    from src.scheduling.notices import in_quiet_hours
    from src.workflow.members import phone_push_prefs

    try:
        if actor.is_owner:
            return MobileDevices(root).push_preferences().get("replies", False) and not in_quiet_hours(now)
        prefs = phone_push_prefs.view(root, actor.id)
        return prefs["categories"].get("replies", False) and not phone_push_prefs.in_quiet(prefs["quiet"], now)
    except (MobileStoreError, OSError, ValueError):
        return False


async def candidates(root: str, member_id: Optional[str], now: datetime) -> Optional[List[Dict[str, Any]]]:
    from src.web import app_mentions, app_notice_inbox, app_waiting, app_work_inbox
    from src.workflow.members.registry import Damaged, MemberRegistry, Refused
    actor = Principal(MEMBER, member_id, root) if member_id is not None else Principal(OWNER, workspace_owner_id(root), root)
    try:
        waiting = app_waiting.live_approvals(root, actor) if actor.is_member else ()
    except (Damaged, OSError, ValueError):
        return None

    def read():
        mentions = app_mentions.items(root, actor)
        work = app_work_inbox.items(root, actor)
        with MemberRegistry(root).while_actor_current(actor):
            return app_notice_inbox.push_candidates(root, member_id, waiting=waiting, mentions=mentions, work=work, now=now)
    try:
        return await asyncio.to_thread(read)
    except (Refused, Damaged, app_notice_inbox.InboxUnavailable, app_mentions.MentionsUnavailable, OSError, ValueError):
        return None


def preferences(root: str, member_id: str) -> Dict[str, Any]:
    """成员的「哪些事通知你」：和所有者那份同一个形状，另带安静时段。"""
    from src.gateway.member_devices import MemberDevices
    from src.workflow.members import phone_push_prefs
    settings = phone_push_prefs.view(root, member_id)
    return {"categories": [{"id": name, "on": on} for name, on in settings["categories"].items()],
            "phones": len(MemberDevices(root, member_id).push_targets()), "quiet": settings["quiet"]}


def change(root: str, who: Any, body: Dict[str, Any]) -> Dict[str, Any]:
    """``{"category", "on"}`` 或 ``{"quiet": {"start", "end"} 或 null}``，只改他自己的。"""
    from src.workflow.members import phone_push_prefs
    from src.workflow.members.registry import MemberRegistry
    with MemberRegistry(root).while_member_active(who):
        if set(body) == {"category", "on"}:
            phone_push_prefs.set_category(root, who.id, body["category"], body["on"])
        elif set(body) == {"quiet"}:
            phone_push_prefs.set_quiet(root, who.id, body["quiet"])
        else:
            raise ValueError("只能改一类的开关，或安静时段")
    return preferences(root, who.id)


def register() -> None:
    from src.scheduling.member_push import set_member_push_candidates
    set_member_push_candidates(candidates)


__all__ = ["candidates", "change", "preferences", "register"]
