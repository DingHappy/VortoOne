"""异地备份的值班（docs/OFFSITE_BACKUP.md）：服务开着就每 10 分钟看一眼，该备份就备份、该演练就演练。

不依赖 IM：结果报进运维心跳（``ops_heartbeats``，来源 ``offsite-backup`` / ``offsite-drill``），失败、恢复和
「配置不全」都记进通知台账，Desktop 的通知里看得到；有 IM 时运维巡检会在该报没报时推送。

没开（没配或 ``VORTOONE_BACKUP_OFFSITE=off``）就什么都不做。
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime, timezone
from typing import List, Optional

logger = logging.getLogger(__name__)

SWEEP_SECONDS = 600
BACKUP_SOURCE = "offsite-backup"
DRILL_SOURCE = "offsite-drill"
_BACKUP_EXPECT_HOURS = 30
_DRILL_EXPECT_HOURS = 24 * 8


def _report(root: str, source: str, *, ok: bool, text: str, expect_hours: float) -> None:
    from src.scheduling import notices
    from src.scheduling.ops_heartbeats import record
    message = record(root, source, ok=ok, text=text, expect_hours=expect_hours)
    if message:
        notices.record_notice(root, message, source=f"ops:{source}")


def _tell_once(root: str, key: str, text: str) -> bool:
    """同一句话只记一次通知（配置不全这类会一直成立的事）。"""
    from src.scheduling import notices
    from src.workflow import offsite_backup
    if not offsite_backup.remember(root, key, text):
        return False
    if text:
        notices.record_notice(root, text, source=f"ops:{BACKUP_SOURCE}")
    return True


def run_due(root: str, now: Optional[datetime] = None) -> List[str]:
    """把到点的事做完，返回做了什么（给测试和日志看）。同步，会跑很久：调用方放到线程里。"""
    from src.workflow import offsite_backup as offsite
    now = now or datetime.now(timezone.utc)
    settings = offsite.settings()
    if settings["state"] == "incomplete":
        _tell_once(root, "problemNoticed", f"🟠 异地备份没跑：配置不全（{settings['problem']}）")
        return ["incomplete"]
    if settings["state"] != "on":
        return []
    _tell_once(root, "problemNoticed", "")
    done: List[str] = []
    if offsite.backup_due(offsite.load(root), now, settings["hour"]):
        try:
            made = offsite.backup(root, now=now)
        except offsite.OffsiteError as error:
            _report(root, BACKUP_SOURCE, ok=False, text=str(error), expect_hours=_BACKUP_EXPECT_HOURS)
            done.append("backup-failed")
        else:
            _report(root, BACKUP_SOURCE, ok=True, expect_hours=_BACKUP_EXPECT_HOURS,
                    text=f"传了一份 {made['bytes'] // (1024 * 1024)} MB，删了 {made['removed']} 份旧的")
            done.append("backup")
    if offsite.drill_due(offsite.load(root), now):
        try:
            checked = offsite.drill(root, now=now)
        except offsite.OffsiteError as error:
            _report(root, DRILL_SOURCE, ok=False, text=str(error), expect_hours=_DRILL_EXPECT_HOURS)
            done.append("drill-failed")
        else:
            _report(root, DRILL_SOURCE, ok=True, expect_hours=_DRILL_EXPECT_HOURS,
                    text=f"最新一份完整，存储里共 {checked['copies']} 份")
            done.append("drill")
    if offsite.full_drill_reminder_due(offsite.load(root), now):
        from src.scheduling import notices
        notices.record_notice(root, (
            "🔑 每月一次：在放着异地备份私钥的电脑上做一次完整恢复演练，确认备份真的能解开："
            "vortoone-runtime offsite-drill --private <私钥文件>（只核对，不动那台电脑上的家）"),
            source=f"ops:{BACKUP_SOURCE}")
        offsite.mark_reminded(root, now)
        done.append("reminded")
    return done


async def offsite_loop(root: str, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await asyncio.to_thread(run_due, root)
        except Exception:  # noqa: BLE001 —— 值班本身出错（读不出记录之类）：记日志，下一轮再看
            logger.warning("异地备份值班出错", exc_info=True)
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=SWEEP_SECONDS)
