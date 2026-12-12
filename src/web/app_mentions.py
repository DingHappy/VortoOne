"""Project persistent team-channel requests, legacy mentions and unread direct messages."""
from __future__ import annotations

import threading
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.web import app_views as views
from src.workflow.members import inbox_events, person_mentions
from src.workflow.members import person_store as store
from src.workflow.members.registry import is_member_id

DAYS = 14
LIMIT = 50
SCAN = 200            # 一次最多看最近这么多条带 @ 的消息，再在代码里按整词筛
_STATUS_FIELDS = ("readAt", "doneAt", "snoozedUntil")
_LOCK = threading.Lock()


class MentionsUnavailable(RuntimeError):
    pass


def _person(who) -> Optional[str]:
    if who is None:
        return None
    if who.is_owner:
        return "owner"
    return who.id if who.is_member and is_member_id(who.id) else None


def handle_of(root: str, who) -> Optional[str]:
    """这个人现在的用户名；没设过就是默认的（所有者 owner，成员是他的成员 id）。"""
    from src.workflow.members.profile_preferences import profile_preferences
    person = _person(who)
    if person is None:
        return None
    return (profile_preferences(root).get(who.id) or {}).get("handle") or ("owner" if who.is_owner else who.id)


def _may_mention_everyone(root: str):
    """发消息的人有没有「提及所有人」权限：所有者有；成员按他现在的身份组算。读不出登记就当没有。"""
    from src.agents import identity_groups as rules
    from src.workflow.members.registry import MemberRegistry
    owner = views.owner_id(root)
    try:
        state = MemberRegistry(root).snapshot()
        posts = MemberRegistry._posts(state)
    except (ValueError, OSError):
        return lambda person: person == owner

    def allowed(person: str) -> bool:
        if person == owner:
            return True
        member = state["members"].get(person)
        return member is not None and rules.has(person_mentions.MENTION_EVERYONE, member.get("groups") or [], posts)
    return allowed


def _path(root: str, person: str) -> Path:
    return store.person_mentions_file(root, person)


def _read_status(root: str, person: str) -> Dict[str, Dict[str, Any]]:
    try:
        data = store.read_private_json(
            _path(root, person),
            default={},
            ancestors=(store.members_root(root), store.inbox_root(root)),
            invalid_path_message="「@我」的状态路径无效",
            damaged_message="「@我」的状态记录损坏",
        )
    except store.PersonStoreError as error:
        raise MentionsUnavailable(str(error)) from error
    if not isinstance(data, dict) or len(data) > LIMIT * 4 or any(
            not isinstance(row, dict) or set(row) != set(_STATUS_FIELDS)
            or any(value is not None and not isinstance(value, str) for value in row.values())
            for row in data.values()):
        raise MentionsUnavailable("「@我」的状态记录无效")
    return data


def _write_status(root: str, person: str, data: Dict[str, Dict[str, Any]]) -> None:
    try:
        store.write_private_json(
            root,
            _path(root, person),
            data,
            prefix=".mentions-",
            ancestors=(store.members_root(root), store.inbox_root(root)),
            ensure_ascii=False,
            invalid_path_message="「@我」的状态路径无效",
        )
    except store.PersonStoreError as error:
        raise MentionsUnavailable(str(error)) from error


def notice_id(message_id: str) -> str:
    return views._id("mention", message_id)


