"""规格书的批准卡与交接卡（ADR-038 第 3 步）。

一条记录是「某一版规格书提交批准」：产品 agent 在 #产品 的话题里提交（批准卡），所有者批准后在目标频道开话题、
贴交接卡（同一条记录，交接卡指向它）。单独一个文件：旧版本不认识它，回滚不影响频道消息。
谁能看、能批由调用方按频道权限与所有者身份判定，这里只管存取和状态。
"""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from src.workflow.members.registry import Damaged, Missing

CARD_ID_PATTERN = r"spc_[a-f0-9]{32}"
CHANGE_ID_PATTERN = r"scr_[a-f0-9]{32}"
STATES = ("pending", "approved", "rejected", "superseded")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS spec_cards (
    id TEXT PRIMARY KEY,
    channel TEXT NOT NULL,
    thread TEXT NOT NULL,
    message TEXT,
    staff TEXT NOT NULL,
    agent TEXT NOT NULL,
    page TEXT NOT NULL,
    slug TEXT NOT NULL,
    title TEXT NOT NULL,
    version INTEGER NOT NULL,
    acceptance TEXT NOT NULL,
    body TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending', 'approved', 'rejected', 'superseded')),
    created TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT,
    reason TEXT,
    target TEXT,
    handoff TEXT
);
CREATE INDEX IF NOT EXISTS spec_cards_page ON spec_cards(page, state);
CREATE TABLE IF NOT EXISTS spec_changes (
    id TEXT PRIMARY KEY,
    card TEXT NOT NULL,
    page TEXT NOT NULL,
    channel TEXT NOT NULL,
    thread TEXT NOT NULL,
    message TEXT,
    staff TEXT NOT NULL,
    agent TEXT NOT NULL,
    reason TEXT NOT NULL,
    proposal TEXT,
    state TEXT NOT NULL CHECK(state IN ('pending', 'forwarded', 'declined', 'resolved')),
    created TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT,
    note TEXT,
    forwarded TEXT,
    resolved_version INTEGER
);
CREATE INDEX IF NOT EXISTS spec_changes_page ON spec_changes(page, state);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class CardFile:
    """一个只给某类卡片用的 sqlite 文件（0600、不跟符号链接）。子类给文件名、表结构和出错时的叫法。"""
    FILE = "spec-cards.sqlite3"
    SCHEMA = _SCHEMA
    LABEL = "规格书卡片记录"

    def __init__(self, directory: Path):
        self.path = Path(directory) / self.FILE

    @contextmanager
    def database(self, *, write: bool = False) -> Iterator[Optional[sqlite3.Connection]]:
        if self.path.is_symlink():
            raise Damaged(f"{self.LABEL}不能是符号链接")
        if not write and not self.path.exists():
            yield None
            return
        if write and not self.path.exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            try:
                fd = os.open(self.path, flags, 0o600)
            except FileExistsError:
                # Another writer may have created the file but not yet committed the schema.
                pass
            else:
                os.close(fd)
        if not stat.S_ISREG(self.path.lstat().st_mode):
            raise Damaged(f"{self.LABEL}必须是普通文件")
        try:
            mode = "rw" if write else "ro"
            with closing(sqlite3.connect(self.path.absolute().as_uri() + f"?mode={mode}", uri=True)) as conn, conn:
                conn.row_factory = sqlite3.Row
                if write:
                    conn.executescript("BEGIN IMMEDIATE;" + self.SCHEMA + "COMMIT;")
                elif conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone() is None:
                    # Readers see an empty store until the first schema transaction commits.
                    yield None
                    return
                yield conn
        except sqlite3.Error as error:
            raise Damaged(f"{self.LABEL}不可用") from error


