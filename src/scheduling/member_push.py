"""成员手机推送的巡检（ADR-033 第 5 条），也检查所有者收到的频道提及。

对每个登记了推送的成员：拿他此刻收件箱里还没读的几条（由 Web 层登记读法，这一层不读界面数据），
和上一轮比，新出现的按规则决定推不推：

- 必须提醒的（等他批准、他发起的任务卡住或失败）立即推，不看类别开关，也不看安静时段；
- 其余的看他自己的类别开关，关着的不推；
- 安静时段里先攒着，结束后合成一条「安静时段里有 N 条新消息」；
- 一轮里普通消息超过 3 条，合成一条「有 N 条新消息」；
- 同一话题里的几次 @（候选带同一个 ``group``）先合成一条。

他的手机第一次出现在这里时只记下现状，不把旧账推一遍；在 Desktop 上已经读过的不在候选里，所以不会再推。
推之前再核对一次他还在册。
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, List, Optional

from src.agents.principal import OWNER_SPACE

logger = logging.getLogger(__name__)

Candidates = Callable[[str, Optional[str], datetime], Awaitable[Optional[List[Dict[str, Any]]]]]
_candidates: Optional[Candidates] = None
MAX_SINGLE = 3
MAX_URGENT = 5
STATE_KEY = "member_push"


def set_member_push_candidates(source: Optional[Candidates]) -> None:
    """Web 层登记「某个成员此刻有哪几条可以推」怎么读（返回 None 表示这一轮读不出来）。"""
    global _candidates
    _candidates = source


def _roster(root: str) -> List[str]:
    from src.workflow.members.registry import MemberRegistry
    return list((MemberRegistry(root).snapshot().get("members") or {}).keys())


def _delivery_key(item: Dict[str, Any]) -> str:
    return item.get("deliveryKey", item["id"])


def _grouped_text(items: List[Dict[str, Any]]) -> List[str]:
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for item in sorted(items, key=lambda item: not item.get("priority")):
        group = item.get("group") or _delivery_key(item)
        groups.setdefault(group, []).append(item)
    normal = []
    for grouped in groups.values():
        count = len(grouped)
        first = grouped[0]
        if count > 1:
            if first.get("priority"):
                normal.append("同一个频道话题里有事需要你处理，打开 VortoOne 查看")
            else:
                normal.append(f"有人在频道的同一个话题里 @了你 {count} 次")
        else:
            normal.append(first["text"])
    return normal


def plan(candidates: List[Dict[str, Any]], seen: List[str], held: List[str], *, categories: Dict[str, bool],
         quiet: bool) -> Dict[str, Any]:
    """Keep quiet-hour candidates by ID so the next read can discard lost access or handled items."""
    known = set(seen)
    fresh = [item for item in candidates if _delivery_key(item) not in known]
    urgent = [item["text"] for item in fresh if item["urgent"]]
    allowed = {_delivery_key(item): item for item in candidates if not item["urgent"] and categories.get(item["category"])}
    queued = [key for key in held if key in allowed]
    queued_keys = set(queued)
    normal = [item for key, item in allowed.items() if key not in known and key not in queued_keys]
    send = urgent[:MAX_URGENT]
    if len(urgent) > MAX_URGENT:
        send.append(f"还有 {len(urgent) - MAX_URGENT} 件事在等你处理，打开 VortoOne 查看")
    if quiet:
        queued.extend(map(_delivery_key, normal))
    else:
        if queued:
            count = len(_grouped_text([allowed[key] for key in queued]))
            send.append(f"安静时段里有 {count} 条新消息，打开 VortoOne 查看")
            queued = []
        messages = _grouped_text(normal)
        if len(messages) > MAX_SINGLE:
            send.append(f"有 {len(messages)} 条新消息，打开 VortoOne 查看")
        else:
            send.extend(messages)
    return {"send": send, "held": queued, "seen": list(map(_delivery_key, candidates))}


async def _check_recipient(ctx, state, member_id, candidates_for) -> None:
    from src.gateway import mobile_push
    from src.gateway.mobile_devices import MobileDevices
    from src.scheduling.notices import in_quiet_hours
    from src.workflow.members import phone_push_prefs as prefs

    key = member_id or OWNER_SPACE
    targets = await mobile_push.has_push_targets(ctx.root, member_id)
    if targets is None:
        return
    if not targets:
        state.pop(key, None)  # A later registration gets a new baseline, with no historical push.
        return
    candidates = await candidates_for(ctx.root, member_id, ctx.now)
    if candidates is None:
        return
    baseline = state.get(key)
    if baseline is None:
        state[key] = {"seen": list(map(_delivery_key, candidates)), "held": []}
        return
    if member_id is None:
        categories = MobileDevices(ctx.root).push_preferences()
        quiet = in_quiet_hours(ctx.now)
    else:
        settings = prefs.view(ctx.root, member_id)
        categories = settings["categories"]
        quiet = prefs.in_quiet(settings["quiet"], ctx.now)
    held = baseline.get("held")
    # The previous format held only a count, so there are no individual IDs to reauthorize.
    held = held if isinstance(held, list) else []
    decided = plan(candidates, baseline.get("seen") or [], held, categories=categories, quiet=quiet)
    if decided["send"]:
        candidates = await candidates_for(ctx.root, member_id, ctx.now)
        if candidates is None:
            return
        decided = plan(candidates, baseline.get("seen") or [], held, categories=categories, quiet=quiet)
    for message in decided["send"]:
        if member_id is None:
            await mobile_push.push_owner(ctx.root, message, category="replies")
        elif member_id in _roster(ctx.root):
            await mobile_push.push_member(ctx.root, member_id, message)
        else:
            state.pop(key, None)
            return
    state[key] = {"seen": decided["seen"], "held": decided["held"]}


async def patrol(ctx) -> None:
    candidates_for = _candidates
    if candidates_for is None:
        return
    state = ctx.state.setdefault(STATE_KEY, {})
    roster = _roster(ctx.root)
    for member_id in list(state):
        if member_id != OWNER_SPACE and member_id not in roster:
            del state[member_id]
    for member_id in [None, *roster]:
        try:
            await _check_recipient(ctx, state, member_id, candidates_for)
        except Exception:  # noqa: BLE001 - one recipient's unavailable store cannot block the others
            logger.warning("手机推送这一轮没完成", exc_info=True)


__all__ = ["patrol", "plan", "set_member_push_candidates"]
