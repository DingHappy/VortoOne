"""Durable admission for native chat turns, without persisting text or approvals."""
from __future__ import annotations

from contextlib import closing
import os
import sqlite3
import stat

from src.gateway.app_approval_journal import request_ref
from src.utils.state_dir import state_dir


def reserve(root: str, request_id: str) -> bool:
    """Remember admission before any turn can run. An old admission cannot be replayed."""
    directory = state_dir(root).absolute()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / "app-turn-receipts.sqlite3"
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise OSError("手机消息回执文件无效") from None
    else:
        os.close(descriptor)
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS admitted (request_ref TEXT PRIMARY KEY)")
        inserted = conn.execute("INSERT OR IGNORE INTO admitted VALUES (?)", (request_ref(request_id),))
        return inserted.rowcount == 1
