"""收件箱的「@我」（ADR-032 第 2 步补完）：团队频道里别人 @ 了你的那些消息。

- 只认登记过的用户名，按整词匹配 ``@用户名``：用户名在家里唯一（``profile_preferences`` 的登记），
  所以不是按名字相似去猜；用户名前后是字母、数字、``_``、``-``、``.`` 的不算（``me@x.com`` 不是 @me）。
- 只看他此刻已加入、没归档的频道（频道自己的 ``search`` 定的范围），离开频道就不再出现。
- 自己发的不算；只看最近 ``DAYS`` 天、最多 ``LIMIT`` 条。
- 已读：在收件箱里标过，或者他在那个频道里读到过这条之后（频道的读到位置）。
  完成、推迟按人存一小份状态：``<家的状态目录>/members/inbox/<人>.mentions.json``，只有消息 id 和时间。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.utils.state_dir import ensure_state_gitignore, state_dir
from src.web import app_views as views
from src.workflow.members.registry import is_member_id

DAYS = 14
LIMIT = 50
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


def _token(handle: str) -> re.Pattern[str]:
    return re.compile(r"(?<![\w.\-])@" + re.escape(handle) + r"(?![\w\-])", re.IGNORECASE)


def _path(root: str, person: str) -> Path:
    return state_dir(root) / "members" / "inbox" / f"{person}.mentions.json"


def _read_status(root: str, person: str) -> Dict[str, Dict[str, Any]]:
    path = _path(root, person)
    if path.is_symlink():
        raise MentionsUnavailable("「@我」的状态路径无效")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (UnicodeError, ValueError) as error:
        raise MentionsUnavailable("「@我」的状态记录损坏") from error
    if not isinstance(data, dict) or len(data) > LIMIT * 4 or any(
            not isinstance(row, dict) or set(row) != set(_STATUS_FIELDS)
            or any(value is not None and not isinstance(value, str) for value in row.values())
            for row in data.values()):
        raise MentionsUnavailable("「@我」的状态记录无效")
    return data


def _write_status(root: str, person: str, data: Dict[str, Dict[str, Any]]) -> None:
    ensure_state_gitignore(root)
    path = _path(root, person)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".mentions-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(data, output, ensure_ascii=False)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def notice_id(message_id: str) -> str:
    return views._id("mention", message_id)


def items(root: str, who) -> List[Dict[str, Any]]:
    """他现在的「@我」条目，收件箱的条目形状。频道读不出来时抛 MentionsUnavailable。"""
    from src.web import app_channels
    person, handle = _person(who), handle_of(root, who)
    if person is None or handle is None:
        return []
    service = app_channels.channels(root)
    since = (datetime.now(timezone.utc) - timedelta(days=DAYS)).isoformat()
    try:
        hits = service.search(who, "@" + handle, after=since, limit=LIMIT)
        read_up_to = {row["id"]: row.get("lastReadAt") for row in service.list(who)}
    except Exception as error:  # noqa: BLE001 —— 频道读不出来：整块报不可用，不当成没人 @ 你
        raise MentionsUnavailable("团队频道暂时读不出来") from error
    token = _token(handle)
    with _LOCK:
        status = _read_status(root, person)
    rows = []
    for hit in hits:
        message = hit["message"]
        author = message.get("author") or {}
        if author == {"type": "person", "id": who.id} or not token.search(str(message.get("body") or "")):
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
    return rows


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
