"""Read-only notifications about work that still needs this person."""
from src.web import app_members, app_missions, app_views as views
from src.workflow.members.mission_runs import MissionCards
from src.workflow.members.registry import Missing, Refused

KINDS = frozenset({"mission_decision", "mission_delivery", "mission_blocked", "work_review"})


def _item(root, actor, kind, source, key, title, text, stamp, actions, agent):
    stamp = views._iso(stamp)
    return {"id": views._id("waiting-work", views.home_id(root), actor.id, kind, *key),
            "kind": kind, "waiting": True, "source": source, "allowedActions": actions,
            "actors": [{"type": "agent", "id": agent}], "count": 1,
            "latest": {"title": title, "text": text[:500]}, "createdAt": stamp, "updatedAt": stamp,
            "readAt": stamp, "doneAt": None, "snoozedUntil": None}


def items(root, actor):
    from src.web import app_channel_tasks

    cards = MissionCards(app_missions.runs(root))
    result = []
    for issue, task, source, actions in app_channel_tasks.waiting_reviews(root, actor):
        revision = task.collaboration["round"]
        source = {**source, "issueId": issue["id"], "issueNumber": issue["number"], "taskId": task.id,
                  "revision": revision}
        result.append(_item(root, actor, "work_review", source, (issue["id"], task.id, str(revision)), issue["title"],
                            "当前交付需要复核或验收", task.updated or task.created, actions,
                            views.member_agent_id(root, task.collaboration["dispatch"]["member"])))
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
