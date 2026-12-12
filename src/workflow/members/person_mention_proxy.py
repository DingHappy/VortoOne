"""Workspace-hosted, deterministic replies to explicitly requested shared work progress."""
from __future__ import annotations

import json
import logging
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from src.agents.principal import MEMBER, OWNER, Principal
from src.utils.state_dir import state_dir
from src.workflow.board.store import Board
from src.workflow.members import person_mentions
from src.workflow.members.channel_history import OWNER_KEY, PERSONAL_PROXY_AUTHOR, _parse_stamp
from src.workflow.members.registry import Missing, Refused

SCHEMA = """
CREATE TABLE IF NOT EXISTS person_mention_progress_policies (
    recipient TEXT NOT NULL,
    channel TEXT NOT NULL,
    work_ref TEXT NOT NULL,
    joined_at TEXT NOT NULL,
    revision INTEGER NOT NULL,
    expires_at TEXT,
    PRIMARY KEY(recipient, channel, work_ref)
);
CREATE TABLE IF NOT EXISTS person_mention_progress_attempts (
    request TEXT PRIMARY KEY REFERENCES person_mentions(id) ON DELETE CASCADE,
    sender_joined_at TEXT NOT NULL,
    origin_version TEXT NOT NULL
);
"""

_FRESHNESS = timedelta(days=7)
_ATTEMPT_TTL = timedelta(minutes=5)
_STATUS = {"todo": "待开始", "in_progress": "进行中", "in_review": "评审中", "done": "已完成", "canceled": "已取消"}
_LOG = logging.getLogger(__name__)


def clock():
    return datetime.now(timezone.utc)


def enabled(root):
    return (person_mentions.creation_enabled(root)
            and not (state_dir(root) / "person-mention-proxy.disabled").exists())


def shared_recipient(issue, channel_id):
    """Only canonical message-linked human work is eligible for an explicit work-card query."""
    assignee = issue.get("assignee") or {}
    source = issue.get("source") or {}
    if (assignee.get("type") == "person" and assignee.get("id") and issue.get("channelId") == channel_id
            and source.get("type") == "message" and source.get("channelId") == channel_id
            and issue.get("audience") == {"mode": "people", "userIds": [], "channelId": channel_id}):
        return assignee["id"]
    return None


