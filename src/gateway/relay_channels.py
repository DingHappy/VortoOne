"""Text-only channel operations and shared-member conversations for paired devices.

The pairing layer supplies both root and the current grant. Neither can come from the
remote request. A paired owner's channel grant never opens the owner's private inbox.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
import unicodedata
from contextlib import contextmanager
from uuid import UUID

from src.agents.principal import MEMBER, OWNER, Principal
from src.memory.write_policy import redact_secret_like
from src.utils.ids import workspace_owner_id
from src.gateway import relay_members
from src.gateway.desktop_tasks import TASK_OPS, validate_request
from src.workflow.desktop_setup import initial_owner_name
from src.workflow.members import inbox_events
from src.workflow.members.channels import TeamChannels, is_team_channel
from src.workflow.members.direct_messages import DirectMessages
from src.workflow.members.registry import MemberRegistry, Missing, Refused, is_member_id

_FIELDS = {
    "channels": {"op"},
    "messages": {"op", "channelId"},
    "send": {"op", "channelId", "clientId", "text"},
    "read": {"op", "channelId", "messageId"},
    "delivered": {"op", "channelId", "messageId"},
    "members": {"op", "channelId"},
    "dm_messages": {"op", "channelId", "memberId"},
    "dm_send": {"op", "channelId", "memberId", "clientId", "text"},
    "dm_read": {"op", "channelId", "memberId", "messageId"},
    "dm_delivered": {"op", "channelId", "memberId", "messageId"},
}
_LIMIT = 50
_MAX_TEXT = 2000
# No URI handlers, signed links, local paths or credential-shaped text in either direction.
_PRIVATE = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff\\]|://|(?:file|data|vortoone|codex):"
    r"|(?:^|[^\w])(?:~|\.\.?)?/[\S]|/(?:api|Users|home|private|var|tmp|etc|root)/"
    r"|(?:token|password|secret|api[_-]?key|ticket|signature|密钥|密码)\s*[:=：]"
    r"|(?:v2m_|github_pat_|-----BEGIN [A-Z0-9 ]*PRIVATE KEY)",
    re.IGNORECASE,
)


def _plain(text: str) -> bool:
    normalized = unicodedata.normalize("NFKC", text)
    return not _PRIVATE.search(normalized) and not redact_secret_like(normalized)[1]


def _owner(root):
    actor = Principal(OWNER, workspace_owner_id(root), root)
    return TeamChannels(root, actor.id), actor


def _available(channels, actor):
    return [{"id": row["id"], "name": row["name"]} for row in channels.list(actor)
            if row["isMember"] and row["canRead"] and is_team_channel(row["id"]) and _plain(row["name"])]


def available_channels(root: str) -> list[dict]:
    """Only joined non-archived team channels, including private ones."""
    try:
        return _available(*_owner(root))
    except Exception:
        raise ValueError("unavailable") from None


def approve_member(root: str, subject: str, email: str, allowed: list[str], *, save_device=None) -> str:
    """Only the local host may grant channel memberships after explicit approval."""
    if not isinstance(allowed, list) or not all(isinstance(key, str) and is_team_channel(key) for key in allowed):
        raise ValueError("forbidden")
    try:
        channels, owner = _owner(root)
        selected = [row["id"] for row in _available(channels, owner) if row["id"] in allowed]
        return relay_members.approve(channels, owner, subject, email, selected, save_device=save_device)
    except (Refused, LookupError, ValueError):
        raise ValueError("forbidden") from None
    except Exception:
        raise ValueError("unavailable") from None


def _message(row, owner, names, *, include_client=False):
    author = row["author"]
    mine = author["type"] == "person" and author["id"] == owner
    name = "我" if mine else names.get(author["id"], "成员") if author["type"] == "person" else "Agent"
    text = row["body"]
    # Keep a harmless anchor even for media, voice transcripts, work cards and proxy replies.
    if set(row.get("meta", {})) - {"replyTo"} or not text or not _plain(text):
        text = "[此消息未同步]"
    elif len(text) > _MAX_TEXT:
        text = text[:_MAX_TEXT] + "…[已截断]"
    message = {"id": row["id"], "author": _display(name), "text": text,
               "createdAt": row["createdAt"], "mine": mine}
    if include_client and mine:
        match = re.fullmatch(r"relay:([A-Za-z0-9_-]{1,100})", row.get("clientId") or "")
        if match:
            message["clientId"] = match[1]
    return message


def _messages(channels, actor, request, window):
    channel_id, before = request["channelId"], request.get("before")
    cutoff = channels.anchored_message(actor, channel_id, before)["createdAt"] if before else ""
    rows = channels.messages(actor, channel_id, before=cutoff, limit=_latest_limit(window))
    names = {item["id"]: item["name"] for item in channels.roster(actor, channel_id)}
    def counts(ids):
        with channels.registry._locked_state() as state:
            channels._find(state, actor, channel_id, archived=False, joined=True)
            return channels.history.receipt_counts(channel_id, channels._actor_key(actor), ids)

    return _page(rows, actor, names, request, window, counts)


class LatestPage:
    """One active, authorized timeline per connection. Retain no message content."""

    def __init__(self):
        self.cursor = ""
        self.room = None
        self.last = ""
        self.digest = self.receipts = None

    def update(self, rows, room, cursor, page, latest, counts):
        # Re-render the previous visible page against the same database snapshot.
        # Any gap, deletion, correction or changed redaction forces a new snapshot.
        digest = _digest(latest)
        delta = False
        messages = latest["messages"]
        if self.room == room and cursor and cursor == self.cursor:
            end = next((i for i, row in enumerate(rows, 1) if row["id"] == self.last), 0)
            added = len(rows) - end
            if (end or not self.last) and added <= len(messages):
                previous = digest if not added else _digest(page(end))
                if previous == self.digest:
                    delta = True
                    messages = messages[-added:] if added else []
        # Receipts are absolute counts, independent of the timeline digest.
        # A missed receipt-only push must also invalidate the old cursor.
        updates = {}
        if counts is not None:
            updates = {key: value for key, value in counts.items()
                       if not delta or value != self.receipts.get(key)}
        self.receipts = counts
        if not delta or messages or updates:
            self.cursor = secrets.token_hex(16)
        self.room, self.digest = room, digest
        self.last = rows[-1]["id"] if rows else ""
        result = {"messages": messages, "more": latest["more"], "delta": delta, "cursor": self.cursor}
        if counts is not None:
            result["receipts"] = updates
        return result


def _digest(page):
    return hashlib.sha256(json.dumps(page, separators=(",", ":")).encode()).digest()


def _latest_limit(window):
    # At most two pages plus a lookbehind for the previous page's "more" flag.
    return _LIMIT * 2 + 1 if window and window.cursor else _LIMIT + 1


def _page(rows, actor, names, request, window, receipt_counts):
    rendered = {}

    def page(end):
        # Count even escaped Unicode plus separators; leave room for the envelope.
        remaining = 159 * 1024
        messages = []
        for index in range(end - 1, max(-1, end - _LIMIT - 1), -1):
            if index not in rendered:
                message = _message(rows[index], actor.id, names, include_client="receipts" in request)
                rendered[index] = (message, len(json.dumps(message)) + 2)
            message, size = rendered[index]
            remaining -= size
            if remaining < 0:
                break
            messages.append(message)
        return {"messages": messages[::-1], "more": len(messages) < end}

    latest = page(len(rows))
    counts = None
    if "receipts" in request:
        counts = receipt_counts([m["id"] for m in latest["messages"] if m["mine"]])
    if window is None:
        if counts is not None:
            latest["receipts"] = counts
        return latest
    room = actor.id, request["channelId"], request.get("memberId"), counts is not None
    return window.update(rows, room, request["cursor"], page, latest, counts)


def _confirm(channels, actor, request):
    channel_id = request["channelId"]
    read = request["op"] == "read"
    with channels.registry._locked_state() as state:
        channels._find(state, actor, channel_id, archived=False, joined=True)
        channels.history.confirm_page(channel_id, channels._actor_key(actor), request["messageId"],
                                      first_id=request.get("firstMessageId"), read=read)
    if read:
        inbox_events.notify_member(channels.registry.root, actor.id)
    return {"ok": True}


def _member_channels(root):
    # TeamChannels' local default name for the host is "我", misleading on another person's device.
    from src.workflow.members.owner_account import OwnerAccount

    account = OwnerAccount(root).profile()
    name = (account or {}).get("name") or initial_owner_name(root) or "工作区主人"
    return TeamChannels(root, workspace_owner_id(root), name)


def _display(name):
    return name if name and "@" not in unicodedata.normalize("NFKC", name) and _plain(name) else "成员"


def _peer(channels, person):
    if person == channels.owner_id:
        return Principal(OWNER, person, channels.registry.root)
    if not is_member_id(person):
        raise Refused()
    return Principal(MEMBER, person, channels.registry.root)


def _members(channels, actor, grant):
    if not actor.is_member:
        raise Refused()
    with channels.registry._locked_state() as state:
        row, _ = channels._find(state, actor, grant, archived=False, joined=True)
        people = {}
        for person in channels._people(state, row):
            key = person["id"]
            if channels._access(state, _peer(channels, key), row).joined:
                people[key] = {"id": key, "name": _display(person["name"]), "mine": actor.id == key, "unread": 0}
        # Reuse the native private inbox's bounded count, without opening any new DM
        # or reading the contents of conversations outside this shared roster.
        with channels.history.database() as conn:
            if DirectMessages._has_table(conn):
                for pair in conn.execute("SELECT channel, first, second FROM person_direct_messages "
                                         "WHERE first=? OR second=?", (actor.id, actor.id)):
                    key = channels.history.person_id(DirectMessages._peer(pair, actor.id))
                    if key in people:
                        people[key]["unread"] = channels.history.summary(conn, pair["channel"], actor.id, "")[1]
        return {"members": list(people.values())}


class _SharedRegistry(MemberRegistry):
    """Enforce the mutual channel grant *inside* each native DM transaction."""

    def __init__(self, channels, actor, grant, person):
        super().__init__(channels.registry.root)
        if not actor.is_member or person == actor.id:
            raise Refused()
        self.channels, self.actor, self.grant = channels, actor, grant
        self.peer = _peer(channels, person)

    @contextmanager
    def _locked_state(self):
        with super()._locked_state() as state:
            for participant in (self.actor, self.peer):
                self.channels._find(state, participant, self.grant, archived=False, joined=True)
            yield state


def _dialog(channels, actor, grant, person):
    # DirectMessages resolves the unique native person pair. Never accept a DM id from the browser.
    service = DirectMessages(channels.registry.root, {"userId": channels.owner_id, "name": channels.owner_name})
    service.registry = _SharedRegistry(channels, actor, grant, person)
    return service


def _dm(channels, actor, request, *, resolve=False, window=None):
    person = request["memberId"]
    service = _dialog(channels, actor, request["channelId"], person)
    op = request["op"]
    if op == "dm_send":
        client, text = _post_fields(request)
    info = service.open(actor, person)
    key = info["channelId"]
    if resolve:
        return key
    if op == "dm_send":
        sent = service.send(actor, key, text, client_id=client, reply_to=None)
        return {"message": _message(sent, actor.id, {}, include_client="receipts" in request)}
    with service._access(actor, key) as (_, _, viewer, row):
        if service.history.person_id(service._peer(row, viewer)) != person:
            raise Refused()
        if op == "dm_messages":
            before = request.get("before")
            cutoff = service.history.anchored_message(key, viewer, before)["createdAt"] if before else ""
            rows = service.history.messages(key, viewer, before=cutoff, limit=_latest_limit(window))

            def counts(ids):
                return service.history.receipt_counts(key, viewer, ids, peer=service._peer(row, viewer))

            return _page(rows, actor, {person: info["with"]["name"]}, request, window, counts)
        service.history.confirm_page(key, viewer, request["messageId"], first_id=request.get("firstMessageId"),
                                     read=op == "dm_read")
    if op == "dm_read":
        inbox_events.notify_member(channels.registry.root, actor.id)
    return {"ok": True}


def can_notify(root: str, allowed: list[str], channel: str, *, member_id: str = "", subject: str = "", dm=None) -> bool:
    """Check only identity and the current channel ACL. Do not load messages or run a full listing."""
    grant = dm[0] if dm else channel
    if not is_team_channel(grant) or grant not in allowed:
        return False
    try:
        if dm or member_id != "" or subject != "":
            with relay_members.verified_member(root, member_id, subject) as actor:
                if dm:
                    service = _dialog(_member_channels(root), actor, grant, dm[1])
                    with service._access(actor, channel) as (_, _, viewer, row):
                        return service.history.person_id(service._peer(row, viewer)) == dm[1]
                return TeamChannels(root, workspace_owner_id(root)).can_read(actor, channel)
        channels, owner = _owner(root)
        return channels.can_read(owner, channel)
    except Exception:
        return False


def _dispatch(root, allowed, request, member_id, subject, window, resolve=False):
    if member_id != "" or subject != "":
        with relay_members.verified_member(root, member_id, subject) as actor:
            return _as_actor(_member_channels(root), actor, allowed, request, resolve=resolve, window=window)
    return _as_actor(*_owner(root), allowed, request, window=window)


def _as_actor(channels, actor, allowed, request, *, resolve=False, window=None):
    op = request["op"]
    if op in TASK_OPS:
        from src.gateway.desktop_tasks import as_member
        return as_member(channels, actor, allowed, request)
    if op == "channels":
        return {"channels": [row for row in _available(channels, actor) if row["id"] in allowed]}
    channel_id = request["channelId"]
    if not is_team_channel(channel_id) or channel_id not in allowed:
        raise Refused()
    if op == "members":
        return _members(channels, actor, channel_id)
    if op.startswith("dm_"):
        return _dm(channels, actor, request, resolve=resolve, window=window)
    if op == "messages":
        return _messages(channels, actor, request, window)
    if op in ("read", "delivered"):
        return _confirm(channels, actor, request)
    # A top-level human post only. No callbacks to wake a goal, dispatch mentions or run tools.
    client, text = _post_fields(request)
    message, _ = channels.post_with_receipt(actor, channel_id, text, client_id=client)
    return {"message": _message(message, actor.id, {}, include_client="receipts" in request)}


def _post_fields(request):
    text = request["text"].strip()
    client = request["clientId"]
    if (not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", client)
            or not 0 < len(text) <= _MAX_TEXT or not _plain(text)
            or "@" in unicodedata.normalize("NFKC", text) or text.startswith("/")):
        raise ValueError("invalid")
    return f"relay:{client}", text


async def dispatch(root: str, allowed: list[str], request: dict, *, member_id: str = "", subject: str = "",
                   watch_dm=None, window: LatestPage | None = None) -> dict:
    """Recheck channel membership on every operation. Never expose host exceptions."""
    if not isinstance(request, dict) or not all(isinstance(v, str) for v in request.values()):
        raise ValueError("invalid")
    op = request.get("op")
    if op in TASK_OPS:
        validate_request(request)
    elif op not in _FIELDS or not _FIELDS[op] <= set(request):
        raise ValueError("invalid")
    extra = set() if op in TASK_OPS else set(request) - _FIELDS[op]
    if op in ("messages", "dm_messages"):
        if request.get("receipts", "1") != "1" or (extra - {"receipts"}) not in (set(), {"before"}, {"cursor"}):
            raise ValueError("invalid")
    elif op in ("send", "dm_send"):
        if extra - {"receipts"} or request.get("receipts", "1") != "1":
            raise ValueError("invalid")
    elif op in ("read", "dm_read", "delivered", "dm_delivered"):
        if extra - {"firstMessageId"}:
            raise ValueError("invalid")
    elif extra:
        raise ValueError("invalid")
    if "cursor" in request:
        if request["cursor"] and not re.fullmatch(r"[0-9a-f]{32}", request["cursor"]):
            raise ValueError("invalid")
        window = window or LatestPage()
    else:
        window = None
    if not isinstance(allowed, list) or not all(isinstance(item, str) for item in allowed):
        raise ValueError("forbidden")
    try:
        for key in ("before", "messageId", "firstMessageId"):
            if key in request and str(UUID(request[key])) != request[key]:
                raise ValueError("invalid")
        args = (root, frozenset(allowed), dict(request), member_id, subject, window)
        if watch_dm and op == "dm_messages" and "before" not in request:
            # Resolve on the worker, register the wakeup on the event loop, then recheck
            # permissions while taking the snapshot. This leaves no message gap.
            watch_dm(await asyncio.to_thread(_dispatch, *args, resolve=True))
        return await asyncio.to_thread(_dispatch, *args)
    except (Missing, Refused):
        raise ValueError("forbidden") from None
    except ValueError:
        raise ValueError("invalid") from None
    except Exception:
        raise ValueError("unavailable") from None
