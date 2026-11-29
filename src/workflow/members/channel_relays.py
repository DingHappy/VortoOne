"""Durable continuation decisions, scoped to a channel task and its original actor."""
from __future__ import annotations

import json
import re
from contextlib import contextmanager
from hashlib import sha256

from src.workflow.members.mission_drafts import _has_table
from src.workflow.members.registry import Missing, Refused
from src.workflow.tasks.tasks import TASK_STATE_LOCK, TaskLedger

_TASK = re.compile(r"task-[0-9a-f]{32}-continuation\Z")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS channel_continuations (
    source_task TEXT PRIMARY KEY,
    next_task TEXT NOT NULL UNIQUE,
    channel_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    actor_kind TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    owner_identity TEXT NOT NULL,
    enabled_since TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    stage TEXT NOT NULL CHECK (stage IN ('deciding', 'queued', 'done', 'stopped')),
    next_handle TEXT,
    instruction TEXT
)
"""


def relay_task(task_id: str) -> bool:
    return bool(_TASK.fullmatch(task_id))


def request_hash(request: str) -> str:
    return sha256(request.encode()).hexdigest()


class ChannelRelays:
    def __init__(self, channels):
        self.channels = channels
        self.history = channels.history

    @contextmanager
    def _write(self):
        with self.channels.registry._locked_state(), self.history.database(write=True) as conn:
            conn.execute(_SCHEMA)
            yield conn

    @staticmethod
    def _find(conn, value, *, by_next=False):
        if not _has_table(conn, "channel_continuations"):
            return None
        column = "next_task" if by_next else "source_task"
        row = conn.execute(f"SELECT * FROM channel_continuations WHERE {column} = ?", (value,)).fetchone()
        return dict(row) if row is not None else None

    def get(self, task_id, *, by_next=False):
        with self.history.database() as conn:
            return self._find(conn, task_id, by_next=by_next)

    def reserve(self, task_id, source, actor, identity, since, request):
        key = sha256(task_id.encode()).hexdigest()[:32]
        with self._write() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO channel_continuations (source_task, next_task, channel_id, message_id, "
                "thread_id, actor_kind, actor_id, owner_identity, enabled_since, request_hash, stage) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'deciding')",
                (task_id, f"task-{key}-continuation", source["id"], source["message"], source["thread"],
                 actor.kind, actor.id, json.dumps(identity, sort_keys=True), since, request_hash(request)),
            )
            return self._find(conn, task_id)

    def decide(self, task_id, handle, instruction):
        with self._write() as conn:
            conn.execute(
                "UPDATE channel_continuations SET stage = ?, next_handle = ?, instruction = ? "
                "WHERE source_task = ? AND stage = 'deciding'",
                ("queued" if handle else "stopped", handle, instruction, task_id),
            )
            return self._find(conn, task_id)

    def finish(self, task_id, *, done):
        with self._write() as conn:
            conn.execute("UPDATE channel_continuations SET stage = ? WHERE source_task = ? AND stage = 'queued'",
                         ("done" if done else "stopped", task_id))

    def pending(self):
        with self.history.database() as conn:
            if not _has_table(conn, "channel_continuations"):
                return []
            return [dict(row) for row in conn.execute(
                "SELECT * FROM channel_continuations WHERE stage IN ('deciding', 'queued') ORDER BY rowid")]

    def launch(self, row, actor, source, start):
        """Recheck the original context and enqueue one task for this continuation."""
        with TASK_STATE_LOCK:
            if self.get(row["source_task"]) != row or row["stage"] != "queued":
                return
            if TaskLedger(self.channels.registry.root).load(row["next_task"]) is not None:
                return
            since, request, joined = self.context(actor, source)
            if (since != row["enabled_since"] or request_hash(request) != row["request_hash"]
                    or row["next_handle"] not in joined):
                raise Refused("自动接续设置或频道成员已变化")
            start()

    def context(self, actor, source):
        from src.agents import identity_groups as rules
        from src.workflow.members import channel_threads

        registry = self.channels.registry
        state = registry.snapshot()
        owner, held = registry._actor(state, actor)
        if not rules.has("roles.dispatch", held, registry._posts(state), owner=owner):
            raise Refused("没有分派频道任务的权限")
        channel, access = self.channels._find(state, actor, source["id"], archived=False, joined=True, permission="post")
        since = channel.get("auto_continue_since") if channel.get("auto_continue") else None
        if not since or "talk_to_agents" not in access.permissions:
            raise Refused("频道未启用自动接续，或发起权限已变化")
        with self.history.database() as conn:
            message = self.history.find(conn, source["id"], source["message"])
            thread = message["thread"] or message["id"]
            channel_threads.read(conn, thread).allow_reply()
            if thread != source["thread"]:
                raise Missing("原话题已变化")
            if message["author"] != self.channels._actor_key(actor):
                raise Refused("原消息的发起人已变化")
            if message["created"] < since:
                raise Refused("此任务发起时频道尚未启用自动接续")
            return since, message["body"], set(channel.get("agents") or {})


def check_task_access(root, task, member) -> None:
    from src.agents.principal import Principal
    from src.workflow.home_identity import ensure_home_identity
    from src.workflow.members.channels import TeamChannels
    from src.workflow.staff.initiators import level_on

    store = ChannelRelays(TeamChannels(root, ""))
    row = store.get(task.id, by_next=True)
    if not row or row["stage"] != "queued" or member["id"] != row["next_handle"]:
        raise Refused("频道自动接续已停止")
    actor = Principal(row["actor_kind"], row["actor_id"], root)
    if actor.is_owner and json.loads(row["owner_identity"]) != ensure_home_identity(root):
        raise Refused("发起接续的所有者已变化")
    info = {"id": row["channel_id"], "message": row["message_id"], "thread": row["thread_id"]}
    since, request, joined = store.context(actor, info)
    if (task.collaboration["dispatch"]["channel"] != info or since != row["enabled_since"]
            or request_hash(request) != row["request_hash"]
            or member["id"] not in joined or (actor.is_member and level_on(root, member["id"], actor) == "none")):
        raise Refused("频道自动接续的原话题或权限已变化")
