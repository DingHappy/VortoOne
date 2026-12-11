"""Stable recipients and personal follow-up state for team-channel messages."""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone

from src.agents.principal import MEMBER, OWNER, Principal
from src.utils.state_dir import state_dir
from src.workflow.board.channel_tasks import message_channel
from src.workflow.members import channel_threads
from src.workflow.members.profile_preferences import PREFERENCES_LOCK, profile_preferences
from src.workflow.members.registry import MemberRegistry, Missing, Refused

EVERYONE_WORDS = ("everyone", "todos", "tous", "alle", "tutti", "iedereen", "全員", "모두", "所有人", "semua",
                  "herkes", "wszyscy", "все")
MENTION_EVERYONE = "chat.mention_everyone"
_PENDING = frozenset({"pending", "accepted"})
_TRANSITIONS = {
    "info": {"follow_up": "pending"},
    "pending": {"resolve": "resolved"},
    "accepted": {"resolve": "resolved"},
    "declined": {"reopen": "pending"},
    "resolved": {"reopen": "pending"},
    "answered": {"reopen": "pending", "resolve": "resolved"},
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS person_mention_cutover (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    sequence INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS person_mention_posts (
    message TEXT PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    intent TEXT NOT NULL,
    group_allowed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS person_mentions (
    id TEXT PRIMARY KEY,
    channel TEXT NOT NULL,
    message TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    recipient TEXT NOT NULL,
    joined_at TEXT NOT NULL,
    created TEXT NOT NULL,
    thread TEXT,
    work_ref TEXT,
    kind TEXT NOT NULL CHECK(kind IN ('mention', 'help', 'decision', 'progress')),
    state TEXT NOT NULL CHECK(state IN ('info', 'pending', 'accepted', 'declined', 'resolved', 'answered')),
    revision INTEGER NOT NULL DEFAULT 1,
    read_at TEXT,
    done_at TEXT,
    snoozed_until TEXT,
    human_reply TEXT,
    proxy_reply TEXT,
    policy_version INTEGER,
    source_version TEXT,
    UNIQUE(channel, message, recipient)
);
CREATE INDEX IF NOT EXISTS person_mentions_inbox ON person_mentions(recipient, state, created DESC);
CREATE TABLE IF NOT EXISTS person_mention_actions (
    request TEXT NOT NULL REFERENCES person_mentions(id) ON DELETE CASCADE,
    client TEXT NOT NULL,
    action TEXT NOT NULL,
    expected INTEGER NOT NULL,
    receipt TEXT NOT NULL,
    PRIMARY KEY(request, client)
);
"""


class MentionConflict(ValueError):
    """The action used a stale revision or a conflicting retry key."""


class MentionsDisabled(ValueError):
    """This workspace has paused creation of explicit requests."""


def creation_enabled(root: str) -> bool:
    return not (state_dir(root) / "person-mentions.disabled").exists()


def token(*words: str) -> re.Pattern[str]:
    alternatives = "|".join(re.escape(word) for word in words)
    return re.compile(r"(?<![\w.@\-])@(?:" + alternatives + r")(?![\w\-]|\.[\w.\-])", re.IGNORECASE)


GROUP_TOKEN = token(*EVERYONE_WORDS)


def clock() -> datetime:
    return datetime.now(timezone.utc)


def exists(conn) -> bool:
    return conn is not None and conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='person_mentions'"
    ).fetchone() is not None


def cutover(conn) -> int | None:
    if not exists(conn):
        return None
    row = conn.execute("SELECT sequence FROM person_mention_cutover WHERE singleton=1").fetchone()
    return row[0] if row else None


def cancel_proxy(conn, channel: str, *, thread: str | None = None):
    sql = "UPDATE person_mentions SET policy_version=NULL WHERE channel=? AND proxy_reply IS NULL"
    if thread is None:
        conn.execute(sql, (channel,))
    else:
        conn.execute(sql + " AND (thread=? OR message=?)", (channel, thread, thread))


def relocate_sources(conn, channel):
    conn.execute(
        "UPDATE person_mentions SET thread=(SELECT thread FROM messages WHERE messages.id=person_mentions.message),"
        " revision=revision+1,policy_version=NULL WHERE channel=?"
        " AND thread IS NOT (SELECT thread FROM messages WHERE messages.id=person_mentions.message)",
        (channel,),
    )


def intent_json(request: dict | None) -> str:
    return json.dumps(request, sort_keys=True, separators=(",", ":")) if request else ""


def work_source(history, conn, issue, channel_id, thread_id=None):
    """Require the canonical channel audience and an extant source in the specified scope."""
    if (not issue or message_channel(issue) != channel_id or issue.get("channelId") != channel_id
            or issue.get("audience") != {"mode": "people", "userIds": [], "channelId": channel_id}):
        return None
    try:
        source = history.find(conn, channel_id, issue["source"]["messageId"])
        topic = source["thread"] or source["id"]
        if thread_id and topic != thread_id:
            return None
        if source["thread"] and history.find(conn, channel_id, topic)["thread"] is not None:
            return None
        if channel_threads.read(conn, topic).archived_at:
            return None
        return source
    except (KeyError, Missing):
        return None


def _actions(row):
    actions = dict(_TRANSITIONS[row["state"]])
    if row["kind"] == "help" and row["state"] == "pending":
        actions.update(accept="accepted", decline="declined")
    return actions


def projection(row, *, can_reply=True):
    source = {"channelId": row["channel"], "messageId": row["message"]}
    if row["thread"]:
        source["threadId"] = row["thread"]
    if row["work_ref"]:
        source["workRef"] = row["work_ref"]
    return {"id": row["id"], "kind": row["kind"], "state": row["state"], "revision": row["revision"],
            "allowedActions": [*_actions(row), *(["reply"] if can_reply else [])], "source": source,
            **({"humanReplyId": row["human_reply"]} if row["human_reply"] else {}),
            **({"proxyReplyId": row["proxy_reply"]} if row["proxy_reply"] else {})}


class PersonMentions:
    def __init__(self, channels):
        self.channels = channels
        self.history = channels.history
        self.registry = channels.registry

    def _recipients(self, state, channel, author, body):
        with PREFERENCES_LOCK:
            profiles = profile_preferences(self.registry.root)
        recipients = {}
        for key, joined_at in channel["joined"].items():
            if key == author:
                continue
            person = self.history.person_id(key)
            who = Principal(OWNER if key == "owner" else MEMBER, person)
            handle = profiles.get(person, {}).get("handle", key)
            if token(handle).search(body) and self.channels._access(state, who, channel).joined:
                recipients[key] = joined_at
        return recipients

    def record(self, conn, state, channel, author, message, created, request=None, issue=None, *, group_allowed=False,
               trusted_progress=False, mention_text=None):
        fingerprint = intent_json(request)
        if not created:
            prior = conn.execute("SELECT intent FROM person_mention_posts WHERE message=?", (message["id"],)).fetchone()
            if fingerprint != (prior["intent"] if prior else ""):
                raise MentionConflict("同一条消息的请求内容发生变化")
            return set()
        conn.execute("INSERT OR IGNORE INTO person_mention_cutover VALUES (1, ?)", (message["sequence"] - 1,))
        conn.execute("INSERT INTO person_mention_posts(message,intent,group_allowed) VALUES (?,?,?)",
                     (message["id"], fingerprint, int(group_allowed)))
        body = message["body"] if mention_text is None else mention_text
        recipients = self._recipients(state, channel, author, body) if "@" in body else {}
        thread = message["threadId"]
        if request:
            if not creation_enabled(self.registry.root):
                raise MentionsDisabled("工作区已暂停新建请求")
            target = self.channels._person_key(request["personId"])
            allowed = {"progress"} if trusted_progress else {"help", "decision"}
            if request["kind"] not in allowed:
                raise ValueError("这里不能创建这种请求")
            if (request["personId"] != self.history.person_id(target)
                    or target not in recipients or GROUP_TOKEN.search(body)):
                raise ValueError("请重新选择一个在频道内、且在正文提及的成员")
            if request.get("workRef") and not work_source(self.history, conn, issue, channel["id"], thread):
                raise ValueError("请选择此处可见的共享工作")
        else:
            target = None
        for recipient, joined_at in recipients.items():
            intent = request if recipient == target else None
            conn.execute(
                "INSERT INTO person_mentions(id,channel,message,recipient,joined_at,created,thread,work_ref,kind,state)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (str(uuid.uuid4()), channel["id"], message["id"], recipient, joined_at, message["createdAt"],
                 thread, intent.get("workRef") if intent else None, intent["kind"] if intent else "mention",
                 "pending" if intent else "info"),
            )
        return set(recipients)

    def _visible(self, conn, state, actor, row):
        try:
            channel, access = self.channels._find(state, actor, row["channel"], archived=False, joined=True)
            if channel["joined"].get(row["recipient"]) != row["joined_at"]:
                raise Missing("没有这条请求")
            message = self.history.find(conn, row["channel"], row["message"])
            if row["thread"] and self.history.find(conn, row["channel"], row["thread"])["thread"] is not None:
                raise Missing("没有这条请求")
            if message["thread"] != row["thread"] or channel_threads.read(
                    conn, row["thread"] or row["message"]).archived_at:
                raise Missing("没有这条请求")
            return message, channel, access
        except Refused as error:
            raise Missing("没有这条请求") from error

    def load(self, conn, state, actor, request_id):
        key = self.channels._actor_key(actor)
        row = conn.execute("SELECT * FROM person_mentions WHERE id=? AND recipient=?", (request_id, key)).fetchone() \
            if exists(conn) else None
        if row is None:
            raise Missing("没有这条请求")
        message, channel, access = self._visible(conn, state, actor, row)
        return row, message, channel, access

    def snapshot(self, actor, since, limit):
        key = self.channels._actor_key(actor)
        with self.registry._locked_state() as state, self.history.database() as conn:
            MemberRegistry._actor(state, actor)
            cutoff = cutover(conn)
            if cutoff is None:
                return cutoff, []
            rows = conn.execute(
                "SELECT * FROM person_mentions WHERE recipient=? "
                "AND (state IN ('pending','accepted') OR created>=? OR done_at>=?) ORDER BY created DESC, id",
                (key, since, since),
            )
            result, recent = [], 0
            for row in rows:
                waiting = row["state"] in _PENDING
                if not waiting and recent >= limit:
                    continue
                try:
                    message, channel, access = self._visible(conn, state, actor, row)
                except Missing:
                    continue
                recent += not waiting
                read = row["read_at"]
                if row["state"] == "info" and not read and row["thread"] is None:
                    marker = conn.execute("SELECT created FROM read_markers WHERE channel=? AND person=?",
                                          (row["channel"], key)).fetchone()
                    if marker and marker[0] >= message["created"]:
                        read = message["created"]
                result.append((projection(row, can_reply="post" in access.permissions),
                               self.history.author(message["author"]), message["body"], channel["title"],
                               row["created"], read, row["done_at"], row["snoozed_until"], waiting))
            return cutoff, result

    def detail(self, actor, request_id):
        from src.workflow.board.store import Board, BoardError
        from src.workflow.members import channel_consensus

        with self.registry._locked_state() as state, self.history.database() as conn:
            row, message, _, access = self.load(conn, state, actor, request_id)
            references = []
            parent = message
            for _ in range(3):
                link = parent["reply_to"] or parent["thread"]
                if not link:
                    break
                try:
                    source = self.history.find(conn, row["channel"], link)
                    if channel_threads.read(conn, source["thread"] or source["id"]).archived_at:
                        break
                    if source["thread"]:
                        self.history.find(conn, row["channel"], source["thread"])
                except Missing:
                    break
                if source["sequence"] >= parent["sequence"]:
                    break
                references.append(self._source(source))
                parent = source
            request = projection(row, can_reply="post" in access.permissions)
            topic = row["thread"]
            if topic is None and self.history.has_thread_replies(conn, row["channel"], row["message"]):
                topic = row["message"]
            agreements = channel_consensus.evidence(conn, row["channel"], topic) if topic is not None else []
            can_draft = ("post" in access.permissions and
                         not (state_dir(self.registry.root) / "person-mention-drafts.disabled").exists())
            detail = {"request": request, "message": self._source(message), "references": references[::-1],
                      "agreements": agreements, "canDraft": can_draft}
            if row["work_ref"]:
                try:
                    issue = Board(self.registry.root).read_issue(row["work_ref"])
                except (BoardError, OSError, json.JSONDecodeError):
                    detail["workUnavailable"] = True
                    issue = None
                source = work_source(self.history, conn, issue, row["channel"], row["thread"])
                if source is None:
                    request["source"].pop("workRef", None)
                else:
                    detail["work"] = {
                        **{field: issue[field] for field in ("id", "number", "title", "status", "updatedAt")},
                        **({"assignee": issue["assignee"]} if issue["assignee"] else {}),
                        "source": {"channelId": row["channel"], "messageId": source["id"],
                                   **({"threadId": source["thread"]} if source["thread"] else {})},
                    }
            return detail

    def _source(self, row):
        return {"id": row["id"], "body": row["body"], "author": self.history.author(row["author"]),
                "createdAt": row["created"], "threadId": row["thread"]}

    def action(self, actor, request_id, action, expected, client):
        with self.registry._locked_state() as state, self.history.database(write=True) as conn:
            row, _, _, access = self.load(conn, state, actor, request_id)
            prior = conn.execute("SELECT action,expected,receipt FROM person_mention_actions WHERE request=? AND client=?",
                                 (request_id, client)).fetchone()
            if prior is not None:
                if (prior["action"], prior["expected"]) != (action, expected):
                    raise MentionConflict("同一操作的重试内容发生变化")
                return json.loads(prior["receipt"])
            if row["revision"] != expected or action not in _actions(row):
                raise MentionConflict("请求状态已变化，请刷新后重试")
            target = _actions(row)[action]
            closed = clock().isoformat() if target in {"declined", "resolved"} else None
            conn.execute("UPDATE person_mentions SET state=?, revision=revision+1, done_at=?, snoozed_until=NULL "
                         "WHERE id=?", (target, closed, request_id))
            updated, _, _, _ = self.load(conn, state, actor, request_id)
            receipt = projection(updated, can_reply="post" in access.permissions)
            conn.execute("INSERT INTO person_mention_actions VALUES (?,?,?,?,?)",
                         (request_id, client, action, expected, json.dumps(receipt)))
        self._notify(actor.id)
        return receipt

    def _notify(self, person_id):
        from src.workflow.members import inbox_events
        inbox_events.notify_member(self.registry.root, person_id)

    def status(self, actor, changes, *, field, state=None):
        from contextlib import nullcontext
        scope = self.registry._locked_state() if state is None else nullcontext(state)
        applied = {}
        with scope as current, self.history.database(write=True) as conn:
            for item in changes:
                try:
                    row, _, _, access = self.load(conn, current, actor, item["request"]["id"])
                except Missing:
                    continue
                if field == "read":
                    conn.execute("UPDATE person_mentions SET read_at=? WHERE id=?", (item["readAt"], row["id"]))
                elif field == "snooze":
                    conn.execute("UPDATE person_mentions SET snoozed_until=?,revision=revision+1 WHERE id=?",
                                 (item["snoozedUntil"], row["id"]))
                elif row["state"] not in _PENDING:
                    conn.execute("UPDATE person_mentions SET done_at=?,read_at=coalesce(read_at,?) WHERE id=?",
                                 (item["doneAt"], item["readAt"], row["id"]))
                else:
                    continue
                fresh = conn.execute("SELECT * FROM person_mentions WHERE id=?", (row["id"],)).fetchone()
                applied[item["id"]] = {**item, "request": projection(fresh, can_reply="post" in access.permissions),
                                       "waiting": fresh["state"] in _PENDING, "readAt": fresh["read_at"],
                                       "doneAt": fresh["done_at"], "snoozedUntil": fresh["snoozed_until"]}
        return applied

    def human_reply(self, conn, state, actor, message, reply_to):
        if not reply_to:
            return
        key = self.channels._actor_key(actor)
        channel = message["channelId"]
        thread = message["threadId"]
        rows = conn.execute(
            "SELECT * FROM person_mentions WHERE recipient=? AND channel=? AND message=? AND human_reply IS NULL",
            (key, channel, reply_to),
        ).fetchall()
        for row in rows:
            if thread != row["thread"] and not (row["thread"] is None and thread == reply_to):
                continue
            try:
                self._visible(conn, state, actor, row)
            except Missing:
                continue
            conn.execute("UPDATE person_mentions SET human_reply=?, revision=revision+1 WHERE id=?",
                         (message["id"], row["id"]))
            return True
        return False
