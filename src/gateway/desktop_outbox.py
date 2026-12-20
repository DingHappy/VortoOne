"""Encrypted, per-pairing desktop drafts awaiting a server receipt. No chat history."""

from __future__ import annotations

import hashlib
import json
import re
import stat
from contextlib import contextmanager
from datetime import datetime, timezone

from src.gateway.mobile_session_store import NativeSessionStore
from src.utils.file_lock import exclusive_file_lock
from src.utils.state_dir import state_dir

MAX_ITEMS = 128
_MAX_FILE = 4 * 1024 * 1024
_MAX_ROSTER = 1024 * 1024
_CLIENT_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")


class OutboxError(Exception):
    """Safe local error code. Never expose a message, credential or path."""


def _scope(origin, route, record):
    if (
        not isinstance(record, dict)
        or not isinstance(route, str)
        or not re.fullmatch("[a-f0-9]{32}", route)
    ):
        raise OutboxError("invalid")
    fields = (origin, route, record.get("account"), record.get("host"), record.get("key"))
    if not all(isinstance(v, str) and 0 < len(v) <= 4096 for v in fields):
        raise OutboxError("invalid")
    # Rotating the login cookie must not strand drafts for the same paired device.
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def _identifier(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 128
        and value.isprintable()
        and value.strip() == value
    )


def _request_fields(request):
    if not isinstance(request, dict) or request.get("op") not in ("send", "dm_send"):
        raise OutboxError("invalid")
    fields = {"op", "channelId", "text", "clientId"}
    if request["op"] == "dm_send":
        fields.add("memberId")
    if (
        request.keys() != fields
        or not all(isinstance(v, str) for v in request.values())
        or not _identifier(request["channelId"])
        or ("memberId" in request and not _identifier(request["memberId"]))
        or not _CLIENT_ID.fullmatch(request["clientId"])
        or not 0 < len(request["text"]) <= 2000
    ):
        raise OutboxError("invalid")


def _message(request):
    from src.gateway.relay_channels import _post_fields

    _request_fields(request)
    try:
        _, text = _post_fields(request)
    except ValueError:
        raise OutboxError("invalid") from None
    return {**request, "text": text}


def _roster(rows, *, people=False):
    if not isinstance(rows, list):
        raise OutboxError("invalid")
    if len(rows) > 512:
        raise OutboxError("full")
    result = {}
    for row in rows:
        if (
            not isinstance(row, dict)
            or not _identifier(row.get("id"))
            or not isinstance(row.get("name"), str)
            or not 0 < len(row["name"]) <= 512
            or (people and type(row.get("mine", False)) is not bool)
        ):
            raise OutboxError("invalid")
        item = {"id": row["id"], "name": row["name"]}
        if people:
            item["mine"] = row.get("mine") is True
        result[row["id"]] = item
    return list(result.values())


class _Store(NativeSessionStore):
    """Use the existing AES-GCM + fsync/replace primitive, never its best-effort session API."""

    def __init__(self, root, scope):
        self.scope = scope
        self.directory = state_dir(root) / "desktop-workspaces"
        self.path = self.directory / f"outbox-{scope}.bin"
        self.key_path = self.directory / f"outbox-{scope}.key"
        self.lock = self.directory / ".outbox.lock"
        if self.directory.parent.is_symlink() or self.directory.is_symlink():
            raise OutboxError("storage")
        for path in (self.path, self.key_path, self.lock):
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode):
                raise OutboxError("storage")
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)

    def read(self):
        try:
            info = self.path.stat()
        except FileNotFoundError:
            return {"channels": [], "members": {}, "items": []}
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= _MAX_FILE:
            raise OutboxError("storage")
        # The session store treats unreadable files as empty. For queued sends
        # this must fail closed, otherwise an enqueue could overwrite lost work.
        data = self._read()
        if (
            data.pop("scope", None) != self.scope
            or data.keys() != {"channels", "members", "items"}
            or not isinstance(data["channels"], list)
            or not isinstance(data["members"], dict)
            or not isinstance(data["items"], list)
            or len(data["items"]) > MAX_ITEMS
        ):
            raise OutboxError("storage")
        # Reject unsupported or incomplete records before automatic replay.
        try:
            channels = _roster(data["channels"])
            if channels != data["channels"]:
                raise OutboxError("storage")
            ids = {row["id"] for row in channels}
            for channel, rows in data["members"].items():
                if channel not in ids or _roster(rows, people=True) != rows:
                    raise OutboxError("storage")
            seen = set()
            for row in data["items"]:
                if not isinstance(row, dict) or type(row.get("failed", False)) is not bool:
                    raise OutboxError("storage")
                request = row.copy()
                request.pop("failed", None)
                datetime.fromisoformat(request.pop("createdAt", ""))
                _request_fields(request)
                if request["clientId"] in seen:
                    raise OutboxError("storage")
                seen.add(request["clientId"])
        except (OutboxError, TypeError, ValueError):
            raise OutboxError("storage") from None
        return data

    def write(self, data):
        record = {"scope": self.scope, **data}
        if len(json.dumps(record)) > _MAX_FILE - 128:
            raise OutboxError("full")
        if not self.available():
            raise OutboxError("storage")
        self._write(record)
        if self._read() != record:
            raise OutboxError("storage")


