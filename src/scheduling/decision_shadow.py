"""决策模型的影子运行（ADR-032 第 4、5 步）：模型照常给出判断，实际仍按规则执行，两者都记下来对比。

现在只接了一个决策点：后台任务通知的提醒级别（立即提醒 / 进摘要 / 只留记录）。

- 规则：现在所有要推的通知都立即提醒（与之前完全一样）。待批准、额度用完、失败、中断是底线，固定立即提醒，
  **不问模型**；只有普通结果（完成、交回汇报）才问。
- 只问所有者那一路：成员的事项要成员自己同意才送进决策模型（设计 A9），现在没有这个开关，所以不送。
- 送进去的只有代码拼好的那一句通知（推到手机、IM 上的同一句），不送任务正文和结果。
- 每天最多 ``DAILY_LIMIT`` 次（``VORTOONE_DECISIONS_DAILY`` 可改），到了就只用规则。
- 记录在 ``<状态目录>/logs/decision_shadow.jsonl``，最多 ``KEEP`` 条；只写，不读回来影响任何决定。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from src.utils.state_dir import state_dir

logger = logging.getLogger(__name__)

POINT = "notice_level"
LEVELS = ("immediate", "digest", "record")
KEEP = 2_000
DAILY_LIMIT = 50
_LOCK = threading.Lock()
_INSTRUCTIONS = ("这是一条要告诉空间所有者的后台任务通知。判断它对他的打扰程度应当是："
                 "immediate=现在就推到手机；digest=放进下一次摘要；record=只留在记录里，不主动提醒。")


def text_hash(text: str) -> str:
    """通知正文的指纹：影子记录和收件箱反馈各记一份，靠它对上同一条通知（空白差异不算两条）。"""
    return hashlib.sha256("".join(str(text).split()).encode("utf-8")).hexdigest()[:16]


def rule_level(task: Any) -> tuple[str, bool]:
    """（规则给的级别，是不是底线）。底线事项不问模型。"""
    status = getattr(task, "status", "")
    return "immediate", status in {"blocked", "failed", "interrupted"}


def _path(root: str):
    return state_dir(root) / "logs" / "decision_shadow.jsonl"


def _daily_limit() -> int:
    try:
        return max(0, int(os.getenv("VORTOONE_DECISIONS_DAILY", str(DAILY_LIMIT))))
    except ValueError:
        return DAILY_LIMIT


def _today_rows(root: str) -> int:
    today = datetime.now(timezone.utc).date().isoformat()
    try:
        lines = _path(root).read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0
    return sum(1 for line in lines if f'"day": "{today}"' in line)


def record(root: str, entry: Dict[str, Any]) -> None:
    path = _path(root)
    with _LOCK:
        try:
            lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
            lines.append(json.dumps(entry, ensure_ascii=False))
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_text("\n".join(lines[-KEEP:]) + "\n", encoding="utf-8")
            temporary.replace(path)
        except OSError:
            logger.warning("决策模型的影子记录没能保存")


async def shadow_notice(root: str, task: Any, text: str) -> Optional[Dict[str, Any]]:
    """问一次模型这条通知该怎么提醒，和规则一起记下来。返回记下的那一条；没问就是 None。不改变任何推送。"""
    from src.llm.decisions import Choice, configured_client, dumps_answers
    rule, floor = rule_level(task)
    if floor:
        return None
    client = configured_client(root)
    if client is None:
        return None
    with _LOCK:
        if _today_rows(root) >= _daily_limit():
            return None
    question = Choice("level", _INSTRUCTIONS, LEVELS)
    answers = await client.decide(text, [question])
    now = datetime.now(timezone.utc)
    entry = {"day": now.date().isoformat(), "at": now.isoformat(timespec="seconds"), "point": POINT,
             "task": getattr(task, "id", ""), "status": getattr(task, "status", ""), "textHash": text_hash(text),
             "rule": rule,
             "model": client.model, "answer": dumps_answers(answers)}
    record(root, entry)
    return entry
