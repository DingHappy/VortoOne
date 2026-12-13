"""话题里的交付卡（ADR-038 第 3 步第三部分）：记卡、看卡、所有者推送并开 PR。

开发 agent 的回答发进话题时，带上这一轮交付的卡（分支、提交、改动文件、框架跑的测试结果）。
测试结果只取框架跑的，不取 agent 自己说的。推送只有所有者能点，推之前核对分支还停在测过的提交上。
"""
from __future__ import annotations

import logging
import re
import subprocess
from typing import Any, Dict, Optional, Tuple

from src.agents.principal import Principal
from src.web import app_views as views
from src.workflow.members.registry import Refused

log = logging.getLogger(__name__)


def _store(root: str):
    from src.workflow.members.delivery_cards import DeliveryCards
    from src.workflow.members.registry import MemberRegistry
    return DeliveryCards(MemberRegistry(root).directory)


def card_for(root: str, task: Any) -> Optional[Dict[str, Any]]:
    """频道里的一件事做完了、交回了分支：记一张交付卡（同一件事同一轮只记一次）。不是这种事返回 None。"""
    collaboration = getattr(task, "collaboration", None) or {}
    dispatch = collaboration.get("dispatch") or {}
    where = dispatch.get("channel") or {}
    delivery = collaboration.get("delivery") or {}
    if task.status != "done" or not where.get("id") or not delivery.get("branch") or delivery.get("error"):
        return None
    staff = str(dispatch.get("member") or "")
    project = _project_of(root, staff)
    if not project:
        return None
    return _store(root).record(task=task.id, round_number=int(collaboration.get("round") or 1),
                               channel=str(where["id"]), thread=str(where.get("thread") or ""), staff=staff,
                               agent=views.member_agent_id(root, staff), project=project, delivery=delivery)


def attach(root: str, card_id: str, message_id: str) -> None:
    _store(root).attach(card_id, message_id)


def _project_of(root: str, staff: str) -> str:
    from src.workflow.staff.registry import StaffRegistry
    registry = StaffRegistry(root)
    member = next((row for row in registry.members() if row.get("id") == staff), None)
    if member is None:
        return ""
    role = next((row for row in registry.roles() if row.get("id") == member.get("role")), None) or {}
    return str((role.get("project_binding") or {}).get("name") or role.get("project") or "")


def require_unmanaged_branch(root: str, branch: str) -> None:
    """A project-level action must never skip a channel review or publish a superseded revision."""
    from src.workflow.staff.codex_channel_sessions import has_channel_session

    match = re.fullmatch(r"vorto/team-(task-channel-[0-9a-f]{32})-r[0-9]+", branch.strip())
    if match and has_channel_session(root, match[1]):
        raise ValueError("该分支由频道任务管理。请回到原话题验收最新版本，再从交付卡推送。")


def _review(root: str, card: Dict[str, Any]) -> tuple[Optional[Dict[str, Any]], bool]:
    from src.web.app_channel_tasks import delivery_work
    from src.workflow.staff.codex_channel_sessions import has_channel_session

    if not has_channel_session(root, card["task"]):
        return None, False
    work = delivery_work(root, card["id"])
    return work, not (work and work["current"] and work["accepted"])


def codex_session(root: str, service, actor: Principal, channel_id: str, card_id: str) -> Dict[str, Any]:
    """Local owner only. Return the execution receipt and exact delivered patch, never the transcript."""
    from src.agents.harness_review import codex_delivery_parent
    from src.agents.team_delivery import branch_diff
    from src.workflow.members.registry import Missing, Refused
    from src.workflow.staff.codex_channel_sessions import session_for_task
    from src.workflow.staff.projects import target

    if not actor.is_owner:
        raise Refused("只有本机所有者可以查看 Codex 执行详情")
    service.card(actor, channel_id)
    card = _store(root).get(card_id)
    if card["channel"] != channel_id or not card["message"]:
        raise Missing("没有这张交付卡")
    receipt = session_for_task(root, card["task"])
    if not receipt or any(receipt.get(key) != card[field] for key, field in (
        ("taskId", "task"), ("agent", "staff"), ("channelId", "channel"),
        ("thread", "thread"), ("project", "project"), ("round", "round"), ("head", "head"),
    )):
        raise Missing("这次交付没有可查看的本机 Codex 会话")
    head = card["head"]
    if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", head):
        raise ValueError("交付提交无效")
    repo = str(target(card["project"])["repo_root"])
    try:
        base = codex_delivery_parent(repo, head)
        if not base:
            raise ValueError("交付基线无法确认")
        patch = branch_diff(repo, head, limit=None)
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as error:
        raise ValueError("无法核对本次交付的代码，请检查项目与提交记录") from error
    limit = 60000
    return {"threadId": receipt["threadId"], "model": receipt.get("model") or "",
            "reasoningEffort": receipt.get("reasoningEffort") or "", "head": head, "base": base,
            "verified": card["verified"], "verifyCommand": card["verify_cmd"], "verifyOutput": card["verify_output"],
            "files": card["files"], "patch": patch[:limit], "truncated": len(patch) > limit}


def _open_card(root: str, service, actor: Principal, channel_id: str, card_id: str) -> Dict[str, Any]:
    from src.workflow.members.registry import Missing
    card = _store(root).get(card_id)
    service.card(actor, channel_id)                         # 看得到这个频道
    if card["channel"] != channel_id or card["message"] is None:
        raise Missing("没有这张交付卡")
    return card


