"""成员与账号目录 SQLite WAL 并发读索引（ADR-043 Phase 3 / D5）。

成员登记和账号仍以 JSON 为准。普通查询按源文件状态刷新索引。OIDC 只取候选账号 ID，
并在账号存储内复核外部身份，避免每次登录写入会话后都重建目录。
"""

from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat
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
        if self.members_dir.parent.is_symlink() or self.members_dir.is_symlink():
            raise OSError("成员索引目录不能是符号链接")
        for suffix in ("", "-wal", "-shm", "-journal"):
            path = self.db_path.with_name(self.db_path.name + suffix)
            if path.is_symlink():
                raise OSError("成员索引不能是符号链接")
        # A busy or unavailable cache must not stall sign-in.
        conn = sqlite3.connect(self.db_path.as_uri() + "?mode=rw", uri=True, timeout=0.02, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        if self.members_dir.parent.is_symlink() or self.members_dir.is_symlink():
            raise OSError("成员索引目录不能是符号链接")
        self.members_dir.mkdir(parents=True, exist_ok=True)
        if self.db_path.is_symlink():
            raise OSError("成员索引不能是符号链接")
        fd = os.open(self.db_path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise OSError("成员索引文件无效")
            if hasattr(os, "fchmod") and stat.S_IMODE(info.st_mode) != 0o600:
                os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        with closing(self._connect()) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA_SQL)

    def _source_stamp(self) -> str:
        parts: list[str] = []
        for name in ("space.json", "accounts.json"):
            p = self.members_dir / name
            if p.is_symlink():
                raise OSError("成员索引源文件不能是符号链接")
            if p.is_file():
                st = p.stat()
                parts.append(f"{name}:{st.st_ino}:{st.st_mtime_ns}:{st.st_size}")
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
        if path.is_symlink():
            raise OSError("成员索引源文件不能是符号链接")
        if not path.is_file():
            return {}
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, encoding="utf-8") as stream:
            if os.fstat(fd).st_size > 2 * 1024 * 1024:
                raise ValueError("成员索引源文件过大")
            data = json.load(stream)
        if not isinstance(data, dict):
            raise ValueError("成员索引源文件无效")
        return data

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

    def find_account_by_external(
        self, issuer: str, subject: str, *, candidate_only: bool = False,
    ) -> Optional[dict[str, Any]]:
        """Candidate-only callers must verify the result against the authoritative account file."""
        if not candidate_only:
            self.sync_if_stale()
        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT * FROM accounts_idx
                WHERE external_issuer = ? AND external_subject = ? LIMIT 1
                """,
                (issuer.strip().rstrip("/"), subject.strip()),
            ).fetchone()
            if row is None:
                return None
            return {"account_id": row["account_id"]} if candidate_only else dict(row)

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
