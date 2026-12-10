"""席位与排班（ADR-038 第 5 节第 9–11 条）。

一个角色可以有多个席位（同一角色、不同引擎的 agent）。事情交给角色时（按角色交接、规格书交接给开发、
交付后请测试），框架从这个角色在频道里的 agent 中挑一个来做，而不是把它们全叫起来：

1. 先排除不能用的：这件事不是所有者发起的时，跳过所有者个人订阅和在所有者电脑上写代码的席位（最初发起人，
   同第 4 节第 3 条）；角色卡写了「换一家」的席位，和交付方同一家就跳过；本机记账显示额度用完的跳过。
2. 剩下的按顺序挑：手上没活的先；订阅先、按量付费（原生 agent 走 API）后；订阅里最先刷新、还有剩余的
   窗口先（额度到点作废，先用快作废的）；剩得多的先。
3. 一个都不能用时不叫任何 agent，在话题里说明为什么（额度用完时写预计什么时候刷新）。
   这个角色还有人时改为 @ 人。

排班只决定叫谁；被叫的 agent 照旧按角色卡放行、按最初发起人封顶、过刹车。点名 @ 某个 agent 不经排班。
"""
from __future__ import annotations

import math
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.web import app_views as views

NATIVE_VENDOR = "VortoOne"
SUBSCRIPTION, METERED = 0, 1


def _cards(root: str) -> Dict[str, Any]:
    from src.web.app_team_cards import effective_cards
    return effective_cards(root)["cards"]


def _vendor(row: Dict[str, Any]) -> str:
    from src.agents.harness_registry import get_harness_spec
    if row.get("personalCodex"):
        return "OpenAI / ChatGPT"
    harness = str(row.get("harnessId") or "")
    spec = get_harness_spec(harness) if harness else None
    return spec.vendor if spec is not None else NATIVE_VENDOR


def _engine(row: Dict[str, Any]) -> str:
    return "codex" if row.get("personalCodex") else str(row.get("harnessId") or "")


def describe_seats(root: str, handles: Iterable[str], *, now: Optional[float] = None) -> Dict[str, Dict[str, Any]]:
    """handle → 席位信息：引擎、哪一家、订阅还是按量、是不是个人订阅、额度。"""
    from src.agents.harness_quotas import seat_quota
    wanted = set(handles)
    out: Dict[str, Dict[str, Any]] = {}
    stamp = time.time() if now is None else now
    for row in views.agents(root):
        handle = str(row.get("handle") or "")
        if handle not in wanted:
            continue
        engine = _engine(row)
        quota = seat_quota(root, engine, now_ts=stamp) if engine else {"blocked": "", "resetsAt": None,
                                                                         "remaining": None}
        out[handle] = {"handle": handle, "id": row["id"], "engine": engine, "vendor": _vendor(row),
                       "tier": SUBSCRIPTION if engine else METERED,
                       "ownerOnly": bool(row.get("localSubscription") or row.get("writesCode")
                                         or row.get("personalCodex")),
                       **quota}
    return out


def _busy(root: str, channel_id: str) -> set:
    from src.workflow.tasks.tasks import TaskLedger
    try:
        records = TaskLedger(root).active_channel_records(channel_id)
    except OSError:
        return set()
    return {str(((task.collaboration or {}).get("dispatch") or {}).get("member") or "") for task in records}


def rank(seats: List[Dict[str, Any]], *, busy: Iterable[str] = ()) -> List[Dict[str, Any]]:
    """纯排序：没活的先 → 订阅先 → 最先刷新的窗口先 → 剩得多的先 → handle。"""
    occupied = set(busy)

    def key(seat: Dict[str, Any]) -> Tuple:
        resets = seat.get("resetsAt")
        remaining = seat.get("remaining")
        return (seat["handle"] in occupied, seat["tier"], resets if resets is not None else math.inf,
                -(remaining if remaining is not None else 0.0), seat["handle"])
    return sorted(seats, key=key)


def pick(root: str, channel_id: str, role: str, rows: List[Dict[str, Any]], *, initiator: Optional[str],
         exclude: Iterable[str] = (), after: Optional[str] = None) -> Tuple[List[str], List[str]]:
    """在频道成员 rows 里给 role 挑人。返回 (要 @ 的 handle, 要在话题里说明的话)。

    after：交付方 agent 的 handle（「换一家」据此比较）；initiator：最初发起的成员 id，所有者发起为 None。"""
    from src.workflow.members.team_cards import BUILTIN_ROLES
    cards = _cards(root)
    skip = set(exclude)
    title = BUILTIN_ROLES.get(role, {}).get("title", role)

    def role_of(row: Dict[str, Any]) -> str:
        kind = "agent" if row.get("type") == "agent" else "person"
        return str((cards.get(f"{kind}:{row.get('id')}") or {}).get("role") or "")

    holders = [row for row in rows if row.get("handle") and row["handle"] not in skip and role_of(row) == role]
    people = [str(row["handle"]) for row in holders if row.get("type") != "agent"]
    agents = [str(row["handle"]) for row in holders if row.get("type") == "agent"]
    if not agents:
        return people, []
    seats = describe_seats(root, [*agents, *([after] if after else [])])
    previous = seats.get(after) if after else None
    notes: List[str] = []
    usable: List[Dict[str, Any]] = []
    blocked: List[Dict[str, Any]] = []
    for handle in agents:
        seat = seats.get(handle)
        if seat is None:
            continue
        card = cards.get(f"agent:{seat['id']}") or {}
        if initiator and seat["ownerOnly"]:
            notes.append(f"@{handle} 用的是所有者本人的订阅或电脑，这件事不是所有者发起的，跳过")
        elif card.get("crossVendor") and previous is not None and previous["vendor"] == seat["vendor"]:
            notes.append(f"@{handle} 和交付方是同一家（{seat['vendor']}），角色卡要求换一家，跳过")
        elif seat["blocked"]:
            notes.append(f"@{handle}：{seat['blocked']}，跳过")
            blocked.append(seat)
        else:
            usable.append(seat)
    if usable:
        chosen = rank(usable, busy=_busy(root, channel_id))[0]
        return [chosen["handle"]], notes
    notes.append(f"「{title}」角色在这个频道里眼下没有能用的 agent 席位"
                 + ("，改为请人来做" if people else "：额度刷新或拉进别的席位后再 @ 它" if blocked
                    else "：拉进能用的席位后再 @ 它"))
    return people, notes


def note_text(notes: List[str]) -> str:
    """排班说明：一句话放在话题消息末尾。@ 改成全角，免得说明里提到的席位被叫起来。"""
    return ("（排班：" + "；".join(notes) + "）").replace("@", "＠") if notes else ""
