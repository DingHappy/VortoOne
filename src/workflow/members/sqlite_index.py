"""成员与账号目录 SQLite WAL 并发读索引（ADR-043 Phase 3 / D5）。

定位：
- 为 ``space.json`` 与 ``accounts.json`` 提供 O(1) 并发 SQLite WAL 索引视图
  （``<state_dir(root)>/members/directory_index.sqlite3``，0o600），消除 500 人规模下
  反复全量解析 JSON 与 ``fcntl`` 串行锁造成的 p95 延迟毛刺。
- 按 ``member_id``、``email`` 与 ``(external_issuer, external_subject)`` 建立索引，
  当源文件 mtime/size 变化时自动增量重建，同时 100% 兼容存量 JSON 存储测试与回滚路径。
"""

from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from typing import Any, Optional

from src.utils.state_dir import state_dir

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS index_meta (
    key     TEXT PRIMARY KEY,
    value   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS members_idx (
    member_id       TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    email           TEXT NOT NULL,
    account_id      TEXT NOT NULL DEFAULT '',
    groups_json     TEXT NOT NULL DEFAULT '[]',
    joined          TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_members_email ON members_idx(email);

CREATE TABLE IF NOT EXISTS accounts_idx (
    account_id          TEXT PRIMARY KEY,
    member_id           TEXT NOT NULL DEFAULT '',
    email               TEXT NOT NULL,
    name                TEXT NOT NULL,
    auth_mode           TEXT NOT NULL DEFAULT 'password',
    external_issuer     TEXT NOT NULL DEFAULT '',
    external_subject    TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_accounts_email ON accounts_idx(email);
CREATE INDEX IF NOT EXISTS idx_accounts_ext ON accounts_idx(external_issuer, external_subject);
"""


class MemberDirectoryIndex:
    """SQLite WAL 驱动的 500 人级并发成员/账号快速检索索引。"""

    def __init__(self, root: str | Path) -> None:
        self.root = str(Path(root).resolve())
        self.members_dir = state_dir(self.root) / "members"
        self.db_path = self.members_dir / "directory_index.sqlite3"
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.members_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_db(self) -> None:
        with closing(self._connect()) as conn:
            conn.executescript(_SCHEMA_SQL)
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    def _source_stamp(self) -> str:
        parts: list[str] = []
        for name in ("space.json", "accounts.json"):
            p = self.members_dir / name
            if p.is_file():
                st = p.stat()
                parts.append(f"{name}:{st.st_mtime_ns}:{st.st_size}")
            else:
                parts.append(f"{name}:absent")
        return "|".join(parts)

    def sync_if_stale(self) -> bool:
        """若底层 JSON 文件有更新，则在单事务内全量刷新 WAL 索引；否则直接跳过。"""
        stamp = self._source_stamp()
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT value FROM index_meta WHERE key = 'source_stamp'"
            ).fetchone()
            if row is not None and row["value"] == stamp:
                return False

            space_data = self._read_json(self.members_dir / "space.json")
            accounts_data = self._read_json(self.members_dir / "accounts.json")
            members = space_data.get("members") if isinstance(space_data.get("members"), dict) else {}
            accounts = (
                accounts_data.get("accounts") if isinstance(accounts_data.get("accounts"), dict) else {}
            )

            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("DELETE FROM members_idx")
                conn.execute("DELETE FROM accounts_idx")
                conn.executemany(
                    """
                    INSERT INTO members_idx (member_id, name, email, account_id, groups_json, joined)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            str(mid),
                            str(rec.get("name") or ""),
                            str(rec.get("email") or "").lower(),
                            str(rec.get("account") or ""),
                            json.dumps(rec.get("groups") or [], ensure_ascii=False),
                            str(rec.get("joined") or ""),
                        )
                        for mid, rec in members.items()
                        if isinstance(rec, dict)
                    ],
                )
                conn.executemany(
                    """
                    INSERT INTO accounts_idx (
                        account_id, member_id, email, name, auth_mode, external_issuer, external_subject
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            str(aid),
                            str(rec.get("member") or ""),
                            str(rec.get("email") or "").lower(),
                            str(rec.get("name") or ""),
                            str(rec.get("auth_mode") or "password"),
                            str((rec.get("external_identity") or {}).get("issuer") or ""),
                            str((rec.get("external_identity") or {}).get("subject") or ""),
                        )
                        for aid, rec in accounts.items()
                        if isinstance(rec, dict)
                    ],
                )
                conn.execute(
                    """
                    INSERT INTO index_meta (key, value) VALUES ('source_stamp', ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (stamp,),
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return True

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def get_member(self, member_id: str) -> Optional[dict[str, Any]]:
        self.sync_if_stale()
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM members_idx WHERE member_id = ?", (member_id,)
            ).fetchone()
            return self._member_dict(row) if row is not None else None

    def find_member_by_email(self, email: str) -> Optional[dict[str, Any]]:
        self.sync_if_stale()
        clean = str(email or "").strip().lower()
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM members_idx WHERE email = ? LIMIT 1", (clean,)
            ).fetchone()
            return self._member_dict(row) if row is not None else None

    def find_account_by_external(self, issuer: str, subject: str) -> Optional[dict[str, Any]]:
        self.sync_if_stale()
        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT * FROM accounts_idx
                WHERE external_issuer = ? AND external_subject = ? LIMIT 1
                """,
                (issuer.strip().rstrip("/"), subject.strip()),
            ).fetchone()
            return dict(row) if row is not None else None

    def count_members(self) -> int:
        self.sync_if_stale()
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM members_idx").fetchone()
            return int(row["n"]) if row is not None else 0

    @staticmethod
    def _member_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["member_id"]),
            "name": str(row["name"]),
            "email": str(row["email"]),
            "account": str(row["account_id"]),
            "groups": json.loads(row["groups_json"] or "[]"),
            "joined": str(row["joined"]),
        }
