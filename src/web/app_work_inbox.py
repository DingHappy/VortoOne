"""Read-only notifications about work that still needs this person."""
from src.web import app_members, app_missions, app_views as views
from src.workflow.board.store import Board
from src.workflow.members.mission_runs import MissionCards
from src.workflow.members.registry import Missing, Refused

KINDS = frozenset({"mission_decision", "mission_delivery", "mission_blocked", "work_review", "work_blocked"})


def _item(root, actor, kind, source, key, title, text, stamp, actions, agent):
    stamp = views._iso(stamp)
    return {"id": views._id("waiting-work", views.home_id(root), actor.id, kind, *key),
            "kind": kind, "waiting": True, "source": source, "allowedActions": actions,
            "actors": [{"type": "agent", "id": agent}], "count": 1,
            "latest": {"title": title, "text": text[:500]}, "createdAt": stamp, "updatedAt": stamp,
            "readAt": stamp, "doneAt": None, "snoozedUntil": None}


# These reasons come from the typed execution state. Never copy a worker transcript or CLI error here.
_STOP = {
    "dependencies": "隔离检查无法加载依赖。请在项目环境里验证，或让智能体补充独立测试。",
    "verification": "本次交付检查未通过。请查看检查记录，在原话题说明需要修复的地方。",
    "not_run": "这项工作要求项目测试通过。请补充测试结果后再验收。",
    "no_changes": "本轮没有文件改动。请回原话题查看回复，@{handle} 补充要求。",
    "context": "工作依据已变化。请在原话题确认最新要求。",
    "login": "Codex 需要重新登录。登录后可在原话题继续。",
    "model": "当前模型不可用。请调整模型后再试。",
    "quota": "Codex 额度已用完。额度恢复后可在原话题继续。",
    "busy": "会话正在使用中。请等当前操作结束后再试。",
    "timeout": "本轮执行超时。请在原话题确认进展后再试。",
    "unavailable": "Codex 暂时不可用。请稍后在原话题重试。",
    "interrupted": "本轮执行中断。请在原话题确认进展后再试。",
}


def items(root, actor):
    from src.web import app_channel_tasks

    cards = MissionCards(app_missions.runs(root))
    result = []
    blocked = set()
    for issue, task, source, reason in app_channel_tasks.blocked_work(Board(root), actor):
        blocked.add(issue["id"])
        key = (issue["id"], task.id, str(task.collaboration["round"]))
        title = f'#{issue["number"]} {issue["title"]}'
        text = _STOP.get(reason, "本轮未完成。请查看原话题，确认下一步。")
        if task.collaboration["dispatch"]["channel"].get("continuationOf"):
            text = "补充要求尚未处理。请回原话题核对，或回复对应补充并撤回。"
        elif reason == "no_changes":
            if source.get("allowResume"):
                text = "本轮没有文件改动。打开原话题查看回复，补充要求并发送后继续这件工作。"
            else:
                text = text.format(handle=task.collaboration["dispatch"]["member"])
        if issue["status"] == "in_review":
            text = "续做未交付，上一版仍可查看。" + text
        result.append(_item(root, actor, "work_blocked", source, key, title, text,
                            task.updated or task.created, [], issue["assignee"]["id"]))
    for issue, task, source, actions in app_channel_tasks.waiting_reviews(root, actor):
        if issue["id"] in blocked:
            continue
        revision = task.collaboration["round"]
        source = {**source, "issueId": issue["id"], "issueNumber": issue["number"], "taskId": task.id,
                  "revision": revision}
        reason = source.pop("blocker", None)
        kind = "work_blocked" if reason else "work_review"
        title = f'#{issue["number"]} {issue["title"]}' if reason else issue["title"]
        result.append(_item(root, actor, kind, source, (issue["id"], task.id, str(revision)), title,
                            _STOP[reason] if reason else "当前交付需要复核或验收", task.updated or task.created,
                            actions, views.member_agent_id(root, task.collaboration["dispatch"]["member"])))
    with cards.channels.registry.while_actor_current(actor) as state:
        result.extend(_missions(root, actor, cards, state))
    return result


def _missions(root, actor, cards, state):
    can_write_wiki = "edit_wiki" in app_members.permission_keys(root, actor)
    result = []
    drive = {}
    for kind, mission, card, summary in cards.waiting(actor, state=state):
        source = {"channelId": mission["channel_id"], "threadId": mission["thread_id"],
                  "messageId": card["message_id"], "missionId": mission["id"]}
        actions = []
        if card.get("ci_run_id"):
            source["ciRunId"] = card["ci_run_id"]
        if kind != "mission_blocked":
            mission_id = mission["id"]
            if mission_id not in drive:
                try:
                    app_missions.require_drive(cards.drafts, actor, mission)
                except (Refused, Missing):
                    drive[mission_id] = False
                else:
                    drive[mission_id] = True
            if kind == "mission_decision":
                if not drive[mission_id]:
                    continue
                source["decisionId"] = card["id"]
                actions = ["choose"]
            else:
                source["deliveryId"] = card["id"]
                actions = ["check", "accept"]
                if drive[mission_id]:
                    actions.append("request_changes")
                if can_write_wiki:
                    actions.append("save_wiki")
        result.append(_item(root, actor, kind, source, (mission["id"], card["id"]), mission["title"], summary,
                            card["created"], actions, views.member_agent_id(root, mission["staff_id"])))
    return result
