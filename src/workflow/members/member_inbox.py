"""成员自己的收件箱（ADR-032 第 3 条）：一人一份，所有者和别的成员都读不到。

所有者沿用原来的通知台账（``scheduling/notices.py``）。成员的放在
``<状态目录>/members/inbox/<成员 id>.json``，每人一个文件：一个人刷屏不会挤掉别人的记录。

- 只有代码拼好的短句进来（``task_notices``），不存任务正文、结果或别人的发言。
- ``key`` 保证同一件事同一个状态只记一次；最多保留 ``MAX_ITEMS`` 条，旧的先丢。
- 读写都只按成员 id 定位，不按目录名猜归属；id 必须是登记处的成员 id 格式。
- 成员被移出空间时整份删除（``discard``）。
"""
from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, TypeVar

from src.workflow.members import inbox_events
from src.workflow.members import person_store as store

MAX_ITEMS = 200
OWN_ASSISTANT = "personal"     # agent 字段写这个：这条是他自己的私人助理发的（如早晚报），不是哪个团队 agent
_STATUS_FIELDS = ("readAt", "doneAt", "snoozedUntil")
_FIELDS = {"id", "key", "ts", "text", "task", "agent", "codexSession", "inChannel", *_STATUS_FIELDS}
_LOCK = threading.Lock()

T = TypeVar("T")


class InboxDamaged(ValueError):
    """收件箱文件读不出来或内容不合规矩。停下报错，不当成空的覆盖掉。"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _path(root: str, member_id: str) -> Path:
    try:
        return store.member_inbox_file(root, member_id)
    except store.PersonStoreError as error:
        raise ValueError("不是成员 id") from error


def _ancestors(root: str) -> tuple[Path, Path]:
    return (store.members_root(root), store.inbox_root(root))


def _optional_text(value: Any) -> bool:
    return value is None or isinstance(value, str)


def _valid(row: Any) -> bool:
    return (isinstance(row, dict) and set(row) == _FIELDS
            and all(isinstance(row[name], str) and row[name] for name in ("id", "key", "ts", "text", "task", "agent"))
            and _optional_text(row["codexSession"]) and isinstance(row["inChannel"], bool)
            and all(_optional_text(row[name]) for name in _STATUS_FIELDS))


def _load(root: str, path: Path) -> List[Dict[str, Any]]:
    try:
        data = store.read_private_json(
            path,
            default=[],
            ancestors=_ancestors(root),
            invalid_path_message="收件箱路径无效",
            damaged_message="收件箱记录损坏",
        )
    except store.PersonStoreError as error:
        raise InboxDamaged(str(error)) from error
    if not isinstance(data, list) or len(data) > MAX_ITEMS or not all(_valid(row) for row in data):
        raise InboxDamaged("收件箱记录无效")
    return data


def _save(root: str, path: Path, rows: List[Dict[str, Any]]) -> None:
    try:
        store.write_private_json(
            root,
            path,
            rows,
            prefix=".inbox-",
            ancestors=_ancestors(root),
            ensure_ascii=False,
            invalid_path_message="收件箱路径无效",
        )
    except store.PersonStoreError as error:
        raise InboxDamaged(str(error)) from error


def record(root: str, member_id: str, *, key: str, text: str, task: str, agent: str,
           codex_session: Optional[str] = None, in_channel: bool = False) -> bool:
    """记一条；同一个 key 已经记过就返回 False。"""
    path = _path(root, member_id)
    with _LOCK:
        rows = _load(root, path)
        if any(row["key"] == key for row in rows):
            return False
        rows.append({"id": uuid.uuid4().hex, "key": key, "ts": _now(), "text": text, "task": task,
                     "agent": agent, "codexSession": codex_session, "inChannel": in_channel,
                     "readAt": None, "doneAt": None, "snoozedUntil": None})
        _save(root, path, rows[-MAX_ITEMS:])
    inbox_events.notify_member(root, member_id)
    return True


def has(root: str, member_id: str, key: str) -> bool:
    with _LOCK:
        return any(row["key"] == key for row in _load(root, _path(root, member_id)))


def rows(root: str, member_id: str) -> List[Dict[str, Any]]:
    with _LOCK:
        return [dict(row) for row in _load(root, _path(root, member_id))]


def change(root: str, member_id: str, apply: Callable[[List[Dict[str, Any]]], T]) -> T:
    """在锁内改已读/完成/推迟三个状态；其余字段改了也不会写回。"""
    path = _path(root, member_id)
    changed_flag = False
    with _LOCK:
        current = _load(root, path)
        working = [dict(row) for row in current]
        result = apply(working)
        updated = [{**row, **{name: changed[name] for name in _STATUS_FIELDS}}
                   for row, changed in zip(current, working)]
        if updated != current:
            _save(root, path, updated)
            changed_flag = True
    if changed_flag:
        inbox_events.notify_member(root, member_id)
    return result


def discard(root: str, member_id: str) -> None:
    path = _path(root, member_id)
    with _LOCK:
        try:
            store.check_no_symlinks((*_ancestors(root), path), message="收件箱路径无效")
        except store.PersonStoreError as error:
            raise InboxDamaged(str(error)) from error
        path.unlink(missing_ok=True)
    inbox_events.notify_member(root, member_id)
