"""成员的个人空间放在哪（ADR-032 第 4 条）。

每个成员一份：``<家的状态目录>/members/spaces/<成员 id>/``。成员的私人助理把这里当作自己的根目录，
记忆、事项、目标、聊天存盘都落在它自己的 ``.vortoone`` 下面，和所有者的、别的成员的互不相通。

- 只按登记处的成员 id 定位，不按名字或目录名猜；不认符号链接。
- 「对其他人不可见」指在产品里：管理这台机器的人能直接读磁盘，界面要如实说明（第一期不加密）。
- 成员被移出空间后，这份资料保留 ``KEEP_DAYS`` 天再整个删掉（主人 2026-11-30 定：照成员自注销的 7 天规则）；
  这期间不会再给这个成员 id 建个人空间。成员自己注销的，注销那 7 天已经等过，移出时直接删。
  到期删除由服务每小时那一轮清理做（与注销到期移出同一处）。
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

from src.utils.state_dir import state_dir
from src.workflow.members.registry import is_member_id


KEEP_DAYS = 7
_LOCK = threading.Lock()


class SpaceUnavailable(ValueError):
    """个人空间的目录不能用（不是成员 id、路径被换成了符号链接、这个成员已被移出）。"""


def _spaces(home: str) -> Path:
    return state_dir(home) / "members" / "spaces"


def _pending_path(home: str) -> Path:
    return _spaces(home) / ".pending-deletion.json"


def _read_pending(home: str) -> Dict[str, str]:
    path = _pending_path(home)
    if path.is_symlink():
        raise SpaceUnavailable("待删记录路径无效")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (UnicodeError, ValueError) as error:
        raise SpaceUnavailable("待删记录损坏") from error
    if not isinstance(data, dict) or any(not is_member_id(key) or not isinstance(value, str)
                                         for key, value in data.items()):
        raise SpaceUnavailable("待删记录无效")
    return data


def _write_pending(home: str, data: Dict[str, str]) -> None:
    path = _pending_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(data, output)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def space_root(home: str, member_id: str) -> str:
    """这个成员的个人空间根目录；不存在就建好。已被移出、等着删的成员拒绝。"""
    if not is_member_id(member_id):
        raise SpaceUnavailable("不是成员 id")
    with _LOCK:
        if member_id in _read_pending(home):
            raise SpaceUnavailable("这个成员已被移出空间")
    spaces = state_dir(home) / "members" / "spaces"
    for part in (state_dir(home) / "members", spaces):
        if part.is_symlink():
            raise SpaceUnavailable("个人空间路径无效")
    root = spaces / member_id
    if root.is_symlink():
        raise SpaceUnavailable("个人空间路径无效")
    root.mkdir(parents=True, exist_ok=True)
    if Path(root).resolve().parent != spaces.resolve():
        raise SpaceUnavailable("个人空间路径无效")
    return str(root)


def schedule_deletion(home: str, member_id: str, *, now: Optional[datetime] = None) -> None:
    """成员被移出时调用：记下移出的时间，KEEP_DAYS 天后由 ``purge_due`` 删掉。没有个人空间的人也记，挡住重建。"""
    if not is_member_id(member_id):
        raise SpaceUnavailable("不是成员 id")
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    with _LOCK:
        pending = _read_pending(home)
        pending.setdefault(member_id, stamp)
        _write_pending(home, pending)


def purge(home: str, member_id: str) -> bool:
    """现在就删掉这个成员的个人空间和他按人存的「@我」状态。返回删没删到东西。"""
    if not is_member_id(member_id):
        raise SpaceUnavailable("不是成员 id")
    root = _spaces(home) / member_id
    mentions = state_dir(home) / "members" / "inbox" / f"{member_id}.mentions.json"
    removed = False
    with _LOCK:
        if root.is_symlink():
            root.unlink()                     # 只删链接本身，不跟进去删别处
            removed = True
        elif root.exists():
            shutil.rmtree(root)
            removed = True
        if mentions.exists() and not mentions.is_symlink():
            mentions.unlink()
        # 待删记录留着：挡住给这个 id 重建个人空间（登记处已经没有这个人，这个 id 也不会再用）
    return removed


def purge_due(home: str, *, now: Optional[datetime] = None) -> List[str]:
    """删掉移出满 KEEP_DAYS 天的个人空间。返回这次删了谁。"""
    moment = now or datetime.now(timezone.utc)
    with _LOCK:
        pending = _read_pending(home)
    due = []
    for member_id, stamp in pending.items():
        try:
            removed_at = datetime.fromisoformat(stamp)
        except ValueError:
            continue
        if removed_at.tzinfo is None:
            removed_at = removed_at.replace(tzinfo=timezone.utc)
        if moment - removed_at >= timedelta(days=KEEP_DAYS) and (_spaces(home) / member_id).exists():
            purge(home, member_id)
            due.append(member_id)
    return due
