"""Durable human messages, reactions, pins, and read markers for team channels."""
from __future__ import annotations

import json
import os
import sqlite3
import unicodedata
import uuid
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from heapq import nlargest
from pathlib import Path

from src.workflow.members import channel_events, channel_threads, person_mentions, thread_reads
from src.workflow.members.registry import Damaged, Missing

OWNER_KEY = "owner"
# 频道里 agent 发的消息：作者记成 "agent:<界面上的 agent id>"。人的键（成员 id、owner）不会以它开头。
AGENT_AUTHOR = "agent:"
PERSONAL_PROXY_AUTHOR = AGENT_AUTHOR + "personal-proxy:"
AGENT_REPLY_PREVIEW_LENGTH = 500


def _card_title(card: dict) -> str:
    content = card["content"]
    return content["question"] if content["kind"] == "poll" else content["questions"][0]["question"]
_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    sequence INTEGER PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    channel TEXT NOT NULL,
    author TEXT NOT NULL,
    body TEXT NOT NULL,
    created TEXT NOT NULL,
    client TEXT,
    thread TEXT,
    reply_to TEXT,
    opened INTEGER NOT NULL DEFAULT 0,
    media TEXT,
    thread_range TEXT,
    removed INTEGER NOT NULL DEFAULT 0,
    mission_card TEXT,
    mention_meta TEXT,
    UNIQUE (channel, author, client)
);
CREATE INDEX IF NOT EXISTS messages_in_channel ON messages(channel, sequence);
CREATE INDEX IF NOT EXISTS messages_in_thread ON messages(channel, thread, created);
CREATE TABLE IF NOT EXISTS channel_consensus (
    message TEXT PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    channel TEXT NOT NULL,
    thread TEXT NOT NULL,
    scope TEXT NOT NULL CHECK(scope IN ('topic','channel','workspace','dismissed')),
    body TEXT NOT NULL,
    revision INTEGER NOT NULL,
    confirmed_by TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS consensus_in_channel ON channel_consensus(channel, scope, thread);
CREATE TABLE IF NOT EXISTS pins (
    message TEXT PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    author TEXT NOT NULL,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS message_reactions (
    message TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    reaction TEXT NOT NULL,
    person TEXT NOT NULL,
    PRIMARY KEY(message, reaction, person)
);
CREATE TABLE IF NOT EXISTS message_reaction_changes (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    message TEXT NOT NULL UNIQUE REFERENCES messages(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS read_markers (
    channel TEXT NOT NULL,
    person TEXT NOT NULL,
    created TEXT NOT NULL,
    PRIMARY KEY(channel, person)
);
CREATE TABLE IF NOT EXISTS message_receipts (
    message TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    person TEXT NOT NULL,
    was_read INTEGER NOT NULL CHECK(was_read IN (0, 1)),
    PRIMARY KEY(message, person)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS person_direct_messages (
    channel TEXT PRIMARY KEY,
    first TEXT NOT NULL,
    second TEXT NOT NULL,
    creator TEXT NOT NULL,
    opened TEXT NOT NULL,
    CHECK(first < second AND creator IN (first, second)),
    UNIQUE(first, second)
);
CREATE INDEX IF NOT EXISTS direct_messages_by_second ON person_direct_messages(second);
CREATE TABLE IF NOT EXISTS channel_mutes (
    person TEXT NOT NULL,
    channel TEXT NOT NULL,
    PRIMARY KEY(person, channel)
);
CREATE TABLE IF NOT EXISTS mission_drafts (
    id TEXT PRIMARY KEY NOT NULL,
    thread_id TEXT NOT NULL UNIQUE REFERENCES messages(id) ON DELETE CASCADE,
    owner TEXT NOT NULL CHECK(owner = 'owner'),
    staff_id TEXT NOT NULL,
    staff_revision INTEGER NOT NULL CHECK(staff_revision > 0),
    role_id TEXT NOT NULL,
    role_revision INTEGER NOT NULL CHECK(role_revision > 0),
    title TEXT NOT NULL,
    goal TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status = 'proposed'),
    revision INTEGER NOT NULL CHECK(revision > 0),
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mission_draft_closures (
    mission_id TEXT PRIMARY KEY NOT NULL REFERENCES mission_drafts(id) ON DELETE CASCADE,
    closed_at TEXT NOT NULL,
    note TEXT
);
CREATE TABLE IF NOT EXISTS mission_runs (
    mission_id TEXT PRIMARY KEY NOT NULL REFERENCES mission_drafts(id) ON DELETE CASCADE,
    status TEXT NOT NULL CHECK(status IN ('active', 'paused', 'awaiting_close', 'done', 'canceled')),
    started_at TEXT NOT NULL,
    paused_at TEXT,
    pause_reason TEXT,
    closed_at TEXT,
    close_note TEXT,
    resume_tasks INTEGER NOT NULL DEFAULT 0 CHECK(resume_tasks IN (0, 1)),
    steps INTEGER NOT NULL DEFAULT 0 CHECK(steps >= 0)
);
CREATE TABLE IF NOT EXISTS mission_ci (
    mission_id TEXT PRIMARY KEY NOT NULL REFERENCES mission_runs(mission_id) ON DELETE CASCADE,
    recipient TEXT NOT NULL,
    repository TEXT NOT NULL,
    head_sha TEXT NOT NULL,
    workflow_id INTEGER NOT NULL,
    run_id INTEGER NOT NULL,
    attempt INTEGER NOT NULL,
    run_number INTEGER,
    conclusion TEXT,
    summary TEXT,
    received TEXT,
    digest TEXT,
    UNIQUE (repository, run_id, attempt)
);
CREATE TABLE IF NOT EXISTS mission_steps (
    mission_id TEXT NOT NULL REFERENCES mission_drafts(id) ON DELETE CASCADE,
    number INTEGER NOT NULL CHECK(number > 0),
    trigger TEXT NOT NULL,
    task_id TEXT UNIQUE,
    created TEXT NOT NULL,
    finished TEXT,
    outcome TEXT,
    stop_requested INTEGER NOT NULL DEFAULT 0 CHECK(stop_requested IN (0, 1)),
    launch_ready INTEGER NOT NULL DEFAULT 0 CHECK(launch_ready IN (0, 1)),
    PRIMARY KEY (mission_id, number)
);
CREATE TABLE IF NOT EXISTS mission_plans (
    mission_id TEXT NOT NULL REFERENCES mission_drafts(id) ON DELETE CASCADE,
    version INTEGER NOT NULL CHECK(version > 0),
    items TEXT NOT NULL,
    task_id TEXT,
    created TEXT NOT NULL,
    PRIMARY KEY (mission_id, version)
);
CREATE TABLE IF NOT EXISTS mission_decisions (
    id TEXT PRIMARY KEY NOT NULL,
    mission_id TEXT NOT NULL REFERENCES mission_drafts(id) ON DELETE CASCADE,
    task_id TEXT,
    message_id TEXT,
    question TEXT NOT NULL,
    options TEXT NOT NULL,
    recommendation TEXT,
    why TEXT,
    impact TEXT,
    blocking INTEGER NOT NULL CHECK(blocking IN (0, 1)),
    status TEXT NOT NULL CHECK(status IN ('pending', 'provisional', 'taken')),
    chosen TEXT,
    chosen_by TEXT,
    chosen_at TEXT,
    created TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS mission_decisions_of ON mission_decisions(mission_id, created);
CREATE TABLE IF NOT EXISTS mission_deliveries (
    id TEXT PRIMARY KEY NOT NULL,
    mission_id TEXT NOT NULL REFERENCES mission_drafts(id) ON DELETE CASCADE,
    task_id TEXT,
    message_id TEXT,
    summary TEXT NOT NULL,
    checklist TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending', 'accepted', 'changes_requested', 'superseded')),
    note TEXT,
    decided_by TEXT,
    decided_at TEXT,
    created TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS mission_deliveries_of ON mission_deliveries(mission_id, created);
CREATE TABLE IF NOT EXISTS mission_participants (
    mission_id TEXT NOT NULL REFERENCES mission_drafts(id) ON DELETE CASCADE,
    person TEXT NOT NULL CHECK(person != 'owner'),
    role TEXT NOT NULL CHECK(role IN ('decide', 'comment')),
    added_by TEXT,
    created TEXT NOT NULL,
    PRIMARY KEY (mission_id, person)
);
CREATE TABLE IF NOT EXISTS mission_setters (
    mission_id TEXT PRIMARY KEY NOT NULL REFERENCES mission_drafts(id) ON DELETE CASCADE,
    person TEXT NOT NULL CHECK(person != 'owner'),
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mission_merges (
    version INTEGER PRIMARY KEY NOT NULL,
    done TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mission_reply_receipts (
    message_id TEXT PRIMARY KEY NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    task_id TEXT,
    delivered INTEGER NOT NULL DEFAULT 0 CHECK(delivered IN (0, 1))
);
CREATE TABLE IF NOT EXISTS mission_delivery_checks (
    delivery_id TEXT NOT NULL REFERENCES mission_deliveries(id) ON DELETE CASCADE,
    item_id TEXT NOT NULL,
    person TEXT NOT NULL,
    PRIMARY KEY (delivery_id, item_id, person)
);
"""

REACTION_MAX_LENGTH = 32


def _emoji_symbol(char: str) -> bool:
    # Keep new pictographs working on Python versions with older Unicode data.
    return char in "‼⁉" or unicodedata.category(char) == "So" or 0x1F000 <= ord(char) <= 0x1FAFF


def _check_reaction(reaction: str) -> None:
    if reaction in ("+1", "-1"):
        return
    if not 0 < len(reaction) <= REACTION_MAX_LENGTH:
        raise ValueError("表情无效")
    if reaction[0] in "0123456789#*" and reaction[1:] in ("\u20e3", "\ufe0f\u20e3"):
        return
    if _emoji_symbol(reaction[0]) and all(
        _emoji_symbol(char) or char in "\u200d\ufe0e\ufe0f" or 0xE0020 <= ord(char) <= 0xE007F
        for char in reaction[1:]
    ):
        return
    raise ValueError("表情无效")


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _before(value: str) -> str:
    moment = _parse_stamp(value)
    if moment.tzinfo is None:
        raise ValueError("消息时间需要时区")
    return _stamp(moment)


def _parse_stamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


_GIF_FIELDS = {"kind", "provider", "id", "title", "width", "height"}


_VOICE_FIELDS = {"kind", "clipId", "durationMs", "peaks", "expiresAt"}


def _check_voice(media):
    if (not _VOICE_FIELDS <= set(media) <= _VOICE_FIELDS | {"noWords"}
            or not isinstance(media["clipId"], str) or not 0 < len(media["clipId"]) <= 64
            or type(media["durationMs"]) is not int or not 0 < media["durationMs"] <= 10 * 60_000
            or not isinstance(media["peaks"], list) or len(media["peaks"]) > 64
            or any(type(p) not in (int, float) or not 0 <= p <= 1 for p in media["peaks"])
            or not isinstance(media["expiresAt"], str) or media.get("noWords", True) is not True):
        raise ValueError("消息附带的录音无效")
    return dict(media)


def check_media(media):
    """消息附带的 GIF 或录音。GIF 的尺寸、录音的存放由上层核实后填好，这里只拒绝形状不对的。"""
    if media is None:
        return None
    if isinstance(media, dict) and media.get("kind") == "voice":
        return _check_voice(media)
    if (not isinstance(media, dict) or set(media) != _GIF_FIELDS or media["kind"] != "gif"
            or media["provider"] != "giphy" or not isinstance(media["id"], str) or not media["id"]
            or len(media["id"]) > 64 or not isinstance(media["title"], str) or len(media["title"]) > 300
            or any(type(media[key]) is not int or not 0 < media[key] <= 10000 for key in ("width", "height"))):
        raise ValueError("消息附带的图片无效")
    return dict(media)


def _migrate(conn) -> None:
    """Read-only clients can still read histories that predate these columns."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(messages)")}
    if "media" not in columns:
        conn.execute("ALTER TABLE messages ADD COLUMN media TEXT")
    if "thread_range" not in columns:
        conn.execute("ALTER TABLE messages ADD COLUMN thread_range TEXT")
    if "removed" not in columns:
        conn.execute("ALTER TABLE messages ADD COLUMN removed INTEGER NOT NULL DEFAULT 0")
    if "mission_card" not in columns:
        conn.execute("ALTER TABLE messages ADD COLUMN mission_card TEXT")
    if "mention_meta" not in columns:
        conn.execute("ALTER TABLE messages ADD COLUMN mention_meta TEXT")
    mentions = {row[1] for row in conn.execute("PRAGMA table_info(person_mention_posts)")}
    if mentions and "group_allowed" not in mentions:
        conn.execute("ALTER TABLE person_mention_posts ADD COLUMN group_allowed INTEGER NOT NULL DEFAULT 0")
    steps = {row[1] for row in conn.execute("PRAGMA table_info(mission_steps)")}
    if "launch_ready" not in steps:
        conn.execute("ALTER TABLE mission_steps ADD COLUMN launch_ready INTEGER NOT NULL DEFAULT 0 "
                     "CHECK(launch_ready IN (0, 1))")
    deliveries = {row[1] for row in conn.execute("PRAGMA table_info(mission_deliveries)")}
    if deliveries and "wiki_page" not in deliveries:
        conn.execute("ALTER TABLE mission_deliveries ADD COLUMN wiki_page TEXT")      # 验收时存成的那页 Wiki
    conn.execute("CREATE INDEX IF NOT EXISTS live_thread_ranges ON messages(channel, sequence) "
                 "WHERE thread_range IS NOT NULL AND removed = 0")
    # 话题目标没有表态、加入申请和建议了（ADR-038 第 7 步）：旧库里的这三张表删掉
    for table in ("mission_decision_opinions", "mission_join_requests", "mission_suggestions"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")


def _has_ranges(conn):
    return conn.execute("SELECT 1 FROM pragma_table_info('messages') WHERE name = 'removed'").fetchone() is not None


def _visible(row):
    return row is not None and not ("removed" in row.keys() and row["removed"])


def _context(row):
    return json.loads(row["thread_range"]) if "thread_range" in row.keys() and row["thread_range"] else None


def _visible_sql(conn):
    return " AND m.removed = 0" if _has_ranges(conn) else ""


def _approved_snapshot(card, source, *, full_spec):
    from src.workflow.specs import parse, requires_project_tests

    snapshot = {"id": card["id"], "version": card["version"], "title": card["title"], "slug": card["slug"],
                "source": source}
    if requires_project_tests(card["acceptance"]):
        snapshot["projectTestsRequired"] = True
    if full_spec or len(card["body"]) <= 3000:
        return {**snapshot, "body": card["body"]}
    sections = parse(card["body"])["sections"]
    return {**snapshot, "acceptance": card["acceptance"], "outOfScope": sections["不做什么"],
            "goal": sections["目标"], "readFull": "调用 read_spec，传入此处的 slug 和 version 获取完整规格。"}


def hand_over_authorship(path, member_id: str) -> dict:
    """所有者转让时用（服务停着、维护锁里）：前任以所有者身份留下的发言、置顶、表情、确认的共识，
    从座位键 ``owner`` 改记到给他预留的成员标识下，不再显示成新所有者的。他接受邀请回来后这些归回他名下，
    回来之前和已离开的成员一样显示。返回每类改了几条；没有频道记录时都是 0。"""

    counts = {"messages": 0, "pins": 0, "reactions": 0, "consensus": 0}
    path = Path(path)
    if path.is_symlink():
        raise Damaged("频道记录不能是符号链接")
    if not path.exists():
        return counts
    proxy_old, proxy_new = PERSONAL_PROXY_AUTHOR + OWNER_KEY, PERSONAL_PROXY_AUTHOR + member_id
    with closing(sqlite3.connect(path)) as conn, conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "messages" in tables:
            counts["messages"] = conn.execute("UPDATE messages SET author = CASE author WHEN ? THEN ? ELSE ? END"
                                              " WHERE author IN (?, ?)",
                                              (OWNER_KEY, member_id, proxy_new, OWNER_KEY, proxy_old)).rowcount
        if "message_receipts" in tables:
            conn.execute("UPDATE message_receipts SET person = ? WHERE person = ?", (member_id, OWNER_KEY))
        for table, column, key in (("pins", "author", "pins"), ("message_reactions", "person", "reactions"),
                                   ("channel_consensus", "confirmed_by", "consensus")):
            if table in tables:
                counts[key] = conn.execute(f"UPDATE {table} SET {column} = ? WHERE {column} = ?",
                                           (member_id, OWNER_KEY)).rowcount
    return counts


class _WriteConnection(sqlite3.Connection):
    """Track new timeline rows within this transaction, never publish on rollback."""
    changed: set[str]
    receipt_authors: dict[str, set[str]]


class ChannelHistory:
    def __init__(self, directory: Path, owner_id: str):
        self.path = directory / "channel-messages.sqlite3"
        self.owner_id = owner_id
        self.cards = None           # TeamChannels 接上：agent 发的投票、选择卡跟着消息显示

    def person_id(self, key: str) -> str:
        return self.owner_id if key == OWNER_KEY else key

    def author(self, key: str) -> dict:
        if key.startswith(PERSONAL_PROXY_AUTHOR):
            return {"type": "agent", "id": "personal-proxy:" + self.person_id(key.removeprefix(PERSONAL_PROXY_AUTHOR))}
        if key.startswith(AGENT_AUTHOR):
            return {"type": "agent", "id": key[len(AGENT_AUTHOR):]}
        return {"type": "person", "id": self.person_id(key)}

    def message(self, row, viewer, *, reactions=None, conn=None) -> dict:
        result = {"id": row["id"], "channelId": row["channel"], "threadId": row["thread"],
                  "author": self.author(row["author"]), "body": row["body"],
                  "mentionedAgentIds": [], "agentRunId": None,
                  "createdAt": row["created"], "sequence": row["sequence"]}
        meta = {}
        mention_meta = row["mention_meta"] if "mention_meta" in row.keys() else None
        if mention_meta:
            stored = json.loads(mention_meta)
            field = "personalProxy" if row["author"].startswith(PERSONAL_PROXY_AUTHOR) else "progressQuery"
            if field in stored:
                meta[field] = stored[field]
            if field == "progressQuery" and row["author"].startswith(AGENT_AUTHOR) and "runProgress" in stored:
                from src.workflow.staff.channel_progress import reply_progress
                if progress := reply_progress(stored["runProgress"], row["created"]):
                    meta["runProgress"] = progress
        if row["reply_to"]:
            meta["replyTo"] = row["reply_to"]
        if (context := _context(row)) is not None:
            title = channel_threads.read(conn, row["id"]).title if conn is not None else None
            meta["threadStart"] = {"title": title or row["body"], "contextChannelId": context["channelId"],
                                   "firstMessageId": context["firstMessageId"], "lastMessageId": context["lastMessageId"],
                                   "count": context["count"], "moved": bool(context.get("moved")),
                                   "movedCount": int(context.get("movedCount") or 0)}
        media = row["media"] if "media" in row.keys() else None
        if media:
            media = json.loads(media)
            if media.get("kind") == "voice":
                meta["voice"] = {key: value for key, value in media.items() if key != "kind"}
            else:
                meta["media"] = media
        card = row["mission_card"] if "mission_card" in row.keys() else None
        if card and card.startswith("spec:"):       # 规格书的批准卡、交接卡（ADR-038）：界面按 id 去取内容
            _, kind, card_id = card.split(":", 2)
            meta["specCard"] = {"kind": kind, "id": card_id}
        elif card:                                  # Mission 的决定卡、交付卡：界面按 id 去取内容
            kind, mission_id, card_id = card.split(":", 2)
            meta["missionDecision" if kind == "decision" else "missionDelivery"] = {"missionId": mission_id, "id": card_id}
        if self.cards is not None and row["author"].startswith(AGENT_AUTHOR):
            cards = self.cards.by_message([row["id"]]).get(row["id"])
            if cards:
                meta["artifacts"] = [{"id": card["id"], "version": 1, "title": _card_title(card)} for card in cards]
        if meta:
            result["meta"] = meta
        if viewer == row["author"] and row["client"] is not None:
            result["clientId"] = row["client"]
        if "pinned" in row.keys() and row["pinned"]:
            result["pinned"] = True
        if reactions:
            result["reactions"] = reactions
        return result

    @contextmanager
    def database(self, *, write=False):
        """Callers hold the member registry lock while checking access and writing."""
        from src.workflow.members import person_mention_proxy

        if self.path.is_symlink():
            raise Damaged("频道记录不能是符号链接")
        if not write and not self.path.exists():
            yield None
            return
        if write and not self.path.exists():
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
            os.close(fd)
        try:
            mode = "rw" if write else "ro"
            factory = _WriteConnection if write else sqlite3.Connection
            path = self.path.resolve()
            uri = path.as_uri() + f"?mode={mode}"
            with closing(sqlite3.connect(uri, uri=True, factory=factory)) as conn, conn:
                conn.row_factory = sqlite3.Row
                conn.create_function("has_text", 1, lambda text: bool(text.strip()), deterministic=True)
                if write:
                    conn.changed = set()
                    conn.receipt_authors = {}
                    conn.execute("PRAGMA foreign_keys = ON")
                    conn.executescript("BEGIN;" + _SCHEMA + channel_threads.SCHEMA + thread_reads.SCHEMA
                                       + person_mentions.SCHEMA + person_mention_proxy.SCHEMA + "COMMIT;")
                    _migrate(conn)
                yield conn
            if write and conn.changed:
                channel_events.notify(path.parent, conn.changed)
            if write and conn.receipt_authors:
                channel_events.notify_receipts(path.parent, conn.receipt_authors)
        except sqlite3.Error as error:
            raise Damaged("频道消息记录不可用") from error

    @staticmethod
    def find(conn, channel: str, message_id: str):
        row = conn.execute("SELECT m.*, p.message IS NOT NULL AS pinned FROM messages m "
                           "LEFT JOIN pins p ON p.message = m.id WHERE m.channel = ? AND m.id = ?",
                           (channel, message_id)).fetchone() if conn is not None else None
        if not _visible(row):
            raise Missing("没有这条消息")
        return row

    def confirmed_facts(self, conn, channel, thread, *, full_spec=True, legacy_handoff=False,
                        exclude_decision_task_id=None):
        """Read channel facts on the caller's authorized history snapshot."""
        from src.workflow.members.channel_consensus import evidence
        from src.workflow.members.discussions import Discussions
        from src.workflow.members.spec_cards import SpecCards

        if thread:
            anchor = self.find(conn, channel, thread)
            if anchor["thread"] is not None or channel_threads.read(conn, thread).archived_at:
                raise Missing("话题已归档或不可见")
        if conn is None:
            return {}
        result = {}
        if agreements := evidence(conn, channel, thread):
            result["agreements"] = agreements
        if not thread:
            return result

        def source(message_id):
            return {"channelId": channel, "threadId": thread, "messageId": message_id}

        for row in Discussions(self.path.parent).decided_in(channel, thread):
            receipt = conn.execute(
                "SELECT m.id FROM messages m WHERE m.channel = ? AND m.thread = ? AND m.client = ?"
                " AND m.author IN (?, ?)" + _visible_sql(conn),
                (channel, thread, f"discussion:{row['id']}:decided", OWNER_KEY, row["decided_by"])).fetchone()
            if not receipt:
                continue
            chosen = row["memo"]["options"][row["choice"] - 1]
            result.setdefault("discussionDecisions", []).append({
                "question": row["question"][:240], "chosen": chosen["title"][:120],
                "summary": chosen["summary"][:300], "note": (row["note"] or "")[:500],
                "source": source(receipt["id"]), "revision": row["decided_at"],
            })
        if "mission_card" in anchor.keys():
            handoff = conn.execute(
                "SELECT m.* FROM messages m WHERE m.channel = ? AND (m.id = ? OR m.thread = ?)"
                " AND m.mission_card LIKE 'spec:handoff:%' ORDER BY m.sequence DESC LIMIT 1",
                (channel, thread, thread)).fetchone()
            if _visible(handoff):
                specs = SpecCards(self.path.parent)
                card = specs.by_handoff(channel, thread)
                if card and handoff["mission_card"] == "spec:handoff:" + card["id"]:
                    result["approvedHandoff"] = _approved_snapshot(card, source(handoff["id"]), full_spec=full_spec)
                elif legacy_handoff and not specs.path.exists():
                    body = handoff["body"]
                    intro, separator, approved = body.partition("\n验收标准：\n")
                    result["legacyHandoff"] = intro.split("\n", 1)[0] + separator + approved if separator else body
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'mission_decisions'").fetchone():
            decisions = conn.execute(
                "SELECT d.question, d.chosen, d.chosen_at, d.message_id FROM mission_decisions d"
                " JOIN mission_drafts g ON d.mission_id = g.id JOIN messages m ON m.id = d.message_id"
                " WHERE g.thread_id = ? AND m.channel = ? AND m.thread = ?"
                " AND (? IS NULL OR d.task_id IS NULL OR d.task_id != ?)"
                " AND d.status = 'taken' AND d.chosen IS NOT NULL" + _visible_sql(conn)
                + " ORDER BY d.chosen_at DESC, m.sequence DESC LIMIT 5",
                (thread, channel, thread, exclude_decision_task_id, exclude_decision_task_id)).fetchall()
            if decisions:
                result["decisions"] = [{"question": row["question"][:240], "chosen": row["chosen"][:240],
                                        "source": source(row["message_id"]), "revision": row["chosen_at"]}
                                       for row in reversed(decisions)]
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'mission_deliveries'").fetchone():
            change = conn.execute(
                "SELECT d.summary, d.note, d.decided_at, d.message_id FROM mission_deliveries d"
                " JOIN mission_drafts g ON d.mission_id = g.id JOIN messages m ON m.id = d.message_id"
                " WHERE g.thread_id = ? AND m.channel = ? AND m.thread = ? AND d.status = 'changes_requested'"
                " AND (? IS NULL OR d.task_id != ?)" + _visible_sql(conn)
                + " ORDER BY d.decided_at DESC, m.sequence DESC LIMIT 1",
                (thread, channel, thread, exclude_decision_task_id, exclude_decision_task_id)).fetchone()
            if change:
                result["deliveryChanges"] = {"note": change["note"], "summary": change["summary"],
                                              "source": source(change["message_id"]), "revision": change["decided_at"]}
        return result

    def work_sources(self, channel, message_ids):
        """Read only visible source messages in this channel, including old histories without tombstones."""
        ids = tuple(dict.fromkeys(message_id for message_id in message_ids if message_id))
        if not ids:
            return {}
        found = {}
        with self.database() as conn:
            if conn is None:
                return found
            visible = _visible_sql(conn)
            for offset in range(0, len(ids), 200):
                batch = ids[offset:offset + 200]
                marks = ",".join("?" for _ in batch)
                rows = conn.execute(f"SELECT id, body, thread FROM messages m WHERE channel = ? "
                                    f"AND id IN ({marks}){visible}", (channel, *batch))
                found.update((row["id"], row) for row in rows)
        return found

    @staticmethod
    def _has_reactions(conn):
        # Old histories stay readable without opening a write transaction to migrate them.
        return conn is not None and conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'message_reactions'"
        ).fetchone() is not None

    def reactions(self, conn, message_ids):
        if not message_ids or not self._has_reactions(conn):
            return {}
        grouped = {}
        for offset in range(0, len(message_ids), 200):
            batch = message_ids[offset:offset + 200]
            marks = ",".join("?" for _ in batch)
            rows = conn.execute(
                f"SELECT message, reaction, person FROM message_reactions WHERE message IN ({marks}) "
                "ORDER BY message, reaction, person", batch)
            for message, reaction, person in rows:
                grouped.setdefault(message, {}).setdefault(reaction, []).append(self.person_id(person))
        return {message: [{"reaction": reaction, "count": len(people), "userIds": people}
                          for reaction, people in reactions.items()]
                for message, reactions in grouped.items()}

    def set_reaction(self, message_id, person, reaction, enabled):
        _check_reaction(reaction)
        with self.database(write=True) as conn:
            if enabled:
                changed = conn.execute(
                    "INSERT INTO message_reactions(message, reaction, person) VALUES (?, ?, ?) "
                    "ON CONFLICT(message, reaction, person) DO NOTHING", (message_id, reaction, person))
            else:
                changed = conn.execute(
                    "DELETE FROM message_reactions WHERE message = ? AND reaction = ? AND person = ?",
                    (message_id, reaction, person))
            if changed.rowcount:
                # One durable cursor per changed message, coalescing changes rather than growing per toggle.
                conn.execute("INSERT OR REPLACE INTO message_reaction_changes(message) VALUES (?)", (message_id,))
            return self.reactions(conn, [message_id]).get(message_id, [])

    def reaction_cursor(self, conn, channel):
        if not self._has_reactions(conn):
            return 0
        return conn.execute(
            "SELECT coalesce(max(r.sequence), 0) FROM message_reaction_changes r "
            "JOIN messages m ON m.id = r.message WHERE m.channel = ?", (channel,)).fetchone()[0]

    def reaction_changes(self, conn, channel, after):
        if not self._has_reactions(conn):
            return []
        rows = conn.execute(
            "SELECT r.sequence, r.message FROM message_reaction_changes r JOIN messages m ON m.id = r.message "
            "WHERE m.channel = ? AND r.sequence > ? ORDER BY r.sequence LIMIT 100", (channel, after)).fetchall()
        reactions = self.reactions(conn, [row["message"] for row in rows])
        return [(row["sequence"], row["message"], reactions.get(row["message"], [])) for row in rows]

    def initialize_task_thread(self, channel, actor, root_id):
        """Persist a structural task thread root for replies and read markers."""
        with self.database(write=True) as conn:
            conn.execute("INSERT INTO messages(id, channel, author, body, created) VALUES (?, ?, ?, '', ?)",
                         (root_id, channel, actor, _stamp(datetime.now(timezone.utc))))

    def task_thread_overviews(self, conn, roots):
        """Project task replies and their first five authors from one history snapshot."""
        if conn is None:
            return {}
        roots = list(roots)
        result = {}
        for start in range(0, len(roots), 200):
            batch = roots[start:start + 200]
            bindings = ", ".join("(?, ?)" for _ in batch)
            values = [value for entry in batch for value in entry]
            rows = conn.execute(
                f"WITH requested(channel, root_id) AS (VALUES {bindings}) "
                "SELECT root.id, root.channel, count(reply.id) AS count, max(reply.created) AS last_at "
                "FROM requested JOIN messages root ON root.channel = requested.channel "
                "AND root.id = requested.root_id AND root.thread IS NULL "
                "LEFT JOIN messages reply ON reply.channel = root.channel AND reply.thread = root.id "
                "GROUP BY root.id, root.channel", values,
            )
            for row in rows:
                participants = self.task_thread_authors(conn, row["channel"], row["id"])
                result[row["id"]] = {"count": row["count"], "lastAt": row["last_at"],
                                     "participants": participants, "working": False}
        return result

    def task_thread_authors(self, conn, channel, root_id):
        return [self.author(row["author"]) for row in conn.execute(
            "SELECT author FROM messages WHERE channel = ? AND thread = ? GROUP BY author "
            "ORDER BY min(sequence) LIMIT 5", (channel, root_id))]

    def has_client_message(self, channel, actor, client) -> bool:
        """Whether this author has already delivered the message with the given retry key."""
        with self.database() as conn:
            return conn is not None and conn.execute(
                "SELECT 1 FROM messages WHERE channel = ? AND author = ? AND client = ?",
                (channel, actor, client),
            ).fetchone() is not None

    def append(self, channel, actor, body, client, thread, reply_to, opened, media=None, mission_card=None):
        with self.database(write=True) as conn:
            message, _created = self.append_in(conn, channel, actor, body, client, thread, reply_to, opened,
                                                media, mission_card)
            return message

    def append_in(self, conn, channel, actor, body, client, thread, reply_to, opened, media=None, mission_card=None,
                  *, mention_meta=None, run_progress=None):
        """Append or read the exact prior message within the caller's transaction."""
        media = check_media(media)
        stored = json.dumps(media, ensure_ascii=False, sort_keys=True) if media else None
        metadata = json.dumps(mention_meta, ensure_ascii=False, sort_keys=True) if mention_meta else None
        if client is not None:
            existing = conn.execute("SELECT * FROM messages WHERE channel = ? AND author = ? AND client = ?",
                                    (channel, actor, client)).fetchone()
            if existing is not None:
                if not _visible(existing):
                    raise Missing("没有这条消息")
                # The first committed reply owns its timing. A sweep after restart may
                # no longer have live engine observations for the original attempt.
                prior = existing["mention_meta"]
                if prior and actor.startswith(AGENT_AUTHOR) and not actor.startswith(PERSONAL_PROXY_AUTHOR):
                    identity = json.loads(prior)
                    identity.pop("runProgress", None)
                    prior = json.dumps(identity, ensure_ascii=False, sort_keys=True) if identity else None
                if (existing["body"], existing["thread"], existing["reply_to"], existing["opened"],
                        existing["media"], prior) != (body, thread, reply_to, int(opened), stored, metadata):
                    raise ValueError("同一条消息的重试内容发生变化")
                reactions = self.reactions(conn, [existing["id"]]).get(existing["id"])
                return self.message(existing, actor, reactions=reactions), False
        if thread is not None and self.find(conn, channel, thread)["thread"] is not None:
            raise ValueError("线程需要使用频道中的原消息")
        if thread is not None:
            channel_threads.read(conn, thread, initialized=True).allow_reply()
        if reply_to is not None:
            self.find(conn, channel, reply_to)
        now = self._next_stamp(conn, channel)
        if run_progress and actor.startswith(AGENT_AUTHOR) and not actor.startswith(PERSONAL_PROXY_AUTHOR):
            metadata = json.dumps({**(mention_meta or {}), "runProgress": run_progress}, sort_keys=True)
        message_id = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO messages(id, channel, author, body, created, client, thread, reply_to, opened, media,"
            " mission_card, mention_meta) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (message_id, channel, actor, body, now, client, thread, reply_to, int(opened), stored, mission_card,
             metadata))
        if thread is not None:
            channel_threads.apply(conn, channel, thread, actor, "reopen", now)
        elif isinstance(conn, _WriteConnection):
            conn.changed.add(channel)
        return self.message(self.find(conn, channel, message_id), actor), True

    @staticmethod
    def _next_stamp(conn, channel):
        latest = conn.execute("SELECT created FROM messages WHERE channel = ? ORDER BY sequence DESC LIMIT 1",
                              (channel,)).fetchone()
        now = datetime.now(timezone.utc)
        return _stamp(max(now, _parse_stamp(latest[0]) + timedelta(microseconds=1)) if latest else now)

    def messages(self, channel, viewer, *, before="", limit=100, thread=None, after=None):
        with self.database() as conn:
            if thread:
                root = self.find(conn, channel, thread)
                if root["thread"] is not None:
                    raise Missing("没有这个线程")
            if conn is None:
                return []
            visible = _visible_sql(conn)
            if after is not None:
                # A live watcher follows the committed sequence, including replies.
                rows = conn.execute(
                    "SELECT m.*, p.message IS NOT NULL AS pinned FROM messages m "
                    "LEFT JOIN pins p ON p.message = m.id WHERE channel = ? AND sequence > ?"
                    f"{visible} ORDER BY sequence LIMIT ?",
                    (channel, after, limit)).fetchall()
            else:
                cutoff = _before(before) if before else "9999"
                rows = conn.execute(
                    "SELECT m.*, p.message IS NOT NULL AS pinned FROM messages m LEFT JOIN pins p ON p.message = m.id "
                    f"WHERE m.channel = ? AND m.thread IS ? AND m.created < ?{visible} "
                    "ORDER BY sequence DESC LIMIT ?", (channel, thread, cutoff, limit)
                ).fetchall()[::-1]
                if thread and root["created"] < cutoff:
                    rows.insert(0, root)
            reactions = self.reactions(conn, [row["id"] for row in rows])
            return [self.message(row, viewer, reactions=reactions.get(row["id"]), conn=conn) for row in rows]

    def anchored_message(self, channel, viewer, message_id, *, thread=None):
        with self.database() as conn:
            row = self.find(conn, channel, message_id)
            if thread:
                root = self.find(conn, channel, thread)
                if root["thread"] is not None or (row["id"] != thread and row["thread"] != thread):
                    raise Missing("没有这条话题消息")
            elif row["thread"] is not None:
                raise Missing("没有这条频道消息")
            reactions = self.reactions(conn, [message_id]).get(message_id)
            return self.message(row, viewer, reactions=reactions, conn=conn)

    @staticmethod
    def search(conn, channels, needle, *, after="", before="", oldest=False, limit=20, legacy_mentions=False):
        """在这几个频道里按子串找消息（不分大小写），默认新的在前。语音没有文字，找不到。"""
        if conn is None or not channels or not needle:
            return []
        marks = ",".join("?" * len(channels))
        escaped = needle.casefold().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        ordinary_messages = " AND m.thread_range IS NULL" if _has_ranges(conn) else ""
        direct = "1"
        if legacy_mentions:
            ordinary_messages += _visible_sql(conn)
            cutoff = person_mentions.cutover(conn)
            if cutoff is not None:
                direct = (f"(m.sequence<={cutoff} AND NOT EXISTS "
                          "(SELECT 1 FROM person_mention_posts mp WHERE mp.message=m.id))")
                conn.create_function("group_mention", 1, lambda text: bool(person_mentions.GROUP_TOKEN.search(text)))
                ordinary_messages += (f" AND ({direct} OR (group_mention(m.body) AND EXISTS "
                                      "(SELECT 1 FROM person_mention_posts mp WHERE mp.message=m.id "
                                      "AND mp.group_allowed=1)))")
        rows = conn.execute(
            f"SELECT m.*, p.message IS NOT NULL AS pinned, {direct} AS legacy_direct "
            f"FROM messages m LEFT JOIN pins p ON p.message = m.id "
            f"WHERE m.channel IN ({marks}) AND lower(m.body) LIKE ? ESCAPE '\\' AND m.created >= ? AND m.created < ?"
            f"{ordinary_messages} "
            f"ORDER BY m.sequence {'ASC' if oldest else 'DESC'} LIMIT ?",
            (*channels, f"%{escaped}%", after or "", before or "9999", limit)).fetchall()
        return list(rows)

    @staticmethod
    def latest_sequence(conn, channel):
        if conn is None:
            return 0
        return conn.execute("SELECT coalesce(max(sequence), 0) FROM messages WHERE channel = ?",
                            (channel,)).fetchone()[0]

    @staticmethod
    def find_by_id(conn, message_id):
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone() if conn is not None else None
        if not _visible(row):
            raise Missing("没有这条消息")
        return row

    @staticmethod
    def has_thread_replies(conn, channel, thread):
        return conn.execute("SELECT 1 FROM messages WHERE channel = ? AND thread = ? LIMIT 1",
                            (channel, thread)).fetchone() is not None

    @staticmethod
    def is_range(row):
        return "thread_range" in row.keys() and row["thread_range"] is not None

    def _range_selection(self, conn, channel, first, last, excluded):
        start = self.find(conn, channel, first)
        end = self.find(conn, channel, last)
        if (start["thread"] is not None or end["thread"] is not None or self.is_range(start) or self.is_range(end)
                or start["sequence"] > end["sequence"]):
            raise ValueError("话题的选段必须从频道中的原消息开始和结束")
        rows = conn.execute(
            "SELECT id, body FROM messages WHERE channel = ? AND sequence BETWEEN ? AND ? "
            "AND thread IS NULL AND thread_range IS NULL ORDER BY sequence LIMIT 201",
            (channel, start["sequence"], end["sequence"]),
        ).fetchall()
        selected = {row["id"] for row in rows}
        if len(rows) > 200 or not set(excluded) <= selected or {first, last} & set(excluded):
            raise ValueError("选段最多 200 条消息，且不能排除起止消息或选段外的消息")
        return {"channelId": channel, "firstMessageId": first, "lastMessageId": last,
                "excludedMessageIds": sorted(set(excluded)), "count": len(rows) - len(set(excluded)),
                "moved": False}, " ".join(start["body"].split())[:200]

    def create_range(self, conn, channel, actor, first, last, excluded, title):
        context, excerpt = self._range_selection(conn, channel, first, last, excluded)
        encoded = json.dumps(context, separators=(",", ":"))
        old = conn.execute(
            "SELECT m.* FROM messages m JOIN thread_lifecycle l ON l.message = m.id "
            "WHERE m.channel = ? AND m.author = ? AND m.thread_range = ? AND m.removed = 0 AND l.title IS ?",
            (channel, actor, encoded, title),
        ).fetchone()
        if old is not None:
            return old
        identifier = str(uuid.uuid4())
        conn.execute("INSERT INTO messages(id, channel, author, body, created, thread_range) VALUES (?, ?, ?, ?, ?, ?)",
                     (identifier, channel, actor, excerpt, self._next_stamp(conn, channel), encoded))
        channel_threads.write(conn, channel, identifier, channel_threads.ThreadState(title=title), "created")
        if isinstance(conn, _WriteConnection):
            conn.changed.add(channel)
        return self.find(conn, channel, identifier)

    def move_range(self, conn, row):
        """「拿出频道」：选段里的消息改挂到话题根消息下，变成话题的回复，频道主时间线里就看不到了。
        它们都写在根消息之前（真正的回复都在根消息之后），「放回频道」据此只挑回这几条。"""
        if not self.is_range(row):
            raise ValueError("只有从频道选段建立的话题能拿出频道")
        channel, thread = row["channel"], row["id"]
        state = channel_threads.read(conn, thread, initialized=True)
        state.allow_reply()
        context = _context(row)
        if context.get("moved"):
            return self.find(conn, channel, thread)
        start = self.find(conn, channel, context["firstMessageId"])
        end = self.find(conn, channel, context["lastMessageId"])
        excluded = set(context.get("excludedMessageIds") or [])
        ids = [found[0] for found in conn.execute(
            "SELECT id FROM messages WHERE channel = ? AND sequence BETWEEN ? AND ? AND thread IS NULL "
            "AND thread_range IS NULL AND removed = 0 AND created < ? ORDER BY sequence",
            (channel, start["sequence"], end["sequence"], row["created"])) if found[0] not in excluded]
        if ids and conn.execute(
                f"SELECT 1 FROM messages WHERE channel = ? AND thread IN ({','.join('?' for _ in ids)}) LIMIT 1",
                (channel, *ids)).fetchone():
            raise channel_threads.ThreadInUse("选段里有消息自己带着回复，不能拿出频道")
        conn.executemany("UPDATE messages SET thread = ? WHERE id = ?", [(thread, message) for message in ids])
        context.update(moved=True, movedCount=len(ids))
        conn.execute("UPDATE messages SET thread_range = ? WHERE id = ?", (json.dumps(context, separators=(",", ":")), thread))
        channel_threads.write(conn, channel, thread, state, "context")
        return self.find(conn, channel, thread)

    def return_range(self, conn, row):
        """「放回频道」：拿出来的那几条（写在根消息之前的回复）挂回频道主时间线。"""
        if not self.is_range(row):
            raise ValueError("只有从频道选段建立的话题能放回频道")
        channel, thread = row["channel"], row["id"]
        state = channel_threads.read(conn, thread, initialized=True)
        state.allow_reply()
        context = _context(row)
        if not context.get("moved"):
            return self.find(conn, channel, thread)
        conn.execute("UPDATE messages SET thread = NULL WHERE channel = ? AND thread = ? AND created < ?",
                     (channel, thread, row["created"]))
        context.update(moved=False, movedCount=0)
        conn.execute("UPDATE messages SET thread_range = ? WHERE id = ?", (json.dumps(context, separators=(",", ":")), thread))
        channel_threads.write(conn, channel, thread, state, "context")
        return self.find(conn, channel, thread)

    def change_range(self, conn, row, selection, title, *, set_title):
        if not self.is_range(row):
            raise ValueError("只有从频道选段建立的话题可以调整选段")
        if (_context(row) or {}).get("moved"):
            raise channel_threads.ThreadInUse("选段已经拿出频道：先放回频道，再调整选段")
        channel, thread = row["channel"], row["id"]
        state = channel_threads.read(conn, thread, initialized=True)
        state.allow_reply()
        previous = _context(row)
        context, excerpt = self._range_selection(
            conn, channel, selection.get("firstMessageId", previous["firstMessageId"]),
            selection.get("lastMessageId", previous["lastMessageId"]),
            selection.get("excludedMessageIds", previous["excludedMessageIds"]),
        )
        changed_title = set_title and title != state.title
        if context != previous or changed_title:
            conn.execute("UPDATE messages SET thread_range = ?, body = ? WHERE id = ?",
                         (json.dumps(context, separators=(",", ":")), excerpt, thread))
            if changed_title:
                state = replace(state, title=title)
            channel_threads.write(conn, channel, thread, state, "context")
        return self.find(conn, channel, thread)

    def remove_range(self, conn, row):
        channel, thread = row["channel"], row["id"]
        if not self.is_range(row):
            raise channel_threads.ThreadInUse("只能撤销从频道选段建立且无人回复的话题")
        state = channel_threads.read(conn, thread, initialized=True)
        state.allow_reply()
        queries = (
            "SELECT 1 FROM messages WHERE channel = ? AND (thread = ? OR reply_to = ?) AND removed = 0 LIMIT 1",
            "SELECT 1 FROM pins WHERE message = ?",
            "SELECT 1 FROM message_reactions WHERE message = ?",
            "SELECT 1 FROM mission_drafts WHERE thread_id = ?",
        )
        if any(conn.execute(sql, params).fetchone() is not None
               for sql, params in zip(queries, ((channel, thread, thread), (thread,), (thread,), (thread,)))):
            raise channel_threads.ThreadInUse("这个话题已有回复、引用、标记或任务草案，不能撤销")
        conn.execute("UPDATE messages SET removed = 1 WHERE id = ?", (thread,))
        channel_threads.write(conn, channel, thread, state, "deleted")

    def voice_receipt(self, channel, actor, thread, reply_to, client):
        with self.database() as conn:
            message = conn.execute("SELECT * FROM messages WHERE channel = ? AND author = ? AND client = ?",
                                   (channel, actor, client)).fetchone() if conn is not None else None
            if message is not None and message["thread"] == thread and message["reply_to"] == reply_to:
                media = json.loads(message["media"] or "{}") if "media" in message.keys() else {}
                if media.get("kind") == "voice" and media.get("clipId"):
                    return {"clipId": media["clipId"]}
            if message is not None:
                raise ValueError("同一条消息的重试内容发生变化")
            if thread is not None:
                if self.find(conn, channel, thread)["thread"] is not None:
                    raise Missing("没有这个话题")
                channel_threads.read(conn, thread).allow_reply()
        return {}

    def thread_summary(self, conn, channel, root, title, *, reader, can_manage=False):
        def actor(row):
            return self.author(row["author"])

        reply_count, opened = conn.execute(
            "SELECT count(*), min(CASE WHEN opened = 1 THEN created END) FROM messages "
            "WHERE channel = ? AND thread = ?", (channel, root["id"])).fetchone()
        # Both lookups use the thread index. Moved channel context predates the root,
        # and old histories without tombstones keep the same visibility they had before migration.
        visible = " AND m.removed = 0" if "removed" in root.keys() else ""
        latest = conn.execute(
            "SELECT last.author, last.body, last.created, preview.author AS preview_author, "
            "preview.body AS preview_body FROM messages last LEFT JOIN messages preview ON preview.sequence = ("
            "  SELECT m.sequence FROM messages m WHERE m.channel = :channel AND m.thread = :thread "
            "  AND m.created >= :created AND m.sequence > :sequence AND m.author GLOB :agent "
            "  AND has_text(m.body)" + visible + " ORDER BY m.created DESC, m.sequence DESC LIMIT 1"
            ") WHERE last.channel = :channel AND last.thread = :thread ORDER BY last.created DESC LIMIT 1",
            {"channel": channel, "thread": root["id"], "created": root["created"], "sequence": root["sequence"],
             "agent": AGENT_AUTHOR + "?*"},
        ).fetchone()
        authors = conn.execute("SELECT DISTINCT author FROM messages WHERE channel = ? AND thread = ? LIMIT 32",
                               (channel, root["id"])).fetchall()
        participants = dict.fromkeys([root["author"], *(row["author"] for row in authors)])
        state = channel_threads.read(conn, root["id"])
        context = _context(root)
        preview = {}
        if latest and latest["preview_author"]:
            text = latest["preview_body"].strip()
            preview["latestAgentReply"] = {"authorId": self.author(latest["preview_author"])["id"],
                                           "text": text[:AGENT_REPLY_PREVIEW_LENGTH],
                                           "truncated": len(text) > AGENT_REPLY_PREVIEW_LENGTH}
        return {"id": root["id"], "channelId": channel, "channelName": title, "channelKind": "channel",
                "title": state.title, "rootText": root["body"], "rootAuthor": actor(root), "state": state.state,
                "createdBy": self.person_id(root["author"]),
                "closedBy": self.person_id(state.closed_by) if state.closed_by else None,
                "closedAt": state.closed_at, "archivedBy": self.person_id(state.archived_by) if state.archived_by else None,
                "archivedAt": state.archived_at, "context": context, "replyCount": reply_count, "createdAt": root["created"],
                "lastActivityAt": latest["created"] if latest else root["created"],
                "lastMessage": ({"author": actor(latest), "excerpt": latest["body"][:140],
                                 "createdAt": latest["created"]} if latest else None),
                "participants": [self.author(person) for person in participants],
                "working": False, "needsYou": False, "openedByReplyAt": opened,
                "suggestedResolved": False, "canManage": can_manage and (reply_count > 0 or context is not None),
                **preview,
                **thread_reads.info(conn, channel, root, reader, archived=bool(state.archived_at))}

    def thread_page(self, titles, *, tab, limit, can_manage, reader_for, cursor="", query="", person=""):
        before = ("9999", "")
        if cursor:
            try:
                stamp, thread_id = cursor.split("/")
                if _before(stamp) != stamp or str(uuid.UUID(thread_id)) != thread_id:
                    raise ValueError
            except (ValueError, OverflowError) as error:
                raise ValueError("话题列表的游标无效") from error
            before = (stamp, thread_id)

        if not titles:
            return {"threads": [], "nextCursor": None}
        with self.database() as conn:
            if conn is None:
                return {"threads": [], "nextCursor": None}
            conn.create_function("casefold", 1, str.casefold, deterministic=True)
            query = query.strip().casefold()
            join, state_filter = channel_threads.list_filter(conn, tab)
            title_match = " OR instr(casefold(coalesce(l.title, '')), ?) > 0" if join else ""
            query_args = (query, query, query) if join else (query, query)
            have_ranges = _has_ranges(conn)
            range_roots = (
                " UNION ALL SELECT m.id, m.created FROM messages m WHERE m.channel = ? AND m.thread_range IS NOT NULL "
                "AND m.removed = 0 AND NOT EXISTS (SELECT 1 FROM messages reply "
                "WHERE reply.channel = m.channel AND reply.thread = m.id)"
            ) if have_ranges else ""

            def candidates():
                for channel in titles:
                    yield from conn.execute(
                        "SELECT r.id, r.channel, t.activity FROM ("
                        "  SELECT thread, max(created) AS activity FROM messages "
                        "  WHERE channel = ? AND thread IS NOT NULL GROUP BY thread" + range_roots +
                        ") t JOIN messages r ON r.id = t.thread AND r.channel = ?" + join +
                        " WHERE r.thread IS NULL AND (t.activity, r.id) < (?, ?) "
                        "AND " + state_filter + " AND (? = '' OR instr(casefold(r.body), ?) > 0" + title_match + ") "
                        "AND (? = '' OR r.author = ? OR EXISTS ("
                        "  SELECT 1 FROM messages m WHERE m.channel = r.channel AND m.thread = r.id AND m.author = ?"
                        ")) ORDER BY t.activity DESC, r.id DESC LIMIT ?",
                        (channel, *((channel,) if have_ranges else ()), channel, *before, *query_args,
                         person, person, person, limit + 1),
                    )

            # Only the selected page needs message bodies, participants and reply counts.
            roots = nlargest(limit + 1, candidates(), key=lambda row: (row["activity"], row["id"]))
            threads = []
            for row in roots[:limit]:
                channel, root = row["channel"], self.find_by_id(conn, row["id"])
                threads.append(self.thread_summary(conn, channel, root, titles[channel],
                                                   reader=reader_for(channel),
                                                   can_manage=can_manage(channel, root["author"])))
            last = roots[limit - 1] if len(roots) > limit else None
            return {"threads": threads, "nextCursor": f"{last['activity']}/{last['id']}" if last else None}

    @staticmethod
    def thread_cursor(conn, channel):
        if not channel_threads.exists(conn):
            return 0
        return conn.execute("SELECT coalesce(max(sequence), 0) FROM thread_lifecycle WHERE channel = ?",
                            (channel,)).fetchone()[0]

    @staticmethod
    def thread_changes(conn, channel, after):
        if not channel_threads.exists(conn):
            return []
        return conn.execute("SELECT sequence, message, change FROM thread_lifecycle "
                            "WHERE channel = ? AND sequence > ? ORDER BY sequence LIMIT 100",
                            (channel, after)).fetchall()

    def mark_thread_read(self, channel, thread, person):
        with self.database(write=True) as conn:
            thread_reads.mark(conn, channel, thread, person)

    def set_thread_follow(self, thread, person, following):
        with self.database(write=True) as conn:
            thread_reads.set_follow(conn, thread, person, following)

    def unread_thread_count(self, readers):
        if not readers:
            return 0
        with self.database() as conn:
            return thread_reads.count(conn, readers)

    def _confirm_rows(self, conn, channel, actor, rows, read):
        # One fact per recipient account, even if several devices retry out of order.
        # Never count the sender or emit recipient identities in the outbound event.
        for row in rows:
            author = row["author"]
            if author == actor or author.startswith(AGENT_AUTHOR):
                continue
            changed = conn.execute(
                "INSERT INTO message_receipts(message, person, was_read) VALUES (?, ?, ?) "
                "ON CONFLICT(message, person) DO UPDATE SET was_read = 1 "
                "WHERE excluded.was_read = 1 AND message_receipts.was_read = 0",
                (row["id"], actor, int(read)),
            ).rowcount
            if changed:
                conn.receipt_authors.setdefault(channel, set()).add(self.person_id(author))

    def confirm_page(self, channel, actor, last_id, *, first_id=None, read=False):
        """Acknowledge just the applied page while the caller holds its membership lock."""
        with self.database(write=True) as conn:
            last = self.find(conn, channel, last_id)
            first = self.find(conn, channel, first_id) if first_id else last
            if (first["thread"] is not None or last["thread"] is not None
                    or first["sequence"] > last["sequence"]):
                raise Missing()
            rows = conn.execute(
                "SELECT id, author FROM messages WHERE channel = ? AND thread IS NULL AND removed = 0 "
                "AND sequence BETWEEN ? AND ? ORDER BY sequence LIMIT 51",
                (channel, first["sequence"], last["sequence"]),
            ).fetchall()
            if len(rows) > 50:
                raise ValueError("invalid page")
            self._confirm_rows(conn, channel, actor, rows, read)
            if read:
                # Existing unread indicators have a high-water mark. It is not
                # delivery evidence for older pages the device has never seen.
                conn.execute(
                    "INSERT INTO read_markers(channel, person, created) VALUES (?, ?, ?) "
                    "ON CONFLICT(channel, person) DO UPDATE SET created = max(created, excluded.created)",
                    (channel, actor, last["created"]),
                )

    def confirm_ids(self, channel, actor, delivered, read, *, peer=None):
        """A native client confirms exact visible rows only. Leave the unread marker alone."""
        ids = delivered | read
        if not ids or not self.path.exists():
            return
        with self.database(write=True) as conn:
            sql = ("SELECT id, author FROM messages WHERE channel = ? AND thread IS NULL AND removed = 0 "
                   "AND (? IS NULL OR author = ?) AND id IN (" + ",".join("?" for _ in ids) + ")")
            rows = conn.execute(sql, (channel, peer, peer, *ids)).fetchall()
            for seen in (False, True):
                subset = (row for row in rows if (row["id"] in read) == seen)
                self._confirm_rows(conn, channel, actor, subset, seen)

    def receipt_counts(self, channel, actor, ids, *, peer=None):
        """Only the original sender may query counts. A DM also pins the other participant."""
        if not ids:
            return {}
        with self.database() as conn:
            if conn is None:
                return {}
            has_receipts = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_receipts'"
            ).fetchone()
            where = (" WHERE m.channel = ? AND m.author = ? AND m.thread IS NULL" + _visible_sql(conn)
                     + " AND m.id IN (" + ",".join("?" for _ in ids) + ")")
            if not has_receipts:
                # Pre-upgrade history has no explicit acknowledgements.
                rows = conn.execute("SELECT m.id, 0, 0 FROM messages m" + where, (channel, actor, *ids))
            else:
                sql = ("SELECT m.id, COUNT(r.person), COALESCE(SUM(r.was_read), 0) FROM messages m "
                       "LEFT JOIN message_receipts r ON r.message = m.id AND r.person != m.author "
                       "AND (? IS NULL OR r.person = ?)" + where + " GROUP BY m.id")
                rows = conn.execute(sql, (peer, peer, channel, actor, *ids))
            return {key: {"delivered": delivered, "read": read} for key, delivered, read in rows}

    def mark_read(self, channel, actor):
        with self.database(write=True) as conn:
            newest = conn.execute("SELECT max(created) FROM messages WHERE channel = ? AND thread IS NULL "
                                  "AND thread_range IS NULL",
                                  (channel,)).fetchone()[0]
            if newest:
                conn.execute(
                    "INSERT INTO read_markers(channel, person, created) VALUES (?, ?, ?) "
                    "ON CONFLICT(channel, person) DO UPDATE SET created = max(created, excluded.created)",
                    (channel, actor, newest))

    @staticmethod
    def muted_channels(conn, actor):
        if conn is None or conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'channel_mutes'"
        ).fetchone() is None:
            return set()
        return {row[0] for row in conn.execute("SELECT channel FROM channel_mutes WHERE person = ?", (actor,))}

    def set_muted(self, channel, actor, muted):
        if not muted:
            with self.database() as conn:
                if channel not in self.muted_channels(conn, actor):
                    return
        with self.database(write=True) as conn:
            if muted:
                conn.execute("INSERT INTO channel_mutes(person, channel) VALUES (?, ?) "
                             "ON CONFLICT(person, channel) DO NOTHING", (actor, channel))
            else:
                conn.execute("DELETE FROM channel_mutes WHERE person = ? AND channel = ?", (actor, channel))

    @staticmethod
    def summary(conn, channel, actor, joined_at):
        if conn is None:
            return None, 0, joined_at
        marker = conn.execute("SELECT created FROM read_markers WHERE channel = ? AND person = ?",
                              (channel, actor)).fetchone()
        read_at = max(joined_at, marker[0]) if marker else joined_at
        ordinary_messages = " AND thread_range IS NULL" if _has_ranges(conn) else ""
        latest = conn.execute(
            f"SELECT * FROM messages WHERE channel = ? AND thread IS NULL{ordinary_messages} "
            "ORDER BY created DESC LIMIT 1",
            (channel,)).fetchone()
        unread = conn.execute(
            f"SELECT count(*) FROM (SELECT sequence FROM messages WHERE channel = ? AND thread IS NULL{ordinary_messages} "
            "AND created > ? AND author != ? LIMIT 100)", (channel, read_at, actor)).fetchone()[0]
        return latest, unread, read_at

    def _pin(self, channel, row, actor, stamp, viewer, *, reactions=None):
        return {"messageId": row["id"], "channelId": channel, "threadId": row["thread"],
                "pinnedByUserId": self.person_id(actor), "pinnedAt": stamp,
                "message": {**self.message(row, viewer, reactions=reactions), "pinned": True}}

    def pins(self, channel, viewer):
        with self.database() as conn:
            if conn is None:
                return []
            rows = conn.execute(
                "SELECT m.*, p.author AS pinned_by, p.created AS pinned_at FROM pins p "
                "JOIN messages m ON m.id = p.message WHERE m.channel = ? ORDER BY p.created DESC", (channel,)).fetchall()
            reactions = self.reactions(conn, [row["id"] for row in rows])
            return [self._pin(channel, row, row["pinned_by"], row["pinned_at"], viewer,
                              reactions=reactions.get(row["id"])) for row in rows]

    def set_pin(self, channel, actor, message_id, pinned):
        with self.database(write=True) as conn:
            row = self.find(conn, channel, message_id)
            if not pinned:
                conn.execute("DELETE FROM pins WHERE message = ?", (message_id,))
                return None
            conn.execute("INSERT OR IGNORE INTO pins(message, author, created) VALUES (?, ?, ?)",
                         (message_id, actor, _stamp(datetime.now(timezone.utc))))
            pin = conn.execute("SELECT author, created FROM pins WHERE message = ?", (message_id,)).fetchone()
            return self._pin(channel, row, pin["author"], pin["created"], actor,
                             reactions=self.reactions(conn, [message_id]).get(message_id))
