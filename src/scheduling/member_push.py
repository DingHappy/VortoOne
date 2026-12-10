"""成员手机推送的巡检（ADR-033 第 5 条），跟着助理巡检每分钟一轮。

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
from typing import Any, Awaitable, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

Candidates = Callable[[str, str], Awaitable[Optional[List[Dict[str, Any]]]]]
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


def _has_targets(root: str, member_id: str) -> bool:
    from src.gateway.member_devices import MemberDevices
    try:
        return bool(MemberDevices(root, member_id).push_targets())
    except Exception:  # noqa: BLE001 —— 登记读不出来：这一轮不推
        return False


def plan(candidates: List[Dict[str, Any]], seen: List[str], held: int, *, categories: Dict[str, bool],
         quiet: bool) -> Dict[str, Any]:
    """纯判定：这一轮推哪几句、攒下几条。返回 ``{"send": [正文], "held": 攒着的条数, "seen": [这一轮的 id]}``。"""
    known = set(seen)
    fresh = [item for item in candidates if item["id"] not in known]
    urgent = [item["text"] for item in fresh if item["urgent"]]
    normal: List[str] = []
    topics: Dict[str, List[int]] = {}              # 话题 → [在 normal 里的位置, 这一轮几次]
    for item in fresh:
        if item["urgent"] or not categories.get(item["category"], False):
            continue
        group = item.get("group")
        if group in topics:
            # 同一话题短时间内多次 @ 同一人只推一条（ADR-038 第 11 节第 3 条）
            topics[group][1] += 1
            continue
        if group is not None:
            topics[group] = [len(normal), 1]
        normal.append(item["text"])
    for index, count in topics.values():
        if count > 1:
            normal[index] = f"有人在频道的同一个话题里 @了你 {count} 次"
    send = urgent[:MAX_URGENT]
    if len(urgent) > MAX_URGENT:
        send.append(f"还有 {len(urgent) - MAX_URGENT} 件事在等你处理，打开 VortoOne 查看")
    if quiet:
        held += len(normal)
    else:
        if held:
            send.append(f"安静时段里有 {held} 条新消息，打开 VortoOne 查看")
            held = 0
        if len(normal) > MAX_SINGLE:
            send.append(f"有 {len(normal)} 条新消息，打开 VortoOne 查看")
        else:
            send.extend(normal)
    return {"send": send, "held": held, "seen": [item["id"] for item in candidates]}


async def patrol(ctx) -> None:
    from src.gateway import mobile_push
    from src.workflow.members import phone_push_prefs as prefs
    if _candidates is None or not mobile_push.configured():
        return
    state = ctx.state.setdefault(STATE_KEY, {})
    roster = _roster(ctx.root)
    for member_id in list(state):
        if member_id not in roster:
            del state[member_id]                       # 移出的人不留记录
    for member_id in roster:
        if not _has_targets(ctx.root, member_id):
            state.pop(member_id, None)                 # 没有能推的手机：下次登记时重新记现状
            continue
        try:
            candidates = await _candidates(ctx.root, member_id)
            settings = prefs.view(ctx.root, member_id)
        except Exception:  # noqa: BLE001 —— 一个人读不出来不拖累别人
            logger.warning("成员推送这一轮没读出来", exc_info=True)
            continue
        if candidates is None:
            continue
        mine = state.get(member_id)
        if mine is None:
            state[member_id] = {"seen": [item["id"] for item in candidates], "held": 0}
            continue
        decided = plan(candidates, mine.get("seen") or [], int(mine.get("held") or 0),
                       categories=settings["categories"], quiet=prefs.in_quiet(settings["quiet"], ctx.now))
        if decided["send"] and member_id not in _roster(ctx.root):
            state.pop(member_id, None)
            continue
        for text in decided["send"]:
            await mobile_push.push_member(ctx.root, member_id, text)
        state[member_id] = {"seen": decided["seen"], "held": decided["held"]}


__all__ = ["patrol", "plan", "set_member_push_candidates"]