class SpecCards(CardFile):

    @staticmethod
    def _card(row) -> Dict[str, Any]:
        card = dict(row)
        card["acceptance"] = json.loads(card["acceptance"])
        return card

    def submit(self, *, channel: str, thread: str, staff: str, agent: str, page: str, slug: str, title: str,
               version: int, acceptance: List[str], body: str) -> Dict[str, Any]:
        """登记一版待批准。同一页还在等批的旧版作废（superseded）：所有者只批最新提交的那一版。"""
        card_id = "spc_" + uuid.uuid4().hex
        with self.database(write=True) as conn:
            assert conn is not None
            conn.execute("UPDATE spec_cards SET state = 'superseded', decided_at = ? WHERE page = ? AND state = 'pending'",
                         (_now(), page))
            conn.execute("INSERT INTO spec_cards(id, channel, thread, staff, agent, page, slug, title, version, acceptance,"
                         " body, state, created) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
                         (card_id, channel, thread, staff, agent, page, slug, title, version,
                          json.dumps(acceptance, ensure_ascii=False), body, _now()))
            return self._card(conn.execute("SELECT * FROM spec_cards WHERE id = ?", (card_id,)).fetchone())

    def attach(self, card: str, message: str) -> None:
        with self.database(write=True) as conn:
            assert conn is not None
            conn.execute("UPDATE spec_cards SET message = ? WHERE id = ?", (message, card))

    def get(self, card: str) -> Dict[str, Any]:
        with self.database() as conn:
            row = conn.execute("SELECT * FROM spec_cards WHERE id = ?", (card,)).fetchone() if conn else None
        if row is None:
            raise Missing("没有这张规格书卡片")
        return self._card(row)

    def decide(self, card: str, *, state: str, person: str, reason: str = "", target: str = "") -> Dict[str, Any]:
        """待批准 → 批准或退回。只从 pending 走一次：并发两次点击只有一次生效。"""
        if state not in ("approved", "rejected"):
            raise ValueError("只能批准或退回")
        with self.database(write=True) as conn:
            assert conn is not None
            changed = conn.execute(
                "UPDATE spec_cards SET state = ?, decided_by = ?, decided_at = ?, reason = ?, target = ?"
                " WHERE id = ? AND state = 'pending'", (state, person, _now(), reason or None, target or None, card))
            row = conn.execute("SELECT * FROM spec_cards WHERE id = ?", (card,)).fetchone()
        if row is None:
            raise Missing("没有这张规格书卡片")
        if changed.rowcount != 1:
            raise ValueError("这一版已经处理过了")
        return self._card(row)

    def handed_off(self, card: str, message: str) -> None:
        with self.database(write=True) as conn:
            assert conn is not None
            conn.execute("UPDATE spec_cards SET handoff = ? WHERE id = ?", (message, card))

    # ── 已批准的版本与交接话题 ──
    def latest_approved(self, page: str, *, before: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """这一页最新批准、已经交接出去的那一版（before 给了就只看比它旧的）。"""
        with self.database(write=True) as conn:
            assert conn is not None
            row = conn.execute(
                "SELECT * FROM spec_cards WHERE page = ? AND state = 'approved' AND handoff IS NOT NULL"
                " AND (? IS NULL OR version < ?) ORDER BY version DESC LIMIT 1", (page, before, before)).fetchone()
        return self._card(row) if row is not None else None

    def by_handoff(self, channel: str, thread: str) -> Optional[Dict[str, Any]]:
        """交接话题（channel 里根消息 thread 开出的话题）当前对应的那一版：同一话题里最新批准的版本。"""
        if not thread:
            return None
        with self.database() as conn:
            if conn is None:
                return None
            row = conn.execute("SELECT * FROM spec_cards WHERE target = ? AND handoff = ? AND state = 'approved'"
                               " ORDER BY version DESC LIMIT 1", (channel, thread)).fetchone()
        return self._card(row) if row is not None else None

    # ── 规格变更请求 ──
    @staticmethod
    def _change(row) -> Dict[str, Any]:
        return dict(row)

    def request_change(self, *, card: Dict[str, Any], channel: str, thread: str, staff: str, agent: str,
                       reason: str, proposal: str) -> Dict[str, Any]:
        change_id = "scr_" + uuid.uuid4().hex
        with self.database(write=True) as conn:
            assert conn is not None
            conn.execute("INSERT INTO spec_changes(id, card, page, channel, thread, staff, agent, reason, proposal, state,"
                         " created) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
                         (change_id, card["id"], card["page"], channel, thread, staff, agent, reason,
                          proposal or None, _now()))
            return self._change(conn.execute("SELECT * FROM spec_changes WHERE id = ?", (change_id,)).fetchone())

    def attach_change(self, change: str, message: str) -> None:
        with self.database(write=True) as conn:
            assert conn is not None
            conn.execute("UPDATE spec_changes SET message = ? WHERE id = ?", (message, change))

    def change(self, change: str) -> Dict[str, Any]:
        with self.database(write=True) as conn:
            assert conn is not None
            row = conn.execute("SELECT * FROM spec_changes WHERE id = ?", (change,)).fetchone()
        if row is None:
            raise Missing("没有这条规格变更请求")
        return self._change(row)

    def decide_change(self, change: str, *, state: str, person: str, note: str = "") -> Dict[str, Any]:
        if state not in ("forwarded", "declined"):
            raise ValueError("只能转给产品或不改")
        with self.database(write=True) as conn:
            assert conn is not None
            changed = conn.execute("UPDATE spec_changes SET state = ?, decided_by = ?, decided_at = ?, note = ?"
                                   " WHERE id = ? AND state = 'pending'", (state, person, _now(), note or None, change))
            row = conn.execute("SELECT * FROM spec_changes WHERE id = ?", (change,)).fetchone()
        if row is None:
            raise Missing("没有这条规格变更请求")
        if changed.rowcount != 1:
            raise ValueError("这条变更请求已经处理过了")
        return self._change(row)

    def forwarded_to(self, change: str, message: str) -> None:
        with self.database(write=True) as conn:
            assert conn is not None
            conn.execute("UPDATE spec_changes SET forwarded = ? WHERE id = ?", (message, change))

    def resolve_changes(self, page: str, version: int) -> List[str]:
        """新的一版批准了：转给产品的变更请求都算有了结果。返回这些请求所在的话题。"""
        with self.database(write=True) as conn:
            assert conn is not None
            rows = conn.execute("SELECT id, thread FROM spec_changes WHERE page = ? AND state = 'forwarded'",
                                (page,)).fetchall()
            conn.execute("UPDATE spec_changes SET state = 'resolved', resolved_version = ? WHERE page = ?"
                         " AND state = 'forwarded'", (version, page))
        return [row["thread"] for row in rows]
