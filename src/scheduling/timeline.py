"""动态时间线（ADR-012 阶段 A）：把常驻助理做过、正在做、等你处理的事按时间排成一条线。

Desktop 的「动态」读这一份（手机的动态页已按 ADR-034 删除）。
**只读汇总、零新状态**——数据都来自已有的台账：

| 种类 | 来源 |
| --- | --- |
| ``notice`` | 通知台账（推给你的每一条） |
| ``change`` | 撤销日志（我替你做了什么，可撤销的带 ``undo``） |

任务单、自动审核和目标的「暂停自动推进」随派活台账按 ADR-034 第 3 批删除（2026-12-05）；
Codex 动作与进展随 Codex 监管按 ADR-035 删除（同日）。

每条：``{id, at, kind, title, detail, status, tainted, actions}``；``actions`` 只是界面提示，真正执行仍走
各自原有的接口与签名 / 确认。坏行、读不到的来源跳过，不让一个来源拖垮整条线。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

_MAX = 200


def _when(value: Any) -> Optional[str]:
    """各台账的时间格式不一：统一成带时区的 ISO（UTC）；读不出就丢掉这条。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value) / (1000 if value > 1e12 else 1), timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return moment.astimezone(timezone.utc).isoformat()


def _item(item_id: str, at: Any, kind: str, title: str, *, detail: str = "", status: str = "",
          tainted: bool = False, actions: Optional[List[dict]] = None) -> Optional[dict]:
    moment = _when(at)
    if moment is None:
        return None
    return {"id": f"{kind}:{item_id}", "at": moment, "kind": kind, "title": " ".join(str(title).split())[:160],
            "detail": str(detail or "")[:400], "status": status, "tainted": bool(tainted), "actions": actions or []}


def _identity(row: dict) -> str:
    return hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]


def _notices(root: str, limit: int) -> List[dict]:
    from src.scheduling.notices import load_notices
    out = []
    for row in load_notices(root, limit=_MAX, strict=True):
        if not isinstance(row, dict):
            continue
        text = str(row.get("text") or "")
        first, _, rest = text.partition("\n")
        out.append(_item(_identity(row), row.get("ts"), "notice", first, detail=rest,
                         status={"assistant": "助理", "scheduler": "定时通知", "goal-advancer": "目标推进（已停用）"}.get(str(row.get("source")), "通知")))
    return [item for item in out if item][:limit]


def _changes(root: str, limit: int) -> List[dict]:
    from src.agents import undo_log
    out = []
    for op in undo_log.recent(root, limit=limit):
        actions = [{"type": "undo", "id": op.get("id")}] if op.get("status") == "done" else []
        out.append(_item(str(op.get("id")), op.get("ts"), "change", str(op.get("summary") or op.get("action") or ""),
                         detail="；".join(filter(None, [str(op.get("undo_detail") or ""), *map(str, op.get("not_recallable") or [])])),
                         status={"done": "可撤销", "undoing": "正在撤销", "undone": "已撤销", "failed": "撤销没成功，请核对"}.get(str(op.get("status")), "待核对"),
                         tainted=bool(op.get("tainted")), actions=actions))
    return [item for item in out if item]


def build(root: str, *, limit: int = 60, now: Optional[datetime] = None) -> Dict[str, Any]:
    """汇总成一条线（新的在前）。``limit`` 1–200。读不到的来源记进 ``unavailable``，不报错。"""
    limit = max(1, min(_MAX, int(limit)))
    now = now or datetime.now(timezone.utc)
    items: List[dict] = []
    unavailable: List[str] = []
    for name, reader in (("notices", lambda: _notices(root, limit)), ("changes", lambda: _changes(root, limit))):
        try:
            items.extend(reader())
        except Exception:  # noqa: BLE001 —— 一个来源坏了只标出来，不拖垮整条线
            unavailable.append(name)
    items = list({item["id"]: item for item in items}.values())
    items.sort(key=lambda item: item["at"], reverse=True)
    return {"items": items[:limit], "unavailable": unavailable, "generated_at": now.isoformat()}