class Outbox:
    """Synchronous local operations. The caller checks target access and handles delivery."""

    def __init__(self, root, origin):
        self.root, self.origin = root, origin

    @contextmanager
    def _locked(self, route, record):
        scope = _scope(self.origin, route, record)
        try:
            store = _Store(self.root, scope)
            with exclusive_file_lock(store.lock):
                yield store
        except OutboxError:
            raise
        except (OSError, ValueError, ImportError, AssertionError, RuntimeError):
            raise OutboxError("storage") from None

    def snapshot(self, route, record):
        with self._locked(route, record) as store:
            return store.read()

    def remember(self, route, record, request, result):
        """Only project authorized names and ids. Ignore history, receipts and unread counts."""
        op = request.get("op") if isinstance(request, dict) else None
        if op not in ("channels", "members"):
            return
        if not isinstance(result, dict):
            raise OutboxError("invalid")
        rows = _roster(result.get(op), people=op == "members")
        with self._locked(route, record) as store:
            data = store.read()
            if op == "channels":
                ids = {row["id"] for row in rows}
                if data["channels"] == rows:
                    return
                data["channels"] = rows
                data["members"] = {k: v for k, v in data["members"].items() if k in ids}
            else:
                channel = request.get("channelId")
                if not _identifier(channel):
                    raise OutboxError("invalid")
                if not any(row["id"] == channel for row in data["channels"]):
                    return
                if data["members"].get(channel) == rows:
                    return
                data["members"].pop(channel, None)
                data["members"][channel] = rows
            # The roster is replaceable. Never evict a pending message for it.
            while len(json.dumps([data["channels"], data["members"]])) > _MAX_ROSTER:
                oldest = next(iter(data["members"]), None)
                if oldest is None or (op == "members" and oldest == channel):
                    raise OutboxError("full")
                data["members"].pop(oldest)
            store.write(data)

    def enqueue(self, route, record, request):
        message = _message(request)
        with self._locked(route, record) as store:
            data = store.read()
            for item in data["items"]:
                if item["clientId"] == message["clientId"]:
                    if any(item.get(k) != v for k, v in message.items()):
                        raise OutboxError("conflict")
                    return item
            if len(data["items"]) >= MAX_ITEMS:
                raise OutboxError("full")
            item = {**message, "createdAt": datetime.now(timezone.utc).isoformat()}
            data["items"].append(item)
            store.write(data)
            return item

    def _update(self, route, record, client_id, failed):
        if not isinstance(client_id, str) or not _CLIENT_ID.fullmatch(client_id):
            raise OutboxError("invalid")
        with self._locked(route, record) as store:
            data = store.read()
            for item in data["items"]:
                if item["clientId"] == client_id:
                    if failed is None:
                        data["items"].remove(item)
                    elif failed:
                        item["failed"] = True
                    else:
                        item.pop("failed", None)
                    store.write(data)
                    return True
            return False

    def remove(self, route, record, client_id):
        return self._update(route, record, client_id, None)

    def fail(self, route, record, client_id, failed=True):
        if type(failed) is not bool:
            raise OutboxError("invalid")
        return self._update(route, record, client_id, failed)

    def clear(self, route, record):
        """Forget only this pairing, even if its encrypted file cannot be decoded."""
        with self._locked(route, record) as store:
            store.path.unlink(missing_ok=True)
            store.key_path.unlink(missing_ok=True)
