"""此刻在等这个人决定的审批（ADR-032 第 2 步「今日要点」的「等你处理」）。

审批页（``GET …/approvals``）和收件箱的「等你处理」读同一份：所有者看全部待批；成员看他自己私人助理里
等他决定的，加上替所有者代批时能代批的那些。收件箱不另存一份待批清单，每次按当前状态现算，批完或过期就自然消失，不会漏也不会过时。

``live_approvals`` 读会话侧的内存记录，要在事件循环线程里调；``staff_proposal_approvals`` 读登记文件，
可以放进线程。从 ``routers/app_api.py`` 原样移过来，路由那边沿用原名字。
"""
from __future__ import annotations

from typing import Any, Dict, List

from src.web import app_covers
from src.web import app_views as views
from src.web.app_bridge import existing_bridge


def staff_actions(root: str) -> List[Any]:
    """agent 在后台等批准的那一步：（任务, 审批卡）。执行池没连上或台账读不出来时不列。
    只列这个进程里真的还有人在等的卡（重启前的卡显示为中断，批了也没人接着做）。"""
    from src.scheduling.staff_runner import get_staff_service
    from src.workflow.tasks.tasks import TaskLedger
    try:
        actions = get_staff_service(root).actions
        rows = []
        for task in TaskLedger(root).list(limit=500):
            card = (task.collaboration or {}).get("approval") or {}
            if task.status != "blocked" or card.get("status") != "pending":
                continue
            card = actions.view(task.id)
            if card["status"] == "pending":
                rows.append((task, card))
        return rows
    except (ValueError, OSError):
        return []


def needs_owner_file_proof(confirmation_id: str) -> bool:
    from src.web.routers import realtime
    return realtime.requires_owner_confirmation(confirmation_id)


def staff_proposal_approvals(root: str) -> List[Dict[str, Any]]:
    """待批的专员提议（助理提的、旧版 Desktop 里提的）。登记处读不出来时不列，审批页照常显示实时确认。"""
    try:
        return [views.staff_proposal_approval(root, item) for item in views.pending_staff_proposals(root)]
    except (ValueError, OSError):
        return []


def live_approvals(root: str, who) -> List[Dict[str, Any]]:
    """会话里等着的确认，加上 agent 后台等批准的那一步。专员提议另由 ``staff_proposal_approvals`` 给（只给所有者）。"""
    bridge = existing_bridge(root)
    if not who.is_owner:
        # 成员：他自己的私人助理在等他决定的（ADR-032），加上替所有者代批时能代批的那些
        from src.web import app_member_assistant
        from src.workflow.members.registry import is_member_id
        own = app_member_assistant.approvals(root, who.id) if who.is_member and is_member_id(who.id) else []
        value = app_covers.covering(root, who)
        if value is None or bridge is None:
            return own
        return own + [app_covers.mark(views.approval(root, item), root, who.id)
                      for item in app_covers.visible(root, bridge.pending_confirmations(), value,
                                                     needs_owner_file_proof)]
    live = [views.approval(root, item) for item in bridge.pending_confirmations()] if bridge else []
    return live + [views.staff_action_approval(root, task, card) for task, card in staff_actions(root)]
