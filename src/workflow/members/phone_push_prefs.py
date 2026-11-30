"""成员自己的手机推送设置（ADR-033 第 5 条）：哪几类推、安静时段。存在他自己的个人空间里。

- 等他处理的（他要批准的、他发起的任务卡住或失败）不在这里：那几类必须提醒，一直推，也不受安静时段影响。
- 可以开关的三类：``replies``（他交给 agent 的事有了结果）、``mentions``（@他和发给他的私信）、
  ``briefs``（他的私人助理写的早晚报，默认关：Desktop 上已经能看到）。
- 安静时段按这台服务器的时间算，可以跨夜；首尾相同算没设。所有者的安静时段（``VORTOONE_QUIET_HOURS``）只管所有者。
"""
from __future__ import annotations

import re
import threading
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from src.utils.state_dir import state_dir
from src.workflow.members import person_store as store
from src.workflow.members.personal_space import space_root

CATEGORIES: Tuple[str, ...] = ("replies", "mentions", "briefs")
DEFAULT_OFF: Tuple[str, ...] = ("briefs",)
_TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
_LOCK = threading.Lock()


class PrefsDamaged(ValueError):
    """设置文件读不出来。不回到默认值（那会悄悄打开他关掉的类别）。"""


def _path(root: str, member_id: str):
    return state_dir(space_root(root, member_id)) / "phone_push.json"


def _check(data: Any) -> Dict[str, Any]:
    if not isinstance(data, dict) or set(data) - {"off", "quiet"}:
        raise PrefsDamaged("推送设置读不出来")
    off = data.get("off", list(DEFAULT_OFF))
    quiet = data.get("quiet")
    if not isinstance(off, list) or any(item not in CATEGORIES for item in off):
        raise PrefsDamaged("推送设置读不出来")
    if quiet is not None and (not isinstance(quiet, dict) or set(quiet) != {"start", "end"}
                              or not all(isinstance(quiet[k], str) and _TIME.fullmatch(quiet[k]) for k in quiet)):
        raise PrefsDamaged("推送设置读不出来")
    return {"off": sorted(set(off)), "quiet": quiet}


def _load(root: str, member_id: str) -> Dict[str, Any]:
    path = _path(root, member_id)
    try:
        data = store.read_private_json(
            path,
            default={"off": list(DEFAULT_OFF), "quiet": None},
            ancestors=(path.parent,),
            invalid_path_message="推送设置读不出来",
            damaged_message="推送设置读不出来",
        )
    except store.PersonStoreError as error:
        raise PrefsDamaged("推送设置读不出来") from error
    return _check(data)


def _save(root: str, member_id: str, data: Dict[str, Any]) -> None:
    path = _path(root, member_id)
    try:
        store.write_private_json(
            space_root(root, member_id),
            path,
            data,
            prefix=".phone-push-",
            ancestors=(path.parent,),
            ensure_ascii=True,
            invalid_path_message="推送设置读不出来",
        )
    except store.PersonStoreError as error:
        raise PrefsDamaged("推送设置读不出来") from error


def view(root: str, member_id: str) -> Dict[str, Any]:
    """``{"categories": {类别: 开不开}, "quiet": {"start", "end"} 或 None}``。"""
    with _LOCK:
        data = _load(root, member_id)
    return {"categories": {name: name not in data["off"] for name in CATEGORIES}, "quiet": data["quiet"]}


def set_category(root: str, member_id: str, category: str, on: bool) -> Dict[str, Any]:
    if category not in CATEGORIES or type(on) is not bool:
        raise ValueError("不支持的推送类别")
    with _LOCK:
        data = _load(root, member_id)
        off = set(data["off"])
        (off.discard if on else off.add)(category)
        data["off"] = sorted(off)
        _save(root, member_id, data)
    return view(root, member_id)


def set_quiet(root: str, member_id: str, quiet: Optional[Dict[str, str]]) -> Dict[str, Any]:
    """``None`` 是不设安静时段；首尾相同也当作不设（宁可照常推，也别静默吞掉）。"""
    if quiet is not None:
        if (not isinstance(quiet, dict) or set(quiet) != {"start", "end"}
                or not all(isinstance(quiet[k], str) and _TIME.fullmatch(quiet[k]) for k in quiet)):
            raise ValueError("安静时段要写成 HH:MM")
        if quiet["start"] == quiet["end"]:
            quiet = None
    with _LOCK:
        data = _load(root, member_id)
        data["quiet"] = None if quiet is None else {"start": quiet["start"], "end": quiet["end"]}
        _save(root, member_id, data)
    return view(root, member_id)


def _minutes(text: str) -> int:
    hour, minute = text.split(":")
    return int(hour) * 60 + int(minute)


def in_quiet(quiet: Optional[Dict[str, str]], now: datetime) -> bool:
    if not quiet:
        return False
    start, end = _minutes(quiet["start"]), _minutes(quiet["end"])
    if start == end:
        return False
    local = now.astimezone()
    current = local.hour * 60 + local.minute
    return start <= current < end if start < end else (current >= start or current < end)


__all__ = ["CATEGORIES", "DEFAULT_OFF", "PrefsDamaged", "in_quiet", "set_category", "set_quiet", "view"]
