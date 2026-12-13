"""分工表接到 Desktop 与频道回合（ADR-038 第 1 步）。存储与校验在 ``workflow/members/team_cards.py``。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from src.web import app_views as views
from src.workflow.members.team_cards import BUILTIN_ROLES, TeamCards, agent_card, default_card, team_block


def _agents(root: str) -> List[Dict[str, Any]]:
    return views.agents(root)


def effective_cards(root: str) -> Dict[str, Any]:
    """全家看到的分工表：写过的卡，加上没写过的 agent 按新建时选的角色给出的默认卡、所有者的默认卡。"""
    stored = TeamCards(root).all()
    cards: Dict[str, Dict[str, Any]] = {}
    for key, card in stored.items():
        if key.startswith(("person:", "channel:")):
            cards[key] = {**card, "defaulted": False}
    for row in _agents(root):
        key = f"agent:{row['id']}"
        cards[key] = agent_card(stored.get(key), setup_role=(row.get("setup") or {}).get("role"),
                                instructions=str(row.get("instructions") or ""))
    owner = views.owner_id(root)
    if owner and f"person:{owner}" not in cards:
        cards[f"person:{owner}"] = {**default_card("owner"), "defaulted": True}
    roles = [{"id": key, **{name: value for name, value in item.items()}} for key, item in BUILTIN_ROLES.items()]
    return {"roles": roles, "cards": cards}


def subject_known(root: str, subject: str, *, people: Optional[set] = None) -> bool:
    """只给现在家里有的人、agent、频道写卡。"""
    kind, _, ident = subject.partition(":")
    if kind == "agent":
        return any(row["id"] == ident for row in _agents(root))
    if kind == "person":
        return ident == views.owner_id(root) or ident in (people if people is not None else _member_ids(root))
    if kind == "channel":
        from src.workflow.members.registry import MemberRegistry
        return ident in (MemberRegistry(root).snapshot().get("channels") or {})
    return False


def _member_ids(root: str) -> set:
    from src.workflow.members.registry import MemberRegistry
    return {str(key) for key in (MemberRegistry(root).snapshot().get("members") or {})}


def channel_block(root: str, service, actor, channel_id: str, agent_id: str) -> str:
    """频道里叫 agent 办事时交给它的分工说明：频道卡与牵头人、它自己的卡和汇报线、频道里其他成员的卡。"""
    from src.web import app_channels, app_members
    view = effective_cards(root)["cards"]
    agents = app_channels.channel_agents(root, include_main=True)
    roster = service.roster(actor, channel_id, agents=agents)
    name = service.card(actor, channel_id)["name"]
    channel_card = view.get(f"channel:{channel_id}") or {}
    lead_subject = str(channel_card.get("lead") or "")
    me: Dict[str, Any] = {"name": "", "kind": "agent", "handle": "", "card": view.get(f"agent:{agent_id}")}
    others: List[Dict[str, Any]] = []
    lead: Optional[Dict[str, Any]] = None
    for row in roster:
        kind = "agent" if row.get("type") == "agent" else "person"
        subject = f"{kind}:{row.get('id')}"
        entry = {"name": row.get("name"), "kind": kind, "handle": row.get("handle") or "",
                 "card": view.get(subject), "lead": subject == lead_subject}
        if kind == "agent" and row.get("id") == agent_id:
            me = {**entry, "lead": False}
        else:
            others.append(entry)
            if entry["lead"]:
                lead = {"name": entry["name"], "handle": entry["handle"]}
    every_agent = {row["id"]: row for row in _agents(root)}
    people = {row["userId"]: row.get("name") or "" for row in app_members.members(root)}
    if lead_subject == f"agent:{agent_id}":
        lead = {"me": True}
    elif lead_subject and lead is None:
        kind, _, ident = lead_subject.partition(":")
        known = (every_agent.get(ident) or {}).get("name") if kind == "agent" else people.get(ident)
        if known:
            lead = {"name": known, "absent": True}
    lines = app_members.reporting_lines(root)
    supervisor = lines.get(agent_id)
    if supervisor and supervisor in every_agent:
        reports_to = f"{every_agent[supervisor].get('name') or ''}（agent）"
    else:
        responsible = str((every_agent.get(agent_id) or {}).get("ownerUserId") or "")
        reports_to = f"{people[responsible]}（负责你的人）" if people.get(responsible) else ""
    reports = [str(every_agent[other].get("name") or "") for other, boss in lines.items()
               if boss == agent_id and other in every_agent]
    agent = every_agent.get(agent_id) or {}
    return team_block(channel_name=str(name), channel_card=channel_card or None, me=me, others=others,
                      lead=lead, reports_to=reports_to, reports=reports,
                      compact=bool(agent.get("localSubscription") and agent.get("writesCode")))
