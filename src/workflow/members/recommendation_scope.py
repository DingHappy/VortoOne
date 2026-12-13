"""Keep copied agent suggestions tied to the visible handoff they followed."""
from __future__ import annotations

from contextlib import contextmanager

from src.workflow.members.channel_history import AGENT_AUTHOR, PERSONAL_PROXY_AUTHOR, _visible_sql
from src.workflow.members.registry import Missing

CHANGED = "原建议对应的范围已变化，请核对最新规格并重新生成接手建议"


class ScopeChanged(ValueError):
    pass


def _source(history, conn, channel, row):
    thread = row["thread"] or row["id"]
    facts = history.confirmed_facts(conn, channel, thread)
    source = {"message": row["id"], "thread": thread, "author": row["author"]}
    if spec := facts.get("approvedHandoff"):
        handoff = history.find(conn, channel, spec["source"]["messageId"])
        if row["sequence"] < handoff["sequence"]:
            raise ScopeChanged(CHANGED)
        source.update(specId=spec["id"], specVersion=spec["version"], handoff=handoff["id"])
    elif "mission_card" in row.keys() and conn.execute(
        "SELECT 1 FROM messages WHERE channel = ? AND (id = ? OR thread = ?) "
        "AND mission_card LIKE 'spec:handoff:%' LIMIT 1", (channel, thread, thread)
    ).fetchone():
        # An invisible or incompletely recorded handoff is not an unscoped draft.
        raise ScopeChanged(CHANGED)
    return source


def _matching_messages(history, channel, draft):
    # The (channel, author, client) index narrows this to agent rows before touching
    # bodies. Return only IDs. The earliest copy exposes a resend crossing a handoff.
    with history.database() as conn:
        if conn is None:
            return []
        return conn.execute(
            "SELECT id FROM messages WHERE sequence IN ("
            "SELECT MIN(m.sequence) FROM messages m WHERE m.channel = ? AND m.author GLOB ? "
            "AND m.author NOT GLOB ? AND m.body = ?" + _visible_sql(conn) +
            " GROUP BY COALESCE(m.thread, m.id) LIMIT 2)",
            (channel, AGENT_AUTHOR + "*", PERSONAL_PROXY_AUTHOR + "*", draft)
        ).fetchall()


def suggestion_source(service, actor, channel, draft):
    """Only exact visible agent text can bind a free-form draft. Never forward history to inference."""
    with service.registry.while_actor_current(actor) as state:
        service._find(state, actor, channel, archived=False, joined=True)
    # Never hold the workspace roster lock across a channel history search.
    matches = _matching_messages(service.history, channel, draft)
    with service.registry.while_actor_current(actor) as state, service.history.database() as conn:
        service._find(state, actor, channel, archived=False, joined=True)
        if not matches:
            return None
        if len(matches) > 1:
            raise ScopeChanged("多个话题有相同的智能体建议，请明确当前范围并更新草稿后再试")
        try:
            row = service.history.find(conn, channel, matches[0]["id"])
            if row["body"] != draft:
                raise ScopeChanged(CHANGED)
            return _source(service.history, conn, channel, row)
        except Missing:
            raise ScopeChanged(CHANGED) from None


@contextmanager
def current_suggestion(service, actor, plan):
    """Hold the channel lock through reservation or delivery for a bound suggestion."""
    # A pre-upgrade plan has no source field. Preserve ordinary private work, but never
    # assign an old suggestion to today's handoff when its original version is unknown.
    if "source" not in plan and suggestion_source(service, actor, plan["channel"], plan["draft"]):
        raise ScopeChanged(CHANGED)
    source = plan.get("source")
    if source is None:
        yield
        return
    channel = plan["channel"]
    with service.registry.while_actor_current(actor) as state, service.history.database() as conn:
        service._find(state, actor, channel, archived=False, joined=True)
        try:
            row = service.history.find(conn, channel, source["message"])
            if row["body"] != plan["draft"] or _source(service.history, conn, channel, row) != source:
                raise ScopeChanged(CHANGED)
        except Missing:
            raise ScopeChanged(CHANGED) from None
        yield
