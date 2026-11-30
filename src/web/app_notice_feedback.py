"""收件箱里所有者对一条通知的提醒反馈（ADR-032 6.6：校准决策模型用的标注）。

两种：``less``「这类不用提醒我」、``sooner``「应该早点告诉我」；再点一次撤回（``None``）。
只记反馈本身和这条通知正文的指纹（与影子记录里的同一种指纹，见 ``scheduling/decision_shadow.text_hash``），
不改变任何提醒——它只用来和决策模型的影子记录对照。存在 ``<状态目录>/logs/notice_feedback.json``，最多 ``KEEP`` 条。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from src.scheduling.decision_shadow import text_hash
from src.utils.state_dir import ensure_state_gitignore, state_dir

VALUES = ("less", "sooner")
KEEP = 1_000
_LOCK = threading.Lock()


class FeedbackUnavailable(RuntimeError):
    pass


def _path(root: str) -> Path:
    return state_dir(root) / "logs" / "notice_feedback.json"


def read(root: str) -> Dict[str, Dict[str, Any]]:
    path = _path(root)
    if path.is_symlink():
        raise FeedbackUnavailable("反馈记录路径无效")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (UnicodeError, ValueError) as error:
        raise FeedbackUnavailable("反馈记录损坏") from error
    if not isinstance(data, dict) or any(not isinstance(row, dict) or row.get("value") not in VALUES
                                         for row in data.values()):
        raise FeedbackUnavailable("反馈记录无效")
    return data


def _write(root: str, data: Dict[str, Dict[str, Any]]) -> None:
    ensure_state_gitignore(root)
    path = _path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".notice-feedback-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(data, output, ensure_ascii=False)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def record(root: str, notice_id: str, value: Optional[str], text: str) -> Optional[str]:
    """记下（或撤回）这条通知的反馈，返回现在的值。"""
    if value is not None and value not in VALUES:
        raise ValueError("反馈只能是 less、sooner 或撤回")
    with _LOCK:
        data = read(root)
        if value is None:
            data.pop(notice_id, None)
        else:
            data.pop(notice_id, None)
            data[notice_id] = {"value": value, "textHash": text_hash(text),
                               "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        _write(root, dict(list(data.items())[-KEEP:]))
    return value