def _version(*values):
    return sha256(json.dumps(values, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _origin(message):
    return _version(*(message[key] for key in ("id", "channel", "author", "body", "thread", "reply_to", "created")))


def _work_version(issue, source, thread):
    return _version(issue["id"], issue["number"], issue["status"], issue["title"], issue["assignee"],
                    issue["updatedAt"], thread, _origin(source))


def _in_window(stamp, now, window):
    try:
        age = now - _parse_stamp(stamp)
    except (TypeError, ValueError):
        return False
    return timedelta() <= age <= window


def _read_policy(conn, recipient, channel, work_ref):
    if conn is None or conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='person_mention_progress_policies'"
    ).fetchone() is None:
        return None
    return conn.execute("SELECT * FROM person_mention_progress_policies WHERE recipient=? AND channel=? AND work_ref=?",
                        (recipient, channel, work_ref)).fetchone()


def _active(policy, joined, now):
    return bool(policy and policy["joined_at"] == joined and policy["expires_at"]
                and _parse_stamp(policy["expires_at"]) > now)


def _can_proxy(access):
    return {"post", "talk_to_agents"} <= access.permissions


class ProgressProxy:
    def __init__(self, channels):
        self.channels = channels
        self.history = channels.history
        self.registry = channels.registry
        self.board = Board(self.registry.root)

    def _principal(self, key):
        return Principal(OWNER if key == OWNER_KEY else MEMBER, self.history.person_id(key))

    def _topic(self, conn, channel, source):
        if source["thread"] is not None:
            return source["thread"]
        if self.history.is_range(source) or self.history.has_thread_replies(conn, channel, source["id"]):
            return source["id"]
        return None

    def policy(self, actor, channel_id, work_ref, *, allow=None, expected=None, days=7):
        with self.registry._locked_state() as state:
            channel, access = self.channels._find(state, actor, channel_id, archived=False, joined=True)
            if not self.board.path.is_file():
                raise Missing("没有这条共享工作")
            work = (self.board.locked_issues({work_ref}) if allow is not None
                    else nullcontext({work_ref: self.board.read_issue(work_ref)}))
            with work as issues, self.history.database(write=allow is not None) as conn:
                issue = issues.get(work_ref)
                if not issue or shared_recipient(issue, channel_id) != actor.id:
                    raise Missing("没有这条共享工作")
                if person_mentions.work_source(self.history, conn, issue, channel_id) is None:
                    raise Missing("没有这条共享工作")
                key = self.channels._actor_key(actor)
                joined = channel["joined"][key]
                prior = _read_policy(conn, key, channel_id, work_ref)
                revision = prior["revision"] if prior else 0
                now = clock()
                if allow is not None:
                    if allow and not enabled(self.registry.root):
                        raise person_mentions.MentionsDisabled("工作区已暂停个人助理代答")
                    if allow and not _can_proxy(access):
                        raise Refused("你在此频道没有授权助理代答的权限")
                    if expected != revision:
                        raise person_mentions.MentionConflict("代答授权已变化，请刷新后重试")
                    expiry = (now + timedelta(days=days)).isoformat() if allow else None
                    conn.execute(
                        "INSERT INTO person_mention_progress_policies VALUES (?,?,?,?,?,?) "
                        "ON CONFLICT(recipient,channel,work_ref) DO UPDATE SET joined_at=excluded.joined_at, "
                        "revision=excluded.revision,expires_at=excluded.expires_at",
                        (key, channel_id, work_ref, joined, revision + 1, expiry),
                    )
                    return {"enabled": allow, "granted": allow, "revision": revision + 1, "expiresAt": expiry}
                granted = _active(prior, joined, now)
                active = granted and _can_proxy(access) and enabled(self.registry.root)
                return {"enabled": active, "granted": granted, "revision": revision,
                        "expiresAt": prior["expires_at"] if granted else None}

    def request(self, actor, channel_id, work_ref, person_id, client):
        intent = {"personId": person_id, "kind": "progress", "workRef": work_ref}
        with self.registry._locked_state() as state:
            channel, sender_access = self.channels._find(state, actor, channel_id, archived=False, joined=True,
                                                          permission="post")
            author = self.channels._actor_key(actor)
            key = self.channels._person_key(person_id)
            with self.history.database() as conn:
                if conn is not None:
                    previous = conn.execute("SELECT * FROM messages WHERE channel=? AND author=? AND client=?",
                                            (channel_id, author, client)).fetchone()
                    if previous is not None:
                        previous = self.history.find(conn, channel_id, previous["id"])
                        return self._receipt(conn, previous, author, key, intent)
            if not person_mentions.creation_enabled(self.registry.root):
                raise person_mentions.MentionsDisabled("工作区已暂停进度查询")
            if key == author or key not in channel["joined"] or not self.board.path.is_file():
                raise Missing("没有这条共享工作或收件人已变化")
            with self.board.locked_issues({work_ref}) as issues, self.history.database(write=True) as conn:
                conn.execute("BEGIN IMMEDIATE")
                issue = issues.get(work_ref)
                if not issue or shared_recipient(issue, channel_id) != person_id:
                    raise Missing("没有这条共享工作或收件人已变化")
                source = person_mentions.work_source(self.history, conn, issue, channel_id)
                if source is None:
                    raise Missing("没有这条共享工作")
                recipient = self._principal(key)
                _, recipient_access = self.channels._find(state, recipient, channel_id, archived=False, joined=True)
                thread = self._topic(conn, channel_id, source)
                policy = _read_policy(conn, key, channel_id, work_ref)
                now = clock()
                grant = (policy["revision"] if _active(policy, channel["joined"][key], now)
                         and enabled(self.registry.root) and _can_proxy(sender_access) and _can_proxy(recipient_access)
                         and issue["status"] in _STATUS and _in_window(issue["updatedAt"], now, _FRESHNESS) else None)
                from src.workflow.members.profile_preferences import PREFERENCES_LOCK, profile_preferences
                with PREFERENCES_LOCK:
                    handle = profile_preferences(self.registry.root).get(person_id, {}).get("handle", key)
                message, created = self.history.append_in(
                    conn, channel_id, author, f"@{handle} 请提供关联工作的当前进度。", client, thread, None, False,
                    mention_meta={"progressQuery": {"workRef": work_ref, "source": self._source(channel_id, source)}},
                )
                self.channels.person_mentions.record(conn, state, channel, author, message, created, intent, issue,
                                                      trusted_progress=True)
                original = self.history.find(conn, channel_id, message["id"])
                _, request_id = self._receipt(conn, original, author, key, intent)
                conn.execute("UPDATE person_mentions SET policy_version=?,source_version=? WHERE id=?",
                             (grant, _work_version(issue, source, thread), request_id))
                conn.execute("INSERT INTO person_mention_progress_attempts VALUES (?,?,?)",
                             (request_id, channel["joined"][author], _origin(original)))
        self.channels._notify_post_mentions(channel, author, message["body"], {key}, human=False)
        return message, request_id

    def _receipt(self, conn, previous, author, key, intent):
        if not person_mentions.exists(conn):
            raise person_mentions.MentionConflict("同一条消息的请求内容发生变化")
        payload = conn.execute("SELECT intent FROM person_mention_posts WHERE message=?", (previous["id"],)).fetchone()
        if payload is None or payload["intent"] != person_mentions.intent_json(intent):
            raise person_mentions.MentionConflict("同一条消息的请求内容发生变化")
        row = conn.execute("SELECT id FROM person_mentions WHERE message=? AND recipient=? AND kind='progress'",
                           (previous["id"], key)).fetchone()
        return self.history.message(previous, author), row["id"] if row else None

    @staticmethod
    def _source(channel_id, source):
        return {"channelId": channel_id, "messageId": source["id"],
                **({"threadId": source["thread"]} if source["thread"] else {})}

    def publish(self, actor, channel_id, request_id):
        if request_id is None:
            return None
        with self.registry._locked_state() as state:
            channel, sender_access = self.channels._find(state, actor, channel_id, archived=False, joined=True)
            author = self.channels._actor_key(actor)
            with self.history.database() as conn:
                row = self._row(conn, channel_id, request_id)
                if row is None:
                    return None
                try:
                    original = self.history.find(conn, channel_id, row["message"])
                except Missing:
                    return None
                if original["author"] != author:
                    return None
                if row["proxy_reply"]:
                    return self.history.message(self.history.find(conn, channel_id, row["proxy_reply"]), None)
                if row["policy_version"] is None:
                    return None
            work_ref = row["work_ref"]
            if not self.board.path.is_file():
                return None
            with self.board.locked_issues({work_ref}) as issues, self.history.database(write=True) as conn:
                conn.execute("BEGIN IMMEDIATE")
                row = self._row(conn, channel_id, request_id)
                attempt = conn.execute("SELECT * FROM person_mention_progress_attempts WHERE request=?",
                                       (request_id,)).fetchone()
                issue = issues.get(work_ref)
                try:
                    source, recipient = self._authorize(conn, state, channel, sender_access, author, row, attempt, issue)
                except (Missing, Refused):
                    conn.execute("UPDATE person_mentions SET policy_version=NULL WHERE id=?", (request_id,))
                    _LOG.info("Personal assistant progress reply kept for manual follow-up")
                    return None
                stage = _STATUS[issue["status"]]
                recorded = issue["updatedAt"]
                name = self.channels.owner_name if recipient.is_owner else state["members"][recipient.id]["name"]
                text = f"共享工作 #{issue['number']} 的记录状态为「{stage}」。记录时间：{recorded}"
                reply, _ = self.history.append_in(
                    conn, channel_id, PERSONAL_PROXY_AUTHOR + row["recipient"], text, f"progress:{request_id}",
                    row["thread"], row["message"], False, mention_meta={"personalProxy": {
                        "onBehalfOfUserId": recipient.id, "onBehalfOfName": name, "workRef": work_ref,
                        "recordedAt": recorded, "source": self._source(channel_id, source),
                    }},
                )
                conn.execute("UPDATE person_mentions SET proxy_reply=?,state='answered',revision=revision+1 WHERE id=?",
                             (reply["id"], request_id))
        self.channels._notify_post_mentions(channel, author, "", {row["recipient"]}, human=False)
        _LOG.info("Personal assistant published a shared progress reply")
        reply.pop("clientId", None)
        return reply

    @staticmethod
    def _row(conn, channel_id, request_id):
        return conn.execute("SELECT * FROM person_mentions WHERE id=? AND channel=? AND kind='progress'",
                            (request_id, channel_id)).fetchone() if person_mentions.exists(conn) else None

    def _authorize(self, conn, state, channel, sender_access, author, row, attempt, issue):
        channel_id = channel["id"]
        recipient = self._principal(row["recipient"])
        original, _, access = self.channels.person_mentions._visible(conn, state, recipient, row)
        source = person_mentions.work_source(self.history, conn, issue, channel_id, row["thread"])
        now = clock()
        policy = _read_policy(conn, row["recipient"], channel_id, row["work_ref"])
        if (not enabled(self.registry.root) or not _can_proxy(sender_access) or not _can_proxy(access)
                or row["state"] != "pending" or row["revision"] != 1 or row["proxy_reply"] or row["human_reply"]
                or row["snoozed_until"] or original["author"] != author or not attempt
                or attempt["sender_joined_at"] != channel["joined"].get(author)
                or attempt["origin_version"] != _origin(original) or not _in_window(row["created"], now, _ATTEMPT_TTL)
                or not _active(policy, row["joined_at"], now) or policy["revision"] != row["policy_version"]
                or source is None or shared_recipient(issue, channel_id) != recipient.id
                or issue["status"] not in _STATUS or not _in_window(issue["updatedAt"], now, _FRESHNESS)
                or self._topic(conn, channel_id, source) != row["thread"]
                or row["source_version"] != _work_version(issue, source, row["thread"])):
            raise Refused("代答条件已变化")
        return source, recipient