def plan(root: str, service, actor: Principal, channel_id: str, card_id: str) -> Dict[str, Any]:
    """推送前核对去向：这张卡的分支推到哪、开 PR 还是本地合入，带推送时要回传的指纹。

    所有者，或持有「批准」的成员（ADR-039 决定 6）。成员只能批准推送并开 PR：仓库没有远端时要在所有者的电脑上
    本地合入、改的是所有者正在用的分支，仍归所有者。"""
    from src.agents.harness_review import delivery_plan
    from src.web import app_members
    from src.workflow.members.registry import Refused
    from src.workflow.staff.projects import target

    if not app_members.may_approve(root, actor):
        raise Refused("只有所有者和有批准权限的人能推送交付分支")
    card = _open_card(root, service, actor, channel_id, card_id)
    result = delivery_plan(str(target(card["project"])["repo_root"]), card["branch"])
    if result["mode"] == "local_merge" and actor.is_member:
        raise LocalMergeOwnerOnly()
    return result


class LocalMergeOwnerOnly(Refused):
    """仓库没有远端，交付要在所有者的电脑上本地合入：成员批准不了（ADR-039 决定 6）。"""

    def __init__(self):
        super().__init__("这个仓库没有远端，要在所有者的电脑上本地合入，请所有者来做")


def view(root: str, service, actor: Principal, channel_id: str, card_id: str) -> Dict[str, Any]:
    from src.web import app_members
    card = _open_card(root, service, actor, channel_id, card_id)
    work, blocked = _review(root, card)
    return {**({"work": work} if work else {}), **({"awaitingReview": True} if blocked else {}),
            "id": card["id"], "state": card["state"], "project": card["project"], "branch": card["branch"],
            "head": card["head"], "continues": card["continues"], "files": card["files"],
            "verified": card["verified"], "verifyCommand": card["verify_cmd"], "verifyOutput": card["verify_output"],
            "preexistingFailures": card["preexisting"], "flakyTests": card["flaky"], "agentId": card["agent"],
            "threadId": card["thread"], "createdAt": card["created"], "publishedBy": card["published_by"],
            "publishedAt": card["published_at"], "mode": card["mode"], "base": card["base"],
            "prUrl": card["pr_url"], "compareUrl": card["compare_url"],
            # 所有者，或持有「批准」的成员（ADR-039 决定 6）；成员只能推送并开 PR，本地合入要所有者，推送前由 plan 核对
            "canPublish": app_members.may_approve(root, actor) and card["state"] == "open" and not blocked}


def publish(root: str, service, actor: Principal, channel_id: str,
            card_id: str, *, confirmation: Optional[str] = None) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]], list]:
    """推送并开 PR（没有远端的仓库在本地合入，且不合进默认分支，同双 harness 流程）。

    谁批准和谁执行分开（ADR-039 决定 6）：所有者或持有「批准」的成员点头；推送总是由所有者的电脑用它自己的 Git
    凭据执行。成员批准时必须带 plan 给的指纹（把去向钉成「推送并开 PR」），本地合入只有所有者能做。"""
    from src.agents.harness_review import deliver_branch
    from src.gateway.audit import append_audit
    from src.web import app_members
    from src.workflow.members.registry import Missing, Refused
    from src.workflow.staff.projects import target
    if not app_members.may_approve(root, actor):
        raise Refused("只有所有者和有批准权限的人能推送交付分支")
    if actor.is_member and confirmation is None:
        raise Refused("请先核对交付去向再推送")
    store = _store(root)
    card = store.get(card_id)
    if card["channel"] != channel_id or card["message"] is None:
        raise Missing("没有这张交付卡")
    if not service.card(actor, channel_id)["can"]["post"]:
        raise Refused("你在这个频道里不能发消息")
    if _review(root, card)[1]:
        raise Refused("请先在对应任务中验收当前交付版本，再决定是否推送")
    card = store.claim(card_id)
    try:
        repo_root = str(target(card["project"])["repo_root"])
        if actor.is_member:
            from src.agents.harness_review import delivery_plan
            # 指纹里含去向，这里再按当下的去向拒掉本地合入，免得成员碰所有者正在用的分支
            if delivery_plan(repo_root, card["branch"])["mode"] == "local_merge":
                raise LocalMergeOwnerOnly()
        outcome = deliver_branch(repo_root, card["branch"], confirmation=confirmation, expected_head=card["head"] or "")
    except Exception:
        store.release(card_id)
        raise
    card = store.published(card_id, person=actor.id, outcome=outcome)
    append_audit(root, {"category": "decision", "decision": "allowed", "decision_source": "user",
                        "operation": "本地合入交付分支" if card["mode"] == "local_merge" else "推送交付分支",
                        "operation_kind": "deliver", "channel": channel_id,
                        "card": card_id, "branch": card["branch"], "head": card["head"], "mode": card["mode"],
                        "pr": card["pr_url"], "initiator": actor.id,
                        # 谁批准的、在哪执行的分开记：推送总在所有者的电脑上、用它的 Git 凭据
                        "approved_by": actor.id, "executed_on": "owner_computer"}, durable=True)
    by = f"{app_members.approver_label(root, actor)}批准推送，由所有者的电脑执行。" if actor.is_member else ""
    if outcome.get("mode") == "local_merge":
        text = f"已把交付分支 {card['branch']} 在本地合入 {card['base']}（仓库没有远端）。"
    elif card["pr_url"]:
        text = f"已推送 {card['branch']} 并开 PR：{card['pr_url']}"
    else:
        text = f"已推送 {card['branch']}；PR 没能自动开：{outcome.get('message') or ''}".strip()
        if card["compare_url"]:
            text += f"\n手动开 PR：{card['compare_url']}"
    text = by + text
    message = None
    try:
        message = service.post(actor, channel_id, text, client_id=f"delivery-published:{card_id}",
                               thread=card["thread"])
    except (Missing, Refused, OSError, ValueError):
        log.warning("推送后在话题里报告失败", exc_info=True)
    return view(root, service, actor, channel_id, card_id), message, []
