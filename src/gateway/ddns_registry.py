"""Local-only DDNS preview. This registry has no public DNS or network adapter."""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import stat
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Iterator

LEASE_SECONDS = 300
_SUFFIX = ".home.vortoone.test"
_ADDRESSES = ("127.0.0.1", "::1")


def _owner_ref(owner: str) -> bytes:
    # The caller supplies an opaque, stable local identity, never a field from the UI.
    if not isinstance(owner, str) or not owner.strip() or not owner.isprintable():
        raise ValueError("invalid")
    return hashlib.sha256(owner.encode()).digest()


def _expiry(now: int) -> int:
    if type(now) is not int or not 0 <= now < 2**63 - LEASE_SECONDS:
        raise ValueError("invalid")
    return now + LEASE_SECONDS


class Registry:
    """Allocate one private test name per owner, with independent renewable leases."""

    def __init__(self, path: Path):
        self.path = path.absolute()

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                self.path.touch(mode=0o600, exist_ok=False)
            except FileExistsError:
                info = self.path.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("ddns_unavailable") from None
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True)) as db, db:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS leases (
                        hostname TEXT PRIMARY KEY NOT NULL,
                        owner BLOB UNIQUE,
                        address TEXT CHECK(address IN ('127.0.0.1', '::1')),
                        version INTEGER NOT NULL DEFAULT 0,
                        expires INTEGER NOT NULL DEFAULT 0
                    )
                """)
                yield db
        except (OSError, sqlite3.Error):
            raise ValueError("ddns_unavailable") from None

    def allocate(self, owner: str) -> str:
        """Reserve the name until explicit release, even if the address lease lapses."""
        ref = _owner_ref(owner)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT hostname FROM leases WHERE owner = ?", (ref,)).fetchone()
            if row:
                return row[0]
            for _ in range(8):
                name = secrets.token_hex(10) + _SUFFIX
                if db.execute(
                    "INSERT OR IGNORE INTO leases (hostname, owner) VALUES (?, ?)", (name, ref)
                ).rowcount:
                    return name
            raise ValueError("ddns_unavailable")

    def hostname(self, owner: str) -> str | None:
        """Look up an existing assignment without allocating a name."""
        ref = _owner_ref(owner)
        with self._db() as db:
            row = db.execute("SELECT hostname FROM leases WHERE owner = ?", (ref,)).fetchone()
            return row[0] if row else None

    def release(self, owner: str) -> None:
        """Retire the name permanently so old links cannot reach a future assignment."""
        ref = _owner_ref(owner)
        with self._db() as db:
            db.execute(
                "UPDATE leases SET owner = NULL, address = NULL, version = 0, expires = 0 "
                "WHERE owner = ?",
                (ref,),
            )

    def update(self, owner: str, hostname: str, address: str, *, now: int) -> int:
        """Publish a loopback address. A delayed heartbeat cannot undo a newer update."""
        ref = _owner_ref(owner)
        expires = _expiry(now)
        if type(address) is not str or address not in _ADDRESSES:
            raise ValueError("invalid")
        if type(hostname) is not str or not hostname.isascii():
            raise ValueError("invalid")
        with self._db() as db:
            changed = db.execute(
                "UPDATE leases SET version = version + (address IS NOT ?), address = ?, "
                "expires = ? WHERE owner = ? AND hostname = ? AND expires <= ?",
                (address, address, expires, ref, hostname, expires),
            )
            if changed.rowcount != 1:
                raise ValueError("invalid")
            return db.execute("SELECT version FROM leases WHERE owner = ?", (ref,)).fetchone()[0]

    def resolve(self, hostname: str, *, now: int) -> tuple[str, int] | None:
        """Return only local, unexpired bindings. Never fall through to a DNS resolver."""
        expires = _expiry(now)
        if type(hostname) is not str or not hostname.isascii():
            raise ValueError("invalid")
        with self._db() as db:
            row = db.execute(
                "SELECT address, version FROM leases WHERE hostname = ? "
                "AND owner IS NOT NULL AND expires > ? AND expires <= ?",
                (hostname, now, expires),
            ).fetchone()
        return row if row and row[0] in _ADDRESSES else None
