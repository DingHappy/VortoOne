"""话题里的交付卡（ADR-038 第 3 步第三部分）。

固定项目的开发 agent 在频道话题里被叫到：它在一次性副本里改，框架跑项目测试、落 `vorto/*` 本地分支，
这一轮的交付记成一张卡贴在它的回答上。只有同一任务的新版或明确接续的分支会替代旧卡。
所有者点「推送并开 PR」：先核对分支还停在测过的那个提交上，才推送。
单独一个文件：旧版本不认识它，回滚不影响频道消息。谁能看、能推由调用方按频道权限与所有者身份判定。
"""
from __future__ import annotations

import json
import uuid
from typing import Any, Dict, List, Optional

from src.workflow.members.registry import Missing
from src.workflow.specs import project_test_blocker, project_test_reason, requires_project_tests
from src.workflow.members.spec_cards import CardFile, _now

DELIVERY_ID_PATTERN = r"dlv_[a-f0-9]{32}"
VERDICT_ID_PATTERN = r"vdt_[a-f0-9]{32}"
STATES = ("open", "publishing", "published", "superseded")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS deliveries (
    id TEXT PRIMARY KEY,
    task TEXT NOT NULL,
    round INTEGER NOT NULL,
    channel TEXT NOT NULL,
    thread TEXT NOT NULL,
    message TEXT,
    staff TEXT NOT NULL,
    agent TEXT NOT NULL,
    project TEXT NOT NULL,
    branch TEXT NOT NULL,
    head TEXT NOT NULL,
    continues TEXT,
    files TEXT NOT NULL,
    verified INTEGER,
    verify_cmd TEXT NOT NULL,
    verify_output TEXT NOT NULL,
    preexisting INTEGER NOT NULL DEFAULT 0,
    flaky INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL CHECK(state IN ('open', 'publishing', 'published', 'superseded')),
    created TEXT NOT NULL,
    published_by TEXT,
    published_at TEXT,
    mode TEXT,
    base TEXT,
    pr_url TEXT,
    compare_url TEXT,
    UNIQUE(task, round)
);
CREATE INDEX IF NOT EXISTS deliveries_topic ON deliveries(channel, thread, created);
CREATE TABLE IF NOT EXISTS verdicts (
    id TEXT PRIMARY KEY,
    delivery TEXT NOT NULL,
    spec TEXT NOT NULL,
    channel TEXT NOT NULL,
    thread TEXT NOT NULL,
    message TEXT,
    staff TEXT NOT NULL,
    agent TEXT NOT NULL,
    items TEXT NOT NULL,
    summary TEXT,
    passed INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending', 'accepted', 'sent_back', 'superseded')),
    created TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT,
    note TEXT
);
CREATE INDEX IF NOT EXISTS verdicts_topic ON verdicts(channel, thread, state);
"""

_OUTPUT_LIMIT = 4000


class DeliveryCards(CardFile):
    FILE = "delivery-cards.sqlite3"
    SCHEMA = _SCHEMA
    LABEL = "交付卡记录"

    @staticmethod
    def _card(row) -> Dict[str, Any]:
        card = dict(row)
        card["files"] = json.loads(card["files"])
        card["verified"] = None if card["verified"] is None else card["verified"] == 1
        return card

    def record(self, *, task: str, round_number: int, channel: str, thread: str, staff: str, agent: str,
               project: str, delivery: Dict[str, Any]) -> Dict[str, Any]:
        """Keep independent work in one thread separate. A replay cannot displace a later revision."""
        verified = delivery.get("verified")
        if verified is not None and type(verified) is not bool:
            raise ValueError("项目测试结果必须是布尔值或空值")
        with self.database(write=True) as conn:
            assert conn is not None
            card_id = "dlv_" + uuid.uuid4().hex
            conn.execute(
                "INSERT OR IGNORE INTO deliveries(id, task, round, channel, thread, staff, agent, project, branch, head, continues,"
                " files, verified, verify_cmd, verify_output, preexisting, flaky, state, created)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)",
                (card_id, task, round_number, channel, thread, staff, agent, project, str(delivery["branch"]),
                 str(delivery.get("head") or ""), delivery.get("continues") or None,
                 json.dumps([str(name) for name in delivery.get("files") or []][:500], ensure_ascii=False),
                 None if verified is None else int(verified), str(delivery.get("verify_cmd") or ""),
                 str(delivery.get("verify_output") or "")[-_OUTPUT_LIMIT:], int(delivery.get("preexisting_failures") or 0),
                 int(delivery.get("flaky") or 0), _now()))
            return self._card(conn.execute("SELECT * FROM deliveries WHERE task = ? AND round = ?",
                                           (task, round_number)).fetchone())

    def attach(self, card_id: str, message: str) -> None:
        """Only a published replacement retires the preceding submission and its verdict."""
        with self.database(write=True) as conn:
            assert conn is not None
            updated = conn.execute("UPDATE deliveries SET message = ? WHERE id = ? AND message IS NULL",
                                   (message, card_id))
            if not updated.rowcount:
                return
            row = conn.execute("SELECT * FROM deliveries WHERE id = ?", (card_id,)).fetchone()
            scope = (row["channel"], row["thread"], row["project"], card_id, row["task"], row["round"])
            newer = conn.execute(
                "SELECT 1 FROM deliveries WHERE channel = ? AND thread = ? AND project = ? AND id != ?"
                " AND message IS NOT NULL AND ((task = ? AND round > ?) OR continues = ?)",
                (*scope, row["branch"])).fetchone()
            if newer:
                conn.execute("UPDATE deliveries SET state = 'superseded' WHERE id = ?", (card_id,))
                return
            replaced = conn.execute(
                "SELECT id FROM deliveries WHERE channel = ? AND thread = ? AND project = ? AND id != ?"
                " AND message IS NOT NULL AND ((task = ? AND round < ?) OR branch = ?)",
                (*scope, row["continues"]))
            for old in replaced.fetchall():
                conn.execute("UPDATE deliveries SET state = 'superseded' WHERE id = ? AND state = 'open'", (old["id"],))
                conn.execute("UPDATE verdicts SET state = 'superseded' WHERE delivery = ? AND state = 'pending'", (old["id"],))

    def get(self, card_id: str) -> Dict[str, Any]:
        with self.database(write=True) as conn:
            assert conn is not None
            row = conn.execute("SELECT * FROM deliveries WHERE id = ?", (card_id,)).fetchone()
        if row is None:
            raise Missing("没有这张交付卡")
        return self._card(row)

    def for_message(self, channel: str, thread: str, message: str) -> Optional[str]:
        """Resolve the actual delivery reply, never an ID mentioned in free text."""
        with self.database() as conn:
            if conn is None:
                return None
            row = conn.execute("SELECT id FROM deliveries WHERE channel = ? AND thread = ? AND message = ?",
                               (channel, thread, message)).fetchone()
            return row["id"] if row else None

    def latest(self, channel: str, thread: str, *, card_id=None, project=None) -> Optional[Dict[str, Any]]:
        """Resolve an explicit submission or the only unambiguous head in the topic."""
        if not thread:
            return None
        with self.database() as conn:
            if conn is None:
                return None
            rows = conn.execute(
                "SELECT d.* FROM deliveries d WHERE channel = ? AND thread = ? AND state != 'superseded'"
                " AND message IS NOT NULL AND (? IS NULL OR id = ?) AND (? IS NULL OR project = ?)"
                " AND NOT EXISTS (SELECT 1 FROM deliveries n WHERE n.channel = d.channel AND n.thread = d.thread"
                " AND n.project = d.project AND n.message IS NOT NULL"
                " AND (n.continues = d.branch OR (n.task = d.task AND n.round > d.round)))"
                " LIMIT 2", (channel, thread, card_id, card_id, project, project)).fetchall()
        return self._card(rows[0]) if len(rows) == 1 else None

    def superseded_input(self, channel, thread, card_id, successor):
        """Recheck one historical input only against the verified revision that replaced it."""
        with self.database() as conn:
            if conn is None:
                return None
            row = conn.execute(
                "SELECT d.* FROM deliveries d JOIN deliveries n ON n.continues = d.branch "
                "AND n.project = d.project AND n.channel = d.channel AND n.thread = d.thread "
                "AND n.agent = d.agent AND n.staff = d.staff "
                "WHERE d.id = ? AND d.channel = ? AND d.thread = ? AND d.state = 'superseded' "
                "AND n.id = ? AND n.task = ? AND n.head = ? AND n.state = 'open' "
                "AND d.message IS NOT NULL AND n.message IS NOT NULL",
                (card_id, channel, thread, successor["id"], successor["task"], successor["head"])).fetchone()
        return self._card(row) if row else None

    def claim(self, card_id: str) -> Dict[str, Any]:
        """开始推送：只有未推送、没作废的能推，两次点击只有一次生效。"""
        with self.database(write=True) as conn:
            assert conn is not None
            changed = conn.execute("UPDATE deliveries SET state = 'publishing' WHERE id = ? AND state = 'open'",
                                   (card_id,))
            row = conn.execute("SELECT * FROM deliveries WHERE id = ?", (card_id,)).fetchone()
        if row is None:
            raise Missing("没有这张交付卡")
        if changed.rowcount != 1:
            state = row["state"]
            raise ValueError({"publishing": "正在推送", "published": "已经推送过了",
                              "superseded": "这项工作有更新的交付，这一版不能再推送"}.get(state, "不能推送"))
        return self._card(row)

    def release(self, card_id: str) -> None:
        """推送没成：放回未推送，可以再点。"""
        with self.database(write=True) as conn:
            assert conn is not None
            conn.execute("UPDATE deliveries SET state = 'open' WHERE id = ? AND state = 'publishing'", (card_id,))

    def published(self, card_id: str, *, person: str, outcome: Dict[str, Any]) -> Dict[str, Any]:
        with self.database(write=True) as conn:
            assert conn is not None
            conn.execute("UPDATE deliveries SET state = 'published', published_by = ?, published_at = ?, mode = ?,"
                         " base = ?, pr_url = ?, compare_url = ? WHERE id = ? AND state = 'publishing'",
                         (person, _now(), outcome.get("mode"), outcome.get("base"), outcome.get("prUrl"),
                          outcome.get("compareUrl"), card_id))
            return self._card(conn.execute("SELECT * FROM deliveries WHERE id = ?", (card_id,)).fetchone())

    def in_topic(self, channel: str, thread: str) -> List[Dict[str, Any]]:
        with self.database(write=True) as conn:
            assert conn is not None
            rows = conn.execute("SELECT * FROM deliveries WHERE channel = ? AND thread = ? ORDER BY created, rowid",
                                (channel, thread)).fetchall()
        return [self._card(row) for row in rows]

    # ── 测试结论（ADR-038 第 3 步第三部分）：测试按验收标准逐条判，所有者验收或退回开发 ──
    @staticmethod
    def _verdict(row) -> Dict[str, Any]:
        verdict = dict(row)
        verdict["items"] = json.loads(verdict["items"])
        verdict["passed"] = bool(verdict["passed"])
        return verdict

    def report(self, *, delivery: Dict[str, Any], spec: str, staff: str, agent: str, items: List[Dict[str, Any]],
               summary: str) -> Dict[str, Any]:
        """A verdict belongs to the exact revision that was read, including during concurrent reviews."""
        required = requires_project_tests(item.get("criterion", "") for item in items)
        verdict_id = "vdt_" + uuid.uuid4().hex
        with self.database(write=True) as conn:
            assert conn is not None
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute("SELECT * FROM deliveries WHERE id = ?", (delivery["id"],)).fetchone()
            if (not current or current["state"] == "superseded" or not current["message"]
                    or any(current[k] != delivery[k] for k in ("channel", "thread", "head", "branch"))):
                raise ValueError("交付已更新，请重新读取并检查")
            # Use the stored result for this exact revision, never a caller's copy.
            verified = self._card(current)["verified"]
            passed = (all(item["pass"] is True for item in items) and verified is not False
                      and not project_test_blocker(required, verified))
            conn.execute("INSERT INTO verdicts(id, delivery, spec, channel, thread, staff, agent, items, summary, passed,"
                         " state, created) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
                         (verdict_id, delivery["id"], spec, delivery["channel"], delivery["thread"], staff, agent,
                          json.dumps(items, ensure_ascii=False), summary or None, int(passed), _now()))
            return self._verdict(conn.execute("SELECT * FROM verdicts WHERE id = ?", (verdict_id,)).fetchone())

    def attach_verdict(self, verdict_id: str, message: str) -> bool:
        """A withdrawn or unpublished replacement cannot retire an existing published verdict."""
        with self.database(write=True) as conn:
            assert conn is not None
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT v.*, d.state AS delivery_state FROM verdicts v JOIN deliveries d"
                               " ON d.id = v.delivery WHERE v.id = ?", (verdict_id,)).fetchone()
            if row is None or row["state"] != "pending" or row["delivery_state"] == "superseded":
                return False
            if row["message"] is not None:
                return row["message"] == message
            conn.execute("UPDATE verdicts SET message = ? WHERE id = ?", (message, verdict_id))
            conn.execute("UPDATE verdicts SET state = 'superseded' WHERE delivery = ? AND state = 'pending'"
                         " AND id != ? AND message IS NOT NULL", (row["delivery"], verdict_id))
            return True

    def verdict(self, verdict_id: str) -> Dict[str, Any]:
        with self.database(write=True) as conn:
            assert conn is not None
            row = conn.execute("SELECT * FROM verdicts WHERE id = ?", (verdict_id,)).fetchone()
        if row is None:
            raise Missing("没有这份测试结论")
        return self._verdict(row)

    def decide_verdict(self, verdict_id: str, *, state: str, person: str, note: str = "") -> Dict[str, Any]:
        """验收或退回：只从「待验收」走一次。验收还要求结论通过、它判的那次交付没被更新的取代。"""
        if state not in ("accepted", "sent_back"):
            raise ValueError("只能验收或退回")
        with self.database(write=True) as conn:
            assert conn is not None
            row = conn.execute("SELECT v.*, d.state AS delivery_state, d.verified FROM verdicts v JOIN deliveries d"
                               " ON d.id = v.delivery WHERE v.id = ?", (verdict_id,)).fetchone()
            if row is None:
                raise Missing("没有这份测试结论")
            if row["state"] != "pending":
                raise ValueError("这份结论已经处理过了")
            if row["delivery_state"] == "superseded":
                raise ValueError("这次交付之后又有新的交付，这份结论已经过时")
            if state == "accepted":
                # Old pending verdicts could say passed even if no tests were run.
                required = requires_project_tests(item.get("criterion", "") for item in json.loads(row["items"]))
                verified = None if row["verified"] is None else row["verified"] == 1
                if blocker := project_test_blocker(required, verified):
                    raise ValueError(project_test_reason(blocker))
                if not row["passed"] or verified is False:
                    raise ValueError("测试没有全部通过，不能验收，可以退回开发")
            changed = conn.execute("UPDATE verdicts SET state = ?, decided_by = ?, decided_at = ?, note = ?"
                                   " WHERE id = ? AND state = 'pending'", (state, person, _now(), note or None, verdict_id))
            if changed.rowcount != 1:
                raise ValueError("这份结论已经处理过了")
            return self._verdict(conn.execute("SELECT * FROM verdicts WHERE id = ?", (verdict_id,)).fetchone())