def items(root: str, who) -> List[Dict[str, Any]]:
    """他现在的「@我」条目，收件箱的条目形状。频道读不出来时抛 MentionsUnavailable。"""
    from src.web import app_channels
    person, handle = _person(who), handle_of(root, who)
    if person is None or handle is None:
        return []
    service = app_channels.channels(root)
    since = (person_mentions.clock() - timedelta(days=DAYS)).isoformat()
    try:
        hits = service.search(who, "@", after=since, limit=SCAN, legacy_mentions=True)
        _, durable = service.person_mentions.snapshot(who, since, LIMIT)
        read_up_to = {row["id"]: row.get("lastReadAt") for row in service.list(who)}
        dms = app_channels.person_dms(root).list(who)
    except Exception as error:  # noqa: BLE001 —— 频道读不出来：整块报不可用，不当成没人 @ 你
        raise MentionsUnavailable("团队频道暂时读不出来") from error
    direct = person_mentions.token(handle)
    may_mention_everyone = _may_mention_everyone(root)
    with _LOCK:
        status = _read_status(root, person)
    persistent = {}
    for request, author, body, title, stamp, read, done, snoozed, waiting in durable:
        source = {key: value for key, value in request["source"].items() if key != "workRef"}
        notice = notice_id(source["messageId"])
        persistent[notice] = {"id": notice, "kind": "mention", "waiting": waiting, "actors": [author],
                              "count": 1, "source": source, "request": request,
                              "latest": {"text": " ".join(body.split())[:200], "title": title},
                              "readAt": read, "doneAt": done, "snoozedUntil": snoozed,
                              "createdAt": stamp, "updatedAt": stamp}
    rows = []
    for hit in hits:
        message = hit["message"]
        author = message.get("author") or {}
        body = str(message.get("body") or "")
        if author == {"type": "person", "id": who.id}:
            continue
        group = (author.get("type") == "person" and person_mentions.GROUP_TOKEN.search(body)
                 and may_mention_everyone(author.get("id")))
        if notice_id(message["id"]) in persistent or not (group or hit["legacyDirect"] and direct.search(body)):
            continue
        stamp = str(message.get("createdAt") or "")
        seen = read_up_to.get(message["channelId"])
        mark = status.get(message["id"], {})
        read = mark.get("readAt") or (stamp if seen and not message.get("threadId") and str(seen) >= stamp else None)
        source = {"channelId": message["channelId"], "messageId": message["id"]}
        if message.get("threadId"):
            source["threadId"] = message["threadId"]
        rows.append({"id": notice_id(message["id"]), "kind": "mention", "waiting": False,
                     "actors": [author] if author else [], "count": 1, "source": source,
                     "latest": {"text": " ".join(str(message.get("body") or "").split())[:200],
                                "title": hit.get("channelName") or ""},
                     "readAt": read, "doneAt": mark.get("doneAt"), "snoozedUntil": mark.get("snoozedUntil"),
                     "createdAt": stamp, "updatedAt": stamp, "_message": message["id"]})
        if len(rows) >= LIMIT:
            break
    for dm in dms:
        last = dm.get("lastMessage")
        if not dm.get("unread") or not last:
            continue                                   # 私聊：只有他还没读的才出现
        mark = status.get(last["id"], {})
        stamp = str(last.get("createdAt") or "")
        rows.append({"id": notice_id(last["id"]), "kind": "dm", "waiting": False,
                     "actors": [{"type": "person", "id": dm["with"]["id"]}], "count": int(dm["unread"]),
                     "source": {"channelId": dm["channelId"], "messageId": last["id"]},
                     "latest": {"text": " ".join(str(last.get("body") or "").split())[:200],
                                "title": dm["with"].get("name") or ""},
                     "readAt": mark.get("readAt"), "doneAt": mark.get("doneAt"),
                     "snoozedUntil": mark.get("snoozedUntil"), "createdAt": stamp, "updatedAt": stamp,
                     "_message": last["id"]})
    return list(persistent.values()) + rows


def public(item: Dict[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in item.items() if not key.startswith("_")}


def save(root: str, who, changed: List[Dict[str, Any]], field: str, *, state=None):
    """Save a single personal status field for durable notices and older reminders."""
    person = _person(who)
    if person is None or not changed:
        return {}
    from src.web import app_channels
    durable = [item for item in changed if item.get("request")]
    legacy = [item for item in changed if not item.get("request")]
    saved = app_channels.channels(root).person_mentions.status(who, durable, field=field, state=state) if durable else {}
    if legacy:
        with _LOCK:
            data = _read_status(root, person)
            for item in legacy:
                data[item["_message"]] = {name: item[name] for name in _STATUS_FIELDS}
            if len(data) > LIMIT * 4:
                data = dict(list(data.items())[-LIMIT * 4:])
            _write_status(root, person, data)
    inbox_events.notify_member(root, who.id)
    return {**saved, **{item["id"]: item for item in legacy}}
