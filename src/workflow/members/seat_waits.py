"""频道里额度用完、同角色暂时没有可用席位的事：挂起等额度（ADR-038 第 5 节第 9 条）。

一行 = 一件挂起的事（按原任务 id）；处理完的那一次（任务 + 轮次）记在 seat_handled，重启补漏时不再处理。
到 ``resume_at`` 时框架再挑一次席位：有能用的就接着做，还没有就按新的刷新时间继续等，等满 ``deadline``（最初挂起后 24 小时）停下。
单独一个文件：旧版本不认识它，回滚不影响频道消息和任务。
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from src.workflow.members.spec_cards import CardFile

_SCHEMA = """
CREATE TABLE IF NOT EXISTS seat_waits (
    task TEXT PRIMARY KEY,
    channel TEXT NOT NULL,
    thread TEXT NOT NULL,
    message TEXT NOT NULL,
    staff TEXT NOT NULL,
    role TEXT NOT NULL,
    since REAL NOT NULL,
    resume_at REAL NOT NULL,
    deadline REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS seat_handled (
    task TEXT PRIMARY KEY,
    at REAL NOT NULL
);
"""

_FIELDS = ("task", "channel", "thread", "message", "staff", "role", "since", "resume_at", "deadline")


class SeatWaits(CardFile):
    FILE = "seat-waits.sqlite3"
    SCHEMA = _SCHEMA
    LABEL = "等额度记录"

    def add(self, row: Dict[str, Any]) -> None:
        with self.database(write=True) as conn:
            assert conn is not None
            conn.execute(f"INSERT OR REPLACE INTO seat_waits ({', '.join(_FIELDS)}) VALUES ({', '.join('?' * len(_FIELDS))})",
                         tuple(row[name] for name in _FIELDS))

    def get(self, task: str) -> Optional[Dict[str, Any]]:
        with self.database() as conn:
            if conn is None:
                return None
            found = conn.execute("SELECT * FROM seat_waits WHERE task = ?", (task,)).fetchone()
            return dict(found) if found else None

    def due(self, now: Optional[float] = None) -> List[Dict[str, Any]]:
        stamp = time.time() if now is None else now
        with self.database() as conn:
            if conn is None:
                return []
            return [dict(row) for row in conn.execute(
                "SELECT * FROM seat_waits WHERE resume_at <= ? ORDER BY resume_at", (stamp,))]

    def next_at(self) -> Optional[float]:
        with self.database() as conn:
            if conn is None:
                return None
            value = conn.execute("SELECT MIN(resume_at) FROM seat_waits").fetchone()[0]
            return float(value) if value is not None else None

    def postpone(self, task: str, resume_at: float) -> None:
        with self.database(write=True) as conn:
            assert conn is not None
            conn.execute("UPDATE seat_waits SET resume_at = ? WHERE task = ?", (resume_at, task))

    def remove(self, task: str, *, handled: str = "") -> None:
        """不再等了。handled：处理完的那一次（``handled_key``：任务 + 轮次），启动补漏时跳过它。
        原席位接着做是同一条任务的新一轮，再用完额度时是新的一次，照样要处理。"""
        with self.database(write=True) as conn:
            assert conn is not None
            conn.execute("DELETE FROM seat_waits WHERE task = ?", (task,))
            if handled:
                conn.execute("INSERT OR REPLACE INTO seat_handled (task, at) VALUES (?, ?)", (handled, time.time()))

    def known(self, task: str, handled: str) -> bool:
        """这件事在等，或者这一次已经处理过。"""
        with self.database() as conn:
            if conn is None:
                return False
            return conn.execute("SELECT 1 FROM seat_waits WHERE task = ? UNION SELECT 1 FROM seat_handled WHERE task = ?",
                                (task, handled)).fetchone() is not None


def handled_key(task_id: str, round_number: Any) -> str:
    return f"{task_id}#{round_number}"
