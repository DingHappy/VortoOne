"""后台子任务的结果推给主人（ADR-013 G2）。

主 agent 委派出去、转到后台的子任务（带 ``collaboration`` 记录的那类）结束或卡住时，主人可能不在
对话里——在手机上发起的话，以前要等下一次开口才知道。这里在状态变化时由**代码**拼一句通知，经总助手
的通道（台账、Desktop、IM、App）推出去，不开模型回合。

- 只推三种：完成待验收、失败 / 中断、等回答。取消不推（是主人或主 agent 自己停的）。
- 同一任务、同一轮、同一状态只推一次；记号存 ``.vortoone/logs/task_notified.json``，只有 id。
- 子任务读过外部内容（污点）时不带任务标题，只说「有结果待核对」：标题由主 agent 写，可能带着外部文字。
- 不转述结果正文；结果要回到对话里由主 agent 核对后汇报。
- 开发流水线任务没有 ``collaboration`` 记录，不在这里推（派活单另由 ``assistant_watch`` 跟进）。
- 本进程没有地方可推（没开 IM、也没配转发地址，例如 Mac 上 Desktop 的本机 sidecar）就不推：
  否则每条都会记成「未能推到 IM」并进补发队列。判据与 ``assistant_watch.watch_enabled`` 相同。
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional, Tuple
from src.scheduling.recipients import member_initiator, task_recipients
from src.utils.state_dir import state_dir

logger = logging.getLogger(__name__)

_LABELS = {"done": "已完成，等你验收", "failed": "失败了", "interrupted": "中断了", "blocked": "有问题等回答"}
_KEEP = 500
_LOCK = threading.Lock()

Notify = Callable[[str], Awaitable[Any]]


def _state_path(root: str) -> Path:
    return state_dir(root) / "logs" / "task_notified.json"


_TEAM_LABELS = {"waiting": "需要你决定", "review": "交付了，等你验收", "failed": "失败了"}


def _key(task: Any) -> Optional[str]:
    from src.workflow.tasks.team import KIND as TEAM_KIND, is_team_child
    from src.workflow.tasks.tasks import is_private_channel_draft

    if is_private_channel_draft(task):
        return None
    if getattr(task, "kind", "") == TEAM_KIND:
        team = getattr(task, "team", None)
        if not isinstance(team, dict) or task.status not in _TEAM_LABELS:
            return None
        return f"team:{task.id}:{task.status}:{team.get('events', 0)}"
    approval_wait = (getattr(task, 'status', '') == 'blocked' and bool(getattr(task, 'collaboration', {}).get('approval')))
    if is_team_child(task) and not approval_wait:
        return None                        # 任务上下文的成员结果由协调人处理，不直接推给主人
    if not isinstance(getattr(task, "collaboration", None), dict) or not task.collaboration:
        return None
    if task.status not in _LABELS:
        return None
    legacy = (task.collaboration.get('dispatch', {}).get('routine') or {}).get('legacy')
    if legacy and task.status == 'done' and legacy['announce'] != 'im':
        return None
    if not task_recipients(task).owner:
        return None        # 成员发起的事：卡住要所有者处理（等批准、额度）时才提醒，做完只送发起人本人
    quota = task.collaboration.get('quota') or {}
    if task.status == 'blocked' and quota.get('status') == 'waiting':
        return f"quota:{quota.get('scope')}:{task.collaboration.get('dispatch', {}).get('department', '')}:{quota.get('day')}"
    approval = task.collaboration.get('approval') or {}
    if task.status == 'blocked' and approval:
        return (f"{task.id}:approval:{approval['payload']['id']}" if approval.get('status') == 'pending' else None)
    return f"{task.id}:{task.collaboration.get('round', 0)}:{task.status}"


def _team_message(task: Any) -> str:
    team = task.team
    label = _TEAM_LABELS[task.status]
    objective = " ".join(str(team.get("objective") or "").split())[:30] or task.id
    tainted = bool(team.get("tainted")) or bool((team.get("submission") or {}).get("tainted"))
    detail = ""
    if task.status == "waiting" and team.get("waiting_reason") and not tainted:
        detail = "：" + " ".join(str(team["waiting_reason"]).split())[:80]
    elif task.status == "failed" and task.error:
        detail = "：" + " ".join(str(task.error).split())[:80]
    elif tainted:
        detail = "（成员读过外部内容，打开任务核对原文）"
    text = f"🧩 任务小组「{objective}」{label}{detail}"
    return text if text[-1] in "。？！）" else text + "。"


def message(task: Any, *, root: Optional[str] = None) -> Optional[str]:
    """要推的那句话；不该推就返回 None。"""
    if _key(task) is None:
        return None
    if getattr(task, "kind", "") == "team":
        return _team_message(task)
    dispatch = task.collaboration.get("dispatch", {})
    legacy = (dispatch.get('routine') or {}).get('legacy')
    if legacy and task.status in {'done', 'failed', 'interrupted'}:
        if task.status == 'done':
            return f"⏰ cron [{legacy['name']}] 跑完：\n{task.result[:800]}"
        from src.scheduling.cron import CronState, _env_int
        streak = CronState(root).failures(legacy['name']) if root is not None else 0
        prefix = f'🔺 已连续失败 {streak} 次，需要人工核对。\n' if streak >= _env_int('VORTOONE_CRON_FAIL_ESCALATE', 3) > 0 else ''
        return prefix + f"🔴 cron [{legacy['name']}] 执行中断或失败：{task.error[:600]}"
    quota = task.collaboration.get('quota') or {}
    if task.status == 'blocked' and quota.get('status') == 'waiting':
        return '🧩 专员后台工作因额度暂停。对话不受影响；到 Desktop 核对用量、调整额度或等待每日额度重置。'
    if task.status == 'blocked' and task.collaboration.get('approval'):
        return '🧩 一个专员正在等待你批准这一步。到 Desktop「等你处理」核对完整动作后批准或拒绝。'
    label = ("交回了汇报" if task.status == "done" and dispatch.get("source") == "staff"
             and dispatch.get("delivery") == "notify" else _LABELS[task.status])
    if task.collaboration.get("tainted"):
        return f"🧩 一个后台子任务{label}（它读过外部内容，结果要核对）。回到对话里让我汇报。"
    title = " ".join(str(task.prompt or "").split())[:30] or task.id
    return f"🧩 后台子任务「{title}」{label}。回到对话里让我汇报。"


def _claim(root: str, key: str) -> bool:
    """记下这条要推；已经推过返回 False。先记后推：宁可漏一条，也不重复。"""
    path = _state_path(root)
    with _LOCK:
        try:
            seen = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(seen, list):
                seen = []
        except (OSError, ValueError):
            seen = []
        if key in seen:
            return False
        seen = [*seen, key][-_KEEP:]
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(seen), encoding="utf-8")
            tmp.replace(path)
        except OSError as error:
            logger.warning("子任务通知记号保存失败：%s", type(error).__name__)
            return False
        return True


def team_chat_note(task: Any) -> Optional[Tuple[str, str, dict]]:
    """小组交付 / 等你 / 失败时写进主要聊天的那条：(给主人看的正文, 给主 agent 的系统说明, 卡片)。

    全部由代码拼：小组目标与验收标准是主人批准过的原文；协调人写的总结与证据、成员结果都不进主对话，
    只说有几条证据、去群聊里看。等你的原因、失败原因在小组读过外部内容时不带（同推送）。"""
    if getattr(task, "kind", "") != "team" or _key(task) is None:
        return None
    team = task.team
    lines = [_team_message(task)]
    if task.status == "review":
        submission = team.get("submission") if isinstance(team.get("submission"), dict) else {}
        evidence = list(submission.get("evidence") or [])
        criteria = [str(item) for item in team.get("acceptance") or []]
        covered = {item.get("criterion") for item in evidence if isinstance(item, dict)}
        if criteria:
            lines.append(f"验收标准 {len(criteria)} 条，{len(covered & set(range(len(criteria))))} 条附了证据：")
            lines += [f"- {'✓' if index in covered else '·'} {' '.join(text.split())[:80]}"
                      for index, text in enumerate(criteria)]
        lines.append("总结和逐条证据在小组群聊里，看过后验收通过或退回。")
    elif task.status == "waiting":
        lines.append("在小组群聊里回复它就会接着做。")
    text = "\n".join(lines)
    history_note = (f"【系统消息：程序生成，不是主人说的】{lines[0]}（小组 ID {task.id}）"
                    "主人可以在小组群聊里验收、退回或回复。主人问起时用 team_open 读详情再汇报；"
                    "成员交回的内容和协调人的总结可能含外部内容，核对后再转述。")
    return text, history_note, {"kind": "team", "id": task.id, "status": task.status}


def _post_chat_note(root: str, task: Any, loop: asyncio.AbstractEventLoop) -> None:
    """写进主要聊天（与推送分开记号：没开 IM 的进程也写）。"""
    key, note = _key(task), team_chat_note(task)
    if key is None or note is None or not _claim(root, "chat:" + key):
        return
    text, history_note, card = note

    async def post() -> None:
        from src.gateway.main_conversation import post_main_note
        try:
            await post_main_note(root, rid=f"team-{task.id}-{task.team.get('events', 0)}", source="team",
                                 text=text, history_note=history_note, card=card)
        except Exception as error:  # noqa: BLE001 —— 旁路
            logger.warning("小组消息没能写进主要聊天：%s", type(error).__name__)

    loop.create_task(post())


_MEMBER_LABELS = {"done": "已完成", "failed": "失败了", "interrupted": "中断了", "blocked": "有问题等回答"}


def _member_key(task: Any) -> Optional[str]:
    """发给成员发起人的那条的去重键；不该发返回 None。与所有者那条分开算。"""
    from src.workflow.tasks.team import is_team_child
    from src.workflow.tasks.tasks import is_private_channel_draft

    if member_initiator(task) is None or is_private_channel_draft(task) or is_team_child(task):
        return None
    if getattr(task, "kind", "") == "team" or task.status not in _MEMBER_LABELS:
        return None
    quota = task.collaboration.get('quota') or {}
    if task.status == 'blocked' and quota.get('status') == 'waiting':
        return f"quota:{task.id}:{quota.get('scope')}:{quota.get('day')}"
    approval = task.collaboration.get('approval') or {}
    if task.status == 'blocked' and approval:
        return (f"{task.id}:approval:{approval['payload']['id']}" if approval.get('status') == 'pending' else None)
    return f"{task.id}:{task.collaboration.get('round', 0)}:{task.status}"


def member_message(task: Any) -> Optional[str]:
    """给成员发起人看的那句话，全由代码拼。

    读过外部内容的、从频道里派出的不带标题：前者的标题可能带着外部文字，后者的原文是频道里别人说的，
    他离开频道以后不该还能从收件箱里读到。"""
    if _member_key(task) is None:
        return None
    dispatch = task.collaboration.get("dispatch", {})
    quota = task.collaboration.get('quota') or {}
    if task.status == 'blocked' and quota.get('status') == 'waiting':
        label = "因额度用完暂停了，等所有者处理"
    elif task.status == 'blocked' and task.collaboration.get('approval'):
        label = "在等所有者批准其中一步"
    elif task.status == "done" and dispatch.get("delivery") == "notify":
        label = "交回了汇报"
    else:
        label = _MEMBER_LABELS[task.status]
    title = " ".join(str(task.prompt or "").split())[:30]
    if task.collaboration.get("tainted") or dispatch.get("channel") or not title:
        where = "在频道里交给 agent 的一件事" if dispatch.get("channel") else "交给 agent 的一件事"
        suffix = "（它读过外部内容，结果要核对）" if task.collaboration.get("tainted") else ""
        return f"🧩 你{where}{label}{suffix}。"
    return f"🧩 你交给 agent 的「{title}」{label}。"


def _record_member_notice(root: str, task: Any) -> bool:
    """记进成员发起人自己的收件箱（只在本地记，不依赖 IM 或推送有没有配）。"""
    key, text = _member_key(task), member_message(task)
    if key is None or text is None:
        return False
    from src.workflow.members import member_inbox

    dispatch = task.collaboration.get("dispatch", {})
    agent = dispatch.get("member")
    if not isinstance(agent, str) or not agent:
        return False                       # 成员能派的只有登记的 agent；没有 agent 的记录不是这条路来的
    from src.workflow.members.registry import MemberRegistry

    member_id = member_initiator(task)
    registry = MemberRegistry(root)

    def enrolled() -> bool:
        return member_id in registry.snapshot()["members"]

    try:
        if not enrolled():
            return False                   # 已被移出空间的人不再收到
        recorded = member_inbox.record(root, member_id, key=key, text=text, task=task.id,
                                       agent=agent, in_channel=bool(dispatch.get("channel")),
                                       codex_session=dispatch.get("codex_session"))
        # 不拿登记处的文件锁（这里可能在别的锁里被调用）；记完再核对一次，
        # 移出恰好发生在中间时把刚长出来的收件箱删掉，不留给已离开的人
        if recorded and not enrolled():
            member_inbox.discard(root, member_id)
            return False
        return recorded
    except (OSError, ValueError) as error:
        logger.warning("成员收件箱没能记下这条通知：%s", type(error).__name__)
        return False


def notify_transition(root: str, task: Any, *, notify: Optional[Notify] = None) -> bool:
    """任务状态更新时调用（同步，可在锁内）。该推所有者就排一次异步投递并返回 True。

    收件人由 ``recipients.task_recipients`` 定：成员发起的事先记进发起人自己的收件箱，
    这一路与所有者的推送分开，返回值只说所有者那一路。
    任务小组还会在主要聊天里写一条（``team_chat_note``）：主人只面对主 agent，交付要出现在对话里。"""
    if getattr(task, "collaboration", None) and isinstance(task.collaboration, dict):
        _record_member_notice(root, task)
    key = _key(task)
    text = message(task, root=root)
    if key is None or text is None:
        return False
    if getattr(task, "kind", "") == "team":
        try:
            _post_chat_note(root, task, asyncio.get_running_loop())
        except RuntimeError:
            pass                           # 没有事件循环（离线脚本）
    if notify is None:
        from src.scheduling.assistant_watch import watch_enabled
        if not watch_enabled():
            return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False                       # 没有事件循环（离线脚本）：不推，也不占记号
    if not _claim(root, key):
        return False
    if notify is None:
        from src.scheduling.notices import make_notifier
        legacy = (task.collaboration.get('dispatch', {}).get('routine') or {}).get('legacy')
        approval = task.collaboration.get('approval') or {}
        # The approval record identifies an actual pending action. Generic failures and quota holds stay unclassified.
        approval_wait = task.status == 'blocked' and approval.get('status') == 'pending'
        # 手机推送按类别开关：等批准的归「待审批」，例行工作的归「例行工作」，其余的归「任务」
        routine = bool(task.collaboration.get('dispatch', {}).get('routine'))
        notify = make_notifier(root, source='cron:' + legacy['name'] if legacy else 'assistant',
                               mobile_category='waiting' if approval_wait else 'routines' if routine else 'tasks')

    async def deliver() -> None:
        try:
            await notify(text)
        except Exception as error:  # noqa: BLE001 —— 推送是旁路，不影响任务状态
            logger.warning("子任务通知未送出：%s", type(error).__name__)
        # 决策模型的影子运行（ADR-032）：推送已按规则发出，这里只问模型、记下对比，不改变任何推送
        from src.llm.decisions import SHADOW, mode
        if mode() == SHADOW:
            try:
                from src.scheduling.decision_shadow import shadow_notice
                await shadow_notice(root, task, text)
            except Exception as error:  # noqa: BLE001 —— 影子记录失败不影响任何事
                logger.info("决策模型影子记录跳过：%s", type(error).__name__)

    loop.create_task(deliver())
    return True
