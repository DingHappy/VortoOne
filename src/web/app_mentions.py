"""从团队频道和看板投影收件箱条目（ADR-032）：频道提及、未读私聊和分给你的 Muse 验收结果。

- 只认登记过的用户名，按整词匹配 ``@用户名``：用户名在家里唯一（``profile_preferences`` 的登记），
  所以不是按名字相似去猜；用户名前后是字母、数字、``_``、``-``、``.`` 的不算（``me@x.com`` 不是 @me）。
- ``@所有人`` 这类群体提及（各语言的词与界面 ``everyone.ts`` 一致）也算，但只在发的人持有「提及所有人」
  权限时才算：没有这个权限的人打 ``@所有人``，不会出现在任何人的「@我」里。
- 成员之间的私聊：有他没读的消息就出一条（界面把私聊算在「@我」里）；读了私聊就不再出现。
- 只看他此刻已加入、没归档的频道（频道自己的 ``search`` 定的范围），离开频道就不再出现。
- 自己发的不算；只看最近 ``DAYS`` 天、最多 ``LIMIT`` 条。
- 已读：在收件箱里标过，或者他在那个频道里读到过这条之后（频道的读到位置）。
  完成、推迟按人存一小份状态：``<家的状态目录>/members/inbox/<人>.mentions.json``，只有消息 id 和时间。
"""
from __future__ import annotations

import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.agents import identity_groups as rules
from src.web import app_views as views
from src.workflow.board.store import Board, BoardError
from src.workflow.members import inbox_events
from src.workflow.members import person_store as store
from src.workflow.members.channel_history import AGENT_AUTHOR
from src.workflow.members.registry import Damaged, Missing, Refused, is_member_id

DAYS = 14
LIMIT = 50
SCAN = 200            # 一次最多看最近这么多条带 @ 的消息，再在代码里按整词筛
# 与 frontend/packages/i18n/src/everyone.ts 的 EVERYONE_WORD 一致：任何语言的词对任何人都有效
EVERYONE_WORDS = ("everyone", "todos", "tous", "alle", "tutti", "iedereen", "全員", "모두", "所有人", "semua",
                  "herkes", "wszyscy", "все")
MENTION_EVERYONE = "chat.mention_everyone"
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


def _token(*words: str) -> re.Pattern[str]:
    alternatives = "|".join(re.escape(word) for word in words)
    return re.compile(r"(?<![\w.\-])@(?:" + alternatives + r")(?![\w\-])", re.IGNORECASE)


def _may_mention_everyone(root: str):
    """发消息的人有没有「提及所有人」权限：所有者有；成员按他现在的身份组算。读不出登记就当没有。"""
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
        return member is not None and rules.has(MENTION_EVERYONE, member.get("groups") or [], posts)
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


def _muse_reviews(root, who, status):
    from src.web import app_channels
    from src.web.app_personal_muse_channel import EXTERNAL_MUSE_ID

    board = Board(root)
    if not board.path.exists():
        return []
    service = app_channels.channels(root)
    with service.registry.while_actor_current(who) as state:
        owner, held = service.registry._actor(state, who)
        if not rules.has("material.edit", held, service.registry._posts(state), owner=owner):
            return []
        readable = [key for key, channel in state["channels"].items()
                    if not channel["archived"] and service._access(state, who, channel).joined]
        reviews = board.personal_muse_reviews(who.id, readable, limit=LIMIT)
        if not reviews:
            return []
        items = []
        with service.history.database() as history:
            for review in reviews:
                try:
                    message = service.history.find(history, review["channel_id"], review["reply_id"])
                except Missing:
                    continue
                if message["author"] != AGENT_AUTHOR + EXTERNAL_MUSE_ID or message["thread"] != review["thread_id"]:
                    continue
                reply_id, stamp = review["reply_id"], message["created"]
                mark = status.get(reply_id, {})
                items.append({"id": notice_id(reply_id), "kind": "issue_status", "waiting": False,
                              "actors": [{"type": "agent", "id": EXTERNAL_MUSE_ID}], "count": 1,
                              "source": {"channelId": review["channel_id"], "issueId": review["issue_id"],
                                         "issueNumber": review["issue_number"]},
                              "latest": {"statusTo": "in_review"}, "readAt": mark.get("readAt"),
                              "doneAt": mark.get("doneAt"), "snoozedUntil": mark.get("snoozedUntil"),
                              "createdAt": stamp, "updatedAt": stamp, "_message": reply_id})
        return items


def items(root: str, who) -> List[Dict[str, Any]]:
    """他现在的「@我」条目，收件箱的条目形状。频道读不出来时抛 MentionsUnavailable。"""
    from src.web import app_channels
    person, handle = _person(who), handle_of(root, who)
    if person is None or handle is None:
        return []
    service = app_channels.channels(root)
    since = (datetime.now(timezone.utc) - timedelta(days=DAYS)).isoformat()
    try:
        hits = service.search(who, "@", after=since, limit=SCAN)
        read_up_to = {row["id"]: row.get("lastReadAt") for row in service.list(who)}
        dms = app_channels.person_dms(root).list(who)
    except Exception as error:  # noqa: BLE001 —— 频道读不出来：整块报不可用，不当成没人 @ 你
        raise MentionsUnavailable("团队频道暂时读不出来") from error
    direct, everyone = _token(handle), _token(*EVERYONE_WORDS)
    may_mention_everyone = _may_mention_everyone(root)
    with _LOCK:
        status = _read_status(root, person)
    rows = []
    for hit in hits:
        message = hit["message"]
        author = message.get("author") or {}
        body = str(message.get("body") or "")
        if author == {"type": "person", "id": who.id}:
            continue
        group = author.get("type") == "person" and everyone.search(body) and may_mention_everyone(author.get("id"))
        if not direct.search(body) and not group:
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
    try:
        reviews = _muse_reviews(root, who, status)
    except (BoardError, sqlite3.Error, Damaged, Refused, OSError):
        return rows  # 看板不可用时，其他频道提及和私聊仍可读。
    reviewed = {item["id"] for item in reviews}
    return [item for item in rows if item["id"] not in reviewed] + reviews


def public(item: Dict[str, Any]) -> Dict[str, Any]:
    return {key: value for key, value in item.items() if not key.startswith("_")}


def save(root: str, who, changed: List[Dict[str, Any]]) -> None:
    """把这几条「@我」的已读/完成/推迟存下来（按人一份，只留最近的）。"""
    person = _person(who)
    if person is None or not changed:
        return
    with _LOCK:
        data = _read_status(root, person)
        for item in changed:
            data[item["_message"]] = {field: item[field] for field in _STATUS_FIELDS}
        if len(data) > LIMIT * 4:
            data = dict(list(data.items())[-LIMIT * 4:])
        _write_status(root, person, data)
    if who is not None and who.is_member and is_member_id(who.id):
        inbox_events.notify_member(root, who.id)
