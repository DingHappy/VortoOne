"""Process-local wakeups after a committed top-level channel post.

A wakeup carries neither message data nor an authorization decision. Registry
changes already wake the member's inbox, so use the same signal to recheck
access, without treating a read marker as another new message.
"""
from __future__ import annotations

import threading
from pathlib import Path

from src.workflow.members import inbox_events
from src.workflow.members.registry import MemberRegistry

_lock = threading.Lock()
_watches: dict[tuple[Path, str], set[ChannelWatch]] = {}


class ChannelWatch:
    """One active channel on one connection. Close on switch or disconnect."""

    def __init__(self, root: str, member: str, channel: str):
        self.channel = channel
        self.member = member
        self.receipts = False
        self._key = (MemberRegistry(root).directory.resolve(), channel)
        self._signal = inbox_events.subscribe(root, member)
        self._changed = False
        with _lock:
            _watches.setdefault(self._key, set()).add(self)

    def close(self) -> None:
        self._signal.close()
        with _lock:
            bucket = _watches.get(self._key)
            if bucket:
                bucket.discard(self)
                if not bucket:
                    del _watches[self._key]

    def changed(self) -> None:
        with _lock:
            if self._changed:
                return
            self._changed = True
        self._signal.signal()

    async def wait(self) -> bool:
        # Ordinary inbox/ACL signals and the safety timeout only recheck access.
        await self._signal.wait(timeout=60)
        self._signal.clear()
        with _lock:
            changed, self._changed = self._changed, False
        return changed


def notify(directory: Path, channels: set[str]) -> None:
    """Wake interested listeners across threads only after the transaction commits."""
    with _lock:
        if not _watches:
            return
        targets = [watch for channel in channels for watch in _watches.get((directory, channel), ())]
    for watch in targets:
        watch.changed()



def notify_receipts(directory: Path, authors: dict[str, set[str]]) -> None:
    """Only opted-in authors on the matching timeline should wake up."""
    with _lock:
        targets = [watch for channel, people in authors.items()
                   for watch in _watches.get((directory, channel), ())
                   if watch.receipts and watch.member in people]
    for watch in targets:
        watch.changed()
