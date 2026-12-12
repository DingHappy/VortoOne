"""额度用完换席位接着做，没有可用席位才挂起等额度（ADR-038 第 5 节第 9 条，第 4 节第 6 条）。

频道里被叫起来的 agent 做到一半额度用完了（任务上记着 ``quota``，见 ``agents/staff.py``）：

1. 按这个 agent 的角色，在频道里挑同角色的另一个席位（同一套排班：发起人、换一家、额度），让它接手
   原来那条消息，话题里留一句「X 的额度用完了，Y 接手接着做」。上下文都在话题里；写代码的半成品存成
   话题检查点（``agents/checkpoints.py``），接手的开发 agent 在新副本上先放回去再接着改。
2. 同角色眼下没有能用的席位：挂起，话题里说「在等额度，预计 N 小时后接着做」。到点再挑一次（原席位
   恢复了也算），还没有就按新的刷新时间继续等，最初挂起后等满 24 小时停下。
3. 接手和接着做都按最初发起人重新核对权限，照旧受频道每周上限约束；原席位接着做是同一条任务开新一轮。

额度用完的那件事不在话题里另发「没能完成」：说明都由这里发。
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from typing import Any, Dict, List, Optional

from src.agents.principal import OWNER, Principal
from src.web import app_channel_agents, app_channels, app_seats, app_views as views
from src.workflow.members.registry import Damaged, MemberRegistry, Missing, Refused
from src.workflow.members.seat_waits import SeatWaits, handled_key
from src.workflow.tasks.tasks import TaskLedger

log = logging.getLogger(__name__)

WAIT_SECONDS = 24 * 3600
_MAX_SLEEP = 300.0
_RETRY_SECONDS = 1800.0


def _store(root: str) -> SeatWaits:
    return SeatWaits(MemberRegistry(root).directory)


def quota_of(task: Any) -> Optional[Dict[str, Any]]:
    """额度用完失败的频道任务：返回任务上记的额度信息，否则 None。"""
    collaboration = getattr(task, "collaboration", None) or {}
    dispatch = collaboration.get("dispatch") or {}
    quota = collaboration.get("quota")
    if (getattr(task, "status", "") != "failed" or not isinstance(quota, dict) or not dispatch.get("channel")
            or not dispatch.get("channel_mention_by") or dispatch.get("mission")):
        return None
    return quota


def _role_of(root: str, staff: str) -> str:
    card = app_seats._cards(root).get(f"agent:{views.member_agent_id(root, staff)}") or {}
    return str(card.get("role") or "")


def _name(root: str, handle: str) -> str:
    agent = app_channels.channel_agents(root).get(handle) or {}
    return str(agent.get("name") or handle)


def _title(role: str) -> str:
    from src.workflow.members.team_cards import BUILTIN_ROLES
    return str(BUILTIN_ROLES.get(role, {}).get("title", role))


def _in(seconds: float) -> str:
    if seconds < 3600:
        return f"{max(1, math.ceil(seconds / 60))} 分钟后"
    return f"{round(seconds / 3600) or 1} 小时后"


def _candidates(root: str, service, owner: Principal, row: Dict[str, Any], initiator: Optional[str],
                *, exclude: tuple) -> List[str]:
    """同角色里眼下能接手的 agent 席位（排好序，只取第一个用）；没登记角色的只能等原席位。"""
    if not row["role"]:
        if row["staff"] in exclude:
            return []
        seat = app_seats.describe_seats(root, [row["staff"]]).get(row["staff"])
        return [row["staff"]] if seat is not None and not seat["blocked"] else []
    from src.web.app_team_tools import _roster
    rows = _roster(root, service, owner, row["channel"])
    agents = {str(item.get("handle")) for item in rows if item.get("type") == "agent"}
    picked, _notes = app_seats.pick(root, row["channel"], row["role"], rows, initiator=initiator, exclude=exclude)
    return [handle for handle in picked if handle in agents]


def _next_try(root: str, service, owner: Principal, row: Dict[str, Any]) -> float:
    """同角色里最早可能恢复的席位什么时候能再用。"""
    from src.agents.harness_quotas import estimate_resume_at
    handles = [row["staff"]]
    if row["role"]:
        from src.web.app_team_tools import _roster
        try:
            cards = app_seats._cards(root)
            for item in _roster(root, service, owner, row["channel"]):
                card = cards.get(f"agent:{item.get('id')}") or {}
                if item.get("type") == "agent" and card.get("role") == row["role"]:
                    handles.append(str(item.get("handle")))
        except (Missing, Refused, Damaged, OSError, ValueError):
            pass
    engines = {seat["engine"] for seat in app_seats.describe_seats(root, handles).values() if seat["engine"]}
    times = [estimate_resume_at(root, engine) for engine in engines]
    return min(times) if times else time.time() + _RETRY_SECONDS


def _dispatch(root: str, service, actor: Principal, row: Dict[str, Any], handle: str,
              message: Dict[str, Any], bindings: Dict[str, Any]) -> bool:
    """让 handle 接这件事。它之前也接过这条消息、同样因为额度停下：同一条记录开新一轮。"""
    from src.scheduling.staff_runner import get_staff_service
    from src.workflow.staff.service import channel_mention_task_id
    task_id = channel_mention_task_id(row["channel"], row["message"], handle)
    try:
        existing = TaskLedger(root).load(task_id)
        if existing is not None:
            source = existing.collaboration["dispatch"]["channel"] if quota_of(existing) is not None else None
            if source is None or any(source.get(key) != value for key, value in bindings.items()):
                return False
            get_staff_service(root).resume_after_quota(task_id)
            app_channel_agents.track_project(root, task_id, service, actor)
            return True
        app_channel_agents._start(root, service, actor, row["channel"], message, row["thread"], handle,
                                  bindings=bindings)
        return True
    except (ValueError, Refused, Missing, Damaged, OSError) as error:
        log.info("额度用完后 %s 没能接手：%s", handle, error)
        return False


def _say(root: str, row: Dict[str, Any], handle: str, text: str, key: str) -> None:
    app_channel_agents.say(root, row["channel"], handle, row["thread"], text, f"{row['task']}:quota:{key}")


def _attempt(root: str, row: Dict[str, Any], *, first: bool, now: Optional[float] = None) -> None:
    from src.workflow.members.team_context import read_context
    from src.workflow.staff.channel_context import context_actor

    store = _store(root)
    task = TaskLedger(root).load(row["task"])
    service = app_channels.channels(root)
    owner = Principal(OWNER, views.owner_id(root), root)
    staff_name = _name(root, row["staff"])
    done = handled_key(row["task"], (task.collaboration or {}).get("round") if task is not None else 0)
    if task is None:
        store.remove(row["task"], handled=done)
        _say(root, row, row["staff"], f"{staff_name} 的额度用完了，原来那条消息找不到了，这件事停下了。", "gone")
        return
    dispatch = task.collaboration["dispatch"]
    where = dispatch["channel"]
    bindings = {key: where[key] for key in ("specId", "deliveryId") if key in where}
    try:
        if (row["channel"], row["thread"], row["message"]) != (where["id"], where["thread"], where["message"]):
            raise Refused("挂起记录与原任务不匹配")
        actor = context_actor(root, task)
        if not service.can_call_agents(actor, row["channel"]):
            raise Refused("发起人已经不能在这个频道里叫智能体办事")
        message = service.anchored_message(actor, row["channel"], row["message"], thread=row["thread"])
        read_context(root, actor, where, full_spec=False)
    except Damaged:
        raise
    except (Missing, Refused, ValueError):
        store.remove(row["task"], handled=done)
        _say(root, row, row["staff"], "暂时无法按原授权和绑定版本接手，请核对来源与当前规格后重新派发。", "stale")
        return
    from src.workflow.board.store import Board
    pinned = where.get("continuationOf") or Board(root).pending_additions(task.id)
    initiator = (dispatch.get("initiator") or {}).get("id")
    for handle in _candidates(root, service, owner, row, initiator, exclude=(row["staff"],) if first else ()):
        # A different seat would receive only the anchor message and lose the
        # authorized batch and its exact project/work binding.
        if pinned and handle != row["staff"]:
            continue
        if not _dispatch(root, service, actor, row, handle, message, bindings):
            continue
        store.remove(row["task"], handled=done)
        if handle == row["staff"]:
            _say(root, row, handle, f"额度恢复了，{staff_name} 接着做。", f"resumed:{int(time.time())}")
        else:
            _say(root, row, row["staff"], f"{staff_name} 的额度用完了，{_name(root, handle)} 接手接着做。",
                 f"handover:{handle}")
        return
    who = f"「{_title(row['role'])}」角色" if row["role"] else staff_name
    now = time.time() if now is None else now
    if not first and now >= row["deadline"]:
        store.remove(row["task"], handled=done)
        _say(root, row, row["staff"], f"等了 24 小时，{who}还是没有能用的额度，这件事停下了；"
             "做到一半的改动保留着，额度恢复后再叫它接着做。", "expired")
        return
    resume = min(max(_next_try(root, service, owner, row), now + 60.0), row["deadline"])
    if first:
        store.add({**row, "resume_at": resume})
        _say(root, row, row["staff"], f"{staff_name} 的额度用完了，{who}眼下没有别的可用席位，"
             f"在等额度，预计 {_in(resume - now)}接着做。", "waiting")
    else:
        store.postpone(row["task"], resume)


def take_over(root: str, task: Any) -> bool:
    """频道里的事因为额度用完失败了：换席位或挂起。返回 True 表示由这里处理（不再发「没能完成」）。
    要在事件循环线程里调用（派活要把任务登记进执行池）。"""
    quota = quota_of(task)
    if quota is None:
        return False
    from src.web import app_discussions
    if app_discussions.owns(root, task.id):
        return False                            # 研讨里的一步：额度用完由研讨自己换人或停下
    store = _store(root)
    if store.known(task.id, handled_key(task.id, task.collaboration.get("round"))):
        return True
    dispatch = task.collaboration["dispatch"]
    where = dispatch["channel"]
    now = time.time()
    staff = str(dispatch["member"])
    row = {"task": task.id, "channel": str(where["id"]), "thread": str(where.get("thread") or ""),
           "message": str(where.get("message") or ""), "staff": staff, "role": _role_of(root, staff),
           "since": now, "resume_at": float(quota.get("resumeAt") or now + _RETRY_SECONDS),
           "deadline": now + WAIT_SECONDS}
    try:
        _attempt(root, row, first=True)
    except (Missing, Refused, Damaged, OSError, ValueError, LookupError):
        log.warning("额度用完后没能换席位或挂起", exc_info=True)
    return True


def wake(root: str, now: Optional[float] = None) -> None:
    """到点的挂起再挑一次席位。"""
    for row in _store(root).due(now):
        try:
            _attempt(root, row, first=False, now=now)
        except (Missing, Refused, Damaged, OSError, ValueError, LookupError):
            log.warning("等额度的事没能接着做", exc_info=True)
            _store(root).postpone(row["task"], time.time() + _RETRY_SECONDS)


def catch_up(root: str) -> None:
    """启动时补上：重启前额度用完、还没来得及换席位或挂起的频道任务。"""
    store = _store(root)
    for task in TaskLedger(root).list():
        if quota_of(task) is not None and not store.known(task.id, handled_key(task.id, task.collaboration.get("round"))):
            take_over(root, task)


async def run_loop(root: str, stop: asyncio.Event) -> None:
    """常驻：启动补一次，之后到点叫醒挂起的事（最多 5 分钟看一次）。"""
    try:
        catch_up(root)
    except Exception:  # noqa: BLE001 —— 补不上不挡服务
        log.warning("启动时补换席位失败", exc_info=True)
    while not stop.is_set():
        try:
            wake(root)
            upcoming = _store(root).next_at()
        except Exception:  # noqa: BLE001
            log.warning("等额度巡检失败", exc_info=True)
            upcoming = None
        delay = _MAX_SLEEP if upcoming is None else min(_MAX_SLEEP, max(1.0, upcoming - time.time()))
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass
