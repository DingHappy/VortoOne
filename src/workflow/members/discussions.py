"""结构化研讨的台账（ADR-038 第 6 步）。

一条研讨：问题、作者（2～3 位 agent）、红队、汇总人、挑刺轮数、当前阶段。每叫一位 agent 办一步记一行（按任务号），
作者交回的方案在一起贴出之前只存在这里。阶段推进用「比较再写」：同一阶段的几步并发结束时只有一个能把研讨推到下一段。
谁能看、能发起、能拍板由调用方按频道权限判定；这里只管存取和状态。单独一个文件，回滚旧版本不影响频道消息。
"""
from __future__ import annotations

import json
import uuid
from typing import Any, Dict, List, Optional

from src.workflow.members.registry import Missing
from src.workflow.members.spec_cards import CardFile, _now

DISCUSSION_ID_PATTERN = r"dsc_[a-f0-9]{32}"
# 研讨的状态：写方案 → 挑刺 →（两轮时）回应 → 挑刺 → 汇总 → 等拍板 → 拍板了；中途可以停止或失败
ACTIVE = ("drafting", "critiquing", "responding", "summarizing")
STATES = (*ACTIVE, "deciding", "decided", "stopped", "failed")
STAGES = ("draft", "critique", "response", "memo")
STAGE_OF_STATE = {"drafting": "draft", "critiquing": "critique", "responding": "response", "summarizing": "memo"}
STEP_STATES = ("running", "done", "failed")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS discussions (
    id TEXT PRIMARY KEY,
    channel TEXT NOT NULL,
    thread TEXT NOT NULL,
    message TEXT,
    question TEXT NOT NULL,
    initiator TEXT NOT NULL,
    initiator_kind TEXT NOT NULL CHECK(initiator_kind IN ('owner', 'member')),
    authors TEXT NOT NULL,
    critic TEXT NOT NULL,
    summarizer TEXT NOT NULL,
    rounds INTEGER NOT NULL CHECK(rounds IN (1, 2)),
    state TEXT NOT NULL,
    round INTEGER NOT NULL DEFAULT 1,
    calls INTEGER NOT NULL DEFAULT 0,
    memo TEXT,
    memo_page TEXT,
    memo_message TEXT,
    decided_by TEXT,
    decided_at TEXT,
    choice INTEGER,
    note TEXT,
    reason TEXT,
    created TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS discussions_thread ON discussions(channel, thread);
CREATE TABLE IF NOT EXISTS discussion_steps (
    task TEXT PRIMARY KEY,
    discussion TEXT NOT NULL,
    stage TEXT NOT NULL CHECK(stage IN ('draft', 'critique', 'response', 'memo')),
    round INTEGER NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 1,
    staff TEXT NOT NULL,
    message TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('running', 'done', 'failed')),
    body TEXT,
    payload TEXT,
    error TEXT,
    posted TEXT,
    created TEXT NOT NULL,
    finished TEXT
);
CREATE INDEX IF NOT EXISTS discussion_steps_of ON discussion_steps(discussion, stage, round);
"""


class Discussions(CardFile):
    FILE = "discussions.sqlite3"
    SCHEMA = _SCHEMA
    LABEL = "研讨记录"

    @staticmethod
    def _row(row) -> Dict[str, Any]:
        item = dict(row)
        item["authors"] = json.loads(item["authors"])
        item["memo"] = json.loads(item["memo"]) if item.get("memo") else None
        return item

    @staticmethod
    def _step(row) -> Dict[str, Any]:
        item = dict(row)
        item["payload"] = json.loads(item["payload"]) if item.get("payload") else None
        return item

    # ── 研讨本身 ──
    def create(self, *, channel: str, thread: str, question: str, initiator: str, initiator_kind: str,
               authors: List[str], critic: str, summarizer: str, rounds: int) -> Dict[str, Any]:
        discussion_id = "dsc_" + uuid.uuid4().hex
        stamp = _now()
        with self.database(write=True) as conn:
            assert conn is not None
            conn.execute("INSERT INTO discussions(id, channel, thread, question, initiator, initiator_kind, authors,"
                         " critic, summarizer, rounds, state, created, updated)"
                         " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'drafting', ?, ?)",
                         (discussion_id, channel, thread, question, initiator, initiator_kind,
                          json.dumps(authors, ensure_ascii=False), critic, summarizer, rounds, stamp, stamp))
            return self._row(conn.execute("SELECT * FROM discussions WHERE id = ?", (discussion_id,)).fetchone())

    def attach(self, discussion: str, *, message: str, thread: str) -> None:
        """研讨卡发出去了：记下卡片消息和话题（发起时没有话题的，卡片本身开出话题）。"""
        with self.database(write=True) as conn:
            assert conn is not None
            conn.execute("UPDATE discussions SET message = ?, thread = ? WHERE id = ?", (message, thread, discussion))

    def get(self, discussion: str) -> Dict[str, Any]:
        with self.database() as conn:
            row = conn.execute("SELECT * FROM discussions WHERE id = ?", (discussion,)).fetchone() if conn else None
        if row is None:
            raise Missing("没有这次研讨")
        return self._row(row)

    def in_thread(self, channel: str, thread: str) -> Optional[Dict[str, Any]]:
        """这个话题里最近的一次研讨。"""
        if not thread:
            return None
        with self.database() as conn:
            row = conn.execute("SELECT * FROM discussions WHERE channel = ? AND thread = ? ORDER BY created DESC,"
                               " rowid DESC LIMIT 1", (channel, thread)).fetchone() if conn else None
        return self._row(row) if row is not None else None

    def decided_in(self, channel: str, thread: str) -> List[Dict[str, Any]]:
        """Return only human choices. A draft or recommendation never counts as a decision."""
        with self.database() as conn:
            if conn is None:
                return []
            rows = conn.execute(
                "SELECT * FROM discussions WHERE channel = ? AND thread = ? AND state = 'decided'"
                " ORDER BY decided_at DESC, rowid DESC LIMIT 3", (channel, thread)).fetchall()
        return [self._row(row) for row in reversed(rows)]

    def active(self) -> List[Dict[str, Any]]:
        with self.database() as conn:
            rows = conn.execute("SELECT * FROM discussions WHERE state IN (?, ?, ?, ?)", ACTIVE).fetchall() if conn else []
        return [self._row(row) for row in rows]

    def move(self, discussion: str, *, expect: str, state: str, round: Optional[int] = None,
             expect_round: Optional[int] = None, **fields: Any) -> bool:
        """比较再写：研讨还在 expect（和 expect_round）时才改成 state。返回是否由这次改成功。"""
        if state not in STATES:
            raise ValueError("研讨状态不对")
        allowed = {"memo", "memo_page", "memo_message", "decided_by", "decided_at", "choice", "note", "reason"}
        if set(fields) - allowed:
            raise ValueError("不认识的研讨字段")
        values = {key: (json.dumps(value, ensure_ascii=False) if key == "memo" and value is not None else value)
                  for key, value in fields.items()}
        sets = ["state = ?", "updated = ?", *[f"{key} = ?" for key in values]]
        params: List[Any] = [state, _now(), *values.values()]
        if round is not None:
            sets.append("round = ?")
            params.append(round)
        where = "id = ? AND state = ?"
        params += [discussion, expect]
        if expect_round is not None:
            where += " AND round = ?"
            params.append(expect_round)
        with self.database(write=True) as conn:
            assert conn is not None
            changed = conn.execute(f"UPDATE discussions SET {', '.join(sets)} WHERE {where}", params)
            return changed.rowcount == 1

    def stop(self, discussion: str, *, person: str, reason: str) -> bool:
        """还在进行或等拍板的研讨 → 停止。已经结束的不动。"""
        with self.database(write=True) as conn:
            assert conn is not None
            changed = conn.execute(
                "UPDATE discussions SET state = 'stopped', reason = ?, decided_by = ?, decided_at = ?, updated = ?"
                " WHERE id = ? AND state IN ('drafting', 'critiquing', 'responding', 'summarizing', 'deciding')",
                (reason, person, _now(), _now(), discussion))
            return changed.rowcount == 1

    def fail(self, discussion: str, reason: str) -> bool:
        with self.database(write=True) as conn:
            assert conn is not None
            changed = conn.execute(
                "UPDATE discussions SET state = 'failed', reason = ?, updated = ? WHERE id = ?"
                " AND state IN ('drafting', 'critiquing', 'responding', 'summarizing')", (reason[:500], _now(), discussion))
            return changed.rowcount == 1

    def replace_critic(self, discussion: str, old: str, new: str) -> bool:
        """红队额度用完换一位：还是原来那位时才换。"""
        with self.database(write=True) as conn:
            assert conn is not None
            changed = conn.execute("UPDATE discussions SET critic = ?, updated = ? WHERE id = ? AND critic = ?",
                                   (new, _now(), discussion, old))
            return changed.rowcount == 1

    def count_call(self, discussion: str, limit: int) -> bool:
        """再叫一次 agent：没超过上限才记上。返回是否可以叫。"""
        with self.database(write=True) as conn:
            assert conn is not None
            changed = conn.execute("UPDATE discussions SET calls = calls + 1 WHERE id = ? AND calls < ?",
                                   (discussion, limit))
            return changed.rowcount == 1

    # ── 每一步 ──
    def add_step(self, *, discussion: str, task: str, stage: str, round: int, staff: str, message: str,
                 attempt: int = 1) -> Dict[str, Any]:
        if stage not in STAGES:
            raise ValueError("研讨阶段不对")
        with self.database(write=True) as conn:
            assert conn is not None
            conn.execute("INSERT OR IGNORE INTO discussion_steps(task, discussion, stage, round, attempt, staff, message,"
                         " state, created) VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?)",
                         (task, discussion, stage, round, attempt, staff, message, _now()))
            return self._step(conn.execute("SELECT * FROM discussion_steps WHERE task = ?", (task,)).fetchone())

    def step(self, task: str) -> Optional[Dict[str, Any]]:
        with self.database() as conn:
            row = conn.execute("SELECT * FROM discussion_steps WHERE task = ?", (task,)).fetchone() if conn else None
        return self._step(row) if row is not None else None

    def steps(self, discussion: str, *, stage: Optional[str] = None, round: Optional[int] = None) -> List[Dict[str, Any]]:
        with self.database() as conn:
            if conn is None:
                return []
            rows = conn.execute(
                "SELECT * FROM discussion_steps WHERE discussion = ? AND (? IS NULL OR stage = ?)"
                " AND (? IS NULL OR round = ?) ORDER BY created, rowid",
                (discussion, stage, stage, round, round)).fetchall()
        return [self._step(row) for row in rows]

    def record_payload(self, task: str, stage: str, payload: Dict[str, Any]) -> bool:
        """红队的问题、汇总人的备忘：只记在还在跑、阶段对得上的那一步上（后交的覆盖先交的）。"""
        with self.database(write=True) as conn:
            assert conn is not None
            changed = conn.execute("UPDATE discussion_steps SET payload = ? WHERE task = ? AND stage = ?"
                                   " AND state = 'running'", (json.dumps(payload, ensure_ascii=False), task, stage))
            return changed.rowcount == 1

    def finish_step(self, task: str, *, state: str, body: str = "", error: str = "") -> bool:
        """这一步结束：只从 running 走一次，重复回调不重复处理。"""
        if state not in ("done", "failed"):
            raise ValueError("一步只能做完或失败")
        with self.database(write=True) as conn:
            assert conn is not None
            changed = conn.execute("UPDATE discussion_steps SET state = ?, body = ?, error = ?, finished = ?"
                                   " WHERE task = ? AND state = 'running'",
                                   (state, body or None, error[:500] or None, _now(), task))
            return changed.rowcount == 1

    def posted(self, task: str, message: str) -> None:
        with self.database(write=True) as conn:
            assert conn is not None
            conn.execute("UPDATE discussion_steps SET posted = ? WHERE task = ?", (message, task))
