"""Message-backed agreements. Suggestions are read-only and never enter agent context."""
from __future__ import annotations

import re

from src.workflow.members import channel_threads
from src.workflow.members.channel_history import AGENT_AUTHOR, _visible_sql
from src.workflow.members.registry import Missing, Refused

# A bounded local check when somebody opens the board. No inference or writes on chat traffic.
_DECIDED = re.compile(
    r"(?:^|[。！\n])\s*(?:(?:我们|团队|大家)?(?:已经|已|最终)?(?:定了|决定|确定了|确认了|说定了|就按|达成共识)"
    r"|(?:本期|这期|首版|第一阶段|一期|这个版本|本阶段)(?:先|仅|只|暂|不)|(?:结论|共识|决定|拍板)[：:]"
    r"|(?:we(?:'ve| have)? (?:decided|agreed)|decision:|agreed:|for v1\b))", re.I)
_MAX_ACTIVE = 12


class ConsensusChanged(ValueError):
    pass


def _exists(conn):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='channel_consensus'").fetchone()


def _active(conn, channel, thread=None):
    if not _exists(conn):
        return []
    return conn.execute(
        "SELECT c.*, m.created AS source_created, m.thread AS source_thread FROM channel_consensus c"
        " JOIN messages m ON m.id=c.message AND m.channel=c.channel"
        " JOIN messages root ON root.id=c.thread AND root.channel=c.channel"
        " WHERE c.channel=? AND c.scope IN ('channel','topic') AND m.removed=0 AND root.removed=0"
        " AND root.thread IS NULL AND COALESCE(m.thread,m.id)=c.thread"
        " AND (? IS NULL OR c.scope='channel' OR c.thread=?) ORDER BY c.rowid DESC",
        (channel, thread, thread)).fetchall()


def confirmed(conn, channel, thread):
    rows = _active(conn, channel, thread)
    return [{"scope": r["scope"], "text": r["body"], "source": r["message"], "revision": r["revision"]}
            for r in reversed(rows)]


def evidence(conn, channel, thread):
    """Visible, confirmed agreements with links to their supporting messages."""
    result = []
    for row in reversed(_active(conn, channel, thread)):
        if row["thread"] != thread or channel_threads.read(conn, thread).archived_at:
            continue
        source = {"channelId": channel, "messageId": row["message"]}
        if row["source_thread"]:
            source["threadId"] = row["source_thread"]
        result.append({"scope": row["scope"], "text": row["body"], "revision": row["revision"],
                       "source": source, "createdAt": row["source_created"]})
    return result


def board(history, actor, channel):
    with history.database() as conn:
        if conn is None:
            return {}
        entries = [{"messageId": r["message"], "threadId": r["thread"], "scope": r["scope"],
                    "text": r["body"], "revision": r["revision"]} for r in _active(conn, channel)]
        if actor.is_owner:
            seen = (" AND NOT EXISTS (SELECT 1 FROM channel_consensus c WHERE c.message=m.id)"
                    if _exists(conn) else "")
            rows = conn.execute(
                "SELECT m.* FROM messages m WHERE m.channel=?" + _visible_sql(conn) + seen +
                " ORDER BY m.sequence DESC LIMIT 100", (channel,))
            found = []
            for row in rows:
                body = row["body"].strip()
                if (not body or len(body) > 600 or row["author"].startswith(AGENT_AUTHOR)
                        or ("mission_card" in row.keys() and row["mission_card"])
                        or "?" in body or "？" in body or not _DECIDED.search(body)):
                    continue
                if row["thread"]:
                    try:
                        history.find(conn, channel, row["thread"])
                    except Missing:
                        continue
                found.append({"messageId": row["id"], "threadId": row["thread"] or row["id"],
                              "scope": "suggestion", "text": body, "revision": 0})
                if len(found) == 4:
                    break
            entries = found + entries
        return {"agreements": entries} if entries else {}


def for_message(service, actor, channel, message):
    """Reopen a decision from its source, including a previously dismissed suggestion."""
    if not actor.is_owner:
        raise Refused("只有工作区所有者可以编辑共识")
    with service.registry._locked_state() as state:
        service._find(state, actor, channel, joined=True, archived=False, permission="post")
        with service.history.database() as conn:
            source = service.history.find(conn, channel, message)
            thread = source["thread"] or message
            service.history.find(conn, channel, thread)
            old = (conn.execute("SELECT * FROM channel_consensus WHERE channel=? AND message=?",
                                (channel, message)).fetchone() if _exists(conn) else None)
            active = old and old["thread"] == thread and old["scope"] in ("topic", "channel")
            return {"messageId": message, "threadId": thread, "revision": old["revision"] if old else 0,
                    "scope": old["scope"] if active else "suggestion",
                    "text": old["body"] if active else source["body"]}


def decide(root, service, actor, channel, change):
    """Confirm a specific source in its current location, or stage an owner-reviewed workspace proposal."""
    from src.workflow.members.context_proposals import ContextProposals

    if not actor.is_owner:
        raise Refused("只有工作区所有者可以确认或撤回共识")
    scope, text = change.scope, change.text.strip()
    if scope != "dismissed" and (not text or "\0" in text):
        raise ValueError("请填写共识内容")
    with service.registry._locked_state() as state:
        service._find(state, actor, channel, joined=True, archived=False, permission="post")
        with service.history.database(write=True) as conn:
            conn.execute("BEGIN IMMEDIATE")
            source = service.history.find(conn, channel, change.messageId)
            thread = source["thread"] or source["id"]
            anchor = service.history.find(conn, channel, thread)
            if thread != change.threadId or anchor["thread"] or not source["body"].strip():
                raise ConsensusChanged("消息已移动或不可用，请刷新频道看板")
            old = conn.execute("SELECT * FROM channel_consensus WHERE message=?", (change.messageId,)).fetchone()
            if change.revision != (old["revision"] if old else 0):
                raise ConsensusChanged("共识已被处理，请刷新频道看板")
            if scope == "workspace":
                proposal = ContextProposals(root).propose_addition(
                    text=text, channel=channel, thread=thread, message=change.messageId)
                # A wider proposal never changes an already-confirmed local agreement.
                if old:
                    return {"proposalId": proposal["id"]}
            elif scope in ("topic", "channel"):
                others = [r for r in _active(conn, channel, thread) if r["scope"] == scope
                          and r["message"] != change.messageId]
                if len(others) >= _MAX_ACTIVE:
                    raise ValueError("这个范围已有 12 条共识，请先合并或撤回旧内容")
                if any(r["body"] == text for r in others):
                    raise ValueError("该范围已经确认过相同内容")
            revision = change.revision + 1
            conn.execute(
                "INSERT INTO channel_consensus(message,channel,thread,scope,body,revision,confirmed_by)"
                " VALUES (?,?,?,?,?,?,?) ON CONFLICT(message) DO UPDATE SET thread=excluded.thread,"
                " scope=excluded.scope,body=excluded.body,revision=excluded.revision,confirmed_by=excluded.confirmed_by",
                (change.messageId, channel, thread, scope, text if scope in ("topic", "channel") else "",
                 revision, actor.id))
            return {"proposalId": proposal["id"]} if scope == "workspace" else {"revision": revision}
