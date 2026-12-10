"""agent 叫 agent 的记录与刹车（ADR-038 第 4 步）。

一轮 = 同一话题里一个 agent 因为另一个 agent 的消息被叫起来。按话题数「最后一次有人说话之后」叫了几次；
框架以所有者名义代发的消息（比如交付后请测试）不算有人说话，单独记下来以便排除。
到了上限就暂停：这一段只提醒一次（按最后一次有人说话的时间区分）。
单独一个文件：旧版本不认识它，回滚不影响频道消息。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Iterable, Set

from src.workflow.members.spec_cards import CardFile


def _now() -> str:
    """和频道消息的 createdAt 同一种写法（到微秒），才能和「最后一次有人说话」直接比先后。"""
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_calls (
    id TEXT PRIMARY KEY,
    channel TEXT NOT NULL,
    thread TEXT NOT NULL,
    caller TEXT NOT NULL,
    callee TEXT NOT NULL,
    message TEXT NOT NULL,
    initiator TEXT,
    created TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS agent_calls_topic ON agent_calls(channel, thread, created);
CREATE TABLE IF NOT EXISTS framework_posts (
    message TEXT PRIMARY KEY,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pauses (
    channel TEXT NOT NULL,
    thread TEXT NOT NULL,
    since TEXT NOT NULL,
    created TEXT NOT NULL,
    PRIMARY KEY(channel, thread, since)
);
"""


class AgentRelays(CardFile):
    FILE = "agent-relays.sqlite3"
    SCHEMA = _SCHEMA
    LABEL = "agent 接力记录"

    def rounds_since(self, channel: str, thread: str, since: str) -> int:
        with self.database(write=True) as conn:
            assert conn is not None
            return int(conn.execute("SELECT COUNT(*) FROM agent_calls WHERE channel = ? AND thread = ? AND created > ?",
                                    (channel, thread, since)).fetchone()[0])

    def record(self, channel: str, thread: str, caller: str, callees: Iterable[str], message: str,
               initiator: str | None) -> None:
        with self.database(write=True) as conn:
            assert conn is not None
            for callee in callees:
                conn.execute("INSERT INTO agent_calls(id, channel, thread, caller, callee, message, initiator, created)"
                             " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                             ("acl_" + uuid.uuid4().hex, channel, thread, caller, callee, message, initiator, _now()))

    def mark_framework(self, message: str) -> None:
        with self.database(write=True) as conn:
            assert conn is not None
            conn.execute("INSERT OR IGNORE INTO framework_posts(message, created) VALUES (?, ?)", (message, _now()))

    def framework_posts(self, messages: Iterable[str]) -> Set[str]:
        ids = [str(item) for item in messages]
        if not ids:
            return set()
        with self.database(write=True) as conn:
            assert conn is not None
            marks = ",".join("?" * len(ids))
            rows = conn.execute(f"SELECT message FROM framework_posts WHERE message IN ({marks})", ids).fetchall()
        return {row["message"] for row in rows}

    def pause_once(self, channel: str, thread: str, since: str) -> bool:
        """这一段第一次到上限返回 True（要发提醒），之后返回 False。"""
        with self.database(write=True) as conn:
            assert conn is not None
            added = conn.execute("INSERT OR IGNORE INTO pauses(channel, thread, since, created) VALUES (?, ?, ?, ?)",
                                 (channel, thread, since, _now()))
            return added.rowcount == 1
