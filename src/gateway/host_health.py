"""常驻主机一侧的健康快照聚合器（Framework Review 6.3 / 11.5）。

将分散在主机本地状态目录里的运维信号收口为一份只读、无凭据、离线可算的健康快照，
同时供 ``GET /api/ops/heartbeats``（Desktop 概览/设置页）与 ``vc doctor`` 复用：

- 后台巡检状态（``scheduling/patrols``）：每项上次运行、上次成功、连续失败次数与最近错误类；
- 运维心跳（``scheduling/ops_heartbeats``）：外部定时任务（备份、恢复演练等）的 ok / failed / overdue；
- 通知投递积压（``scheduling/notices``）：未送达补发队列条数与安静时段暂存条数；
- 状态目录与主要台账体积：带边界的文件遍历（跳过符号链接、封顶遍历文件数），给出体积预警；
- 花费总闸状态（``llm/spending_cap``）：今日/本月用量与已配置上限（配置非法时显式标红，不静默忽略）。
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.gateway import audit as audit_ledger
from src.llm import failover as llm_failover, spending_cap, usage_ledger
from src.memory import telemetry as memory_telemetry
from src.scheduling import notices, ops_heartbeats, patrols
from src.utils.state_dir import state_dir

STATE_DIR_WARN_BYTES = 100 * 1024 * 1024   # 状态目录超过 100 MiB 预警
LEDGER_WARN_BYTES = 20 * 1024 * 1024       # 单项台账超过 20 MiB 预警
PATROL_ERROR_FAILURES = 3                  # 巡检连续失败 >= 3 次升级为 error
_MAX_WALK_FILES = 50_000


def _safe_file_bytes(path: Path) -> int:
    try:
        if path.is_symlink() or not path.is_file():
            return 0
        return int(path.stat().st_size)
    except OSError:
        return 0


def _bounded_tree_bytes(base: Path, *, max_files: int = _MAX_WALK_FILES) -> Tuple[int, int, bool]:
    """统计目录总字节数与文件数；不跟随符号链接，超过 ``max_files`` 及时止损并返回 truncated=True。"""
    try:
        if base.is_symlink() or not base.is_dir():
            return 0, 0, False
    except OSError:
        return 0, 0, False
    total = 0
    files = 0
    truncated = False
    stack: List[Path] = [base]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            files += 1
                            if files > max_files:
                                truncated = True
                                return total, max_files, True
                            total += int(entry.stat(follow_symlinks=False).st_size)
                    except OSError:
                        continue
        except OSError:
            continue
    return total, files, truncated


def _patrol_summary(root: str) -> Dict[str, Any]:
    records = patrols.load_records(root)
    items: List[Dict[str, Any]] = []
    failing = 0
    severe = 0
    for name in sorted(records):
        row = records.get(name) or {}
        failures = int(row.get("failures") or 0)
        if failures > 0:
            failing += 1
        if failures >= PATROL_ERROR_FAILURES:
            severe += 1
        items.append({
            "name": name,
            "lastRun": row.get("last_run"),
            "lastOk": row.get("last_ok"),
            "lastStatus": row.get("last_status"),
            "failures": failures,
            "lastError": row.get("last_error"),
        })
    return {"total": len(items), "failing": failing, "severe": severe, "items": items}


def _heartbeat_summary(root: str, now: datetime) -> Dict[str, Any]:
    rows = ops_heartbeats.status_rows(root, now=now)
    ok_count = sum(1 for row in rows if row.get("status") == "ok")
    failed_count = sum(1 for row in rows if row.get("status") == "failed")
    overdue_count = sum(1 for row in rows if row.get("status") == "overdue")
    return {
        "total": len(rows),
        "ok": ok_count,
        "failed": failed_count,
        "overdue": overdue_count,
        "items": rows,
    }


def _storage_summary(root: str) -> Dict[str, Any]:
    base = state_dir(root)
    state_bytes, file_count, truncated = _bounded_tree_bytes(base)
    tasks_bytes, _, _ = _bounded_tree_bytes(base / "tasks")
    members_bytes, _, _ = _bounded_tree_bytes(base / "members")
    logs_bytes, _, _ = _bounded_tree_bytes(base / "logs")
    audit_archive_bytes, _, _ = _bounded_tree_bytes(base / "audit-archive")
    ledgers: Dict[str, int] = {
        "tasks": tasks_bytes,
        "logs": logs_bytes,
        "audit": _safe_file_bytes(base / "audit.log") + audit_archive_bytes,
        "sessions": _safe_file_bytes(base / "sessions.db"),
        "members": members_bytes,
        "usage": _safe_file_bytes(usage_ledger._path()),
    }
    oversized = sorted(name for name, size in ledgers.items() if size >= LEDGER_WARN_BYTES)
    return {
        "stateDirBytes": state_bytes,
        "stateDirFiles": file_count,
        "truncated": truncated,
        "stateDirWarn": state_bytes >= STATE_DIR_WARN_BYTES,
        "ledgers": ledgers,
        "oversizedLedgers": oversized,
    }


def _spending_summary(root: str, now: datetime) -> Dict[str, Any]:
    try:
        info = spending_cap.spending_status(root=root, today=now.date())
    except spending_cap.SpendingCapExceeded as error:
        return {"status": "error", "active": True, "error": str(error)}
    except (OSError, ValueError) as error:
        return {"status": "error", "active": False, "error": f"{type(error).__name__}: {error}"}
    limits = info.get("limits") or {}
    active = any(value is not None for value in limits.values())
    return {"status": "ok", "active": active, **info}


def snapshot(root: str, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """返回常驻主机此刻的只读健康快照。绝不写状态、绝不推通知、绝不返回凭据。"""
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    patrol_info = _patrol_summary(root)
    heartbeat_info = _heartbeat_summary(root, moment)
    undelivered = notices.pending_undelivered_count(root)
    quiet_held = notices.held_quiet_count(root)
    storage_info = _storage_summary(root)
    spending_info = _spending_summary(root, moment)
    failover_info = llm_failover.failover_status()
    audit_info = audit_ledger.audit_health(root)
    memory_metrics = memory_telemetry.snapshot(root)

    warnings: List[str] = []
    has_error = False

    if audit_info.get("consecutiveFailures", 0) > 0:
        has_error = True
        err_detail = audit_info.get("lastError") or "写入失败"
        warnings.append(
            f"审计日志连续写入失败（{audit_info['consecutiveFailures']} 次：{err_detail}）"
        )

    if failover_info.get("circuitOpen"):
        rem = int(failover_info.get("cooldownRemainingSec") or 0)
        warnings.append(f"主模型端点连续失败，当前已切至备用端点（剩余冷却 {rem}s）")

    if spending_info.get("status") == "error":
        has_error = True
        warnings.append(f"花费总闸异常：{spending_info.get('error') or '配置或台账不可读'}")
    if heartbeat_info["failed"] > 0:
        has_error = True
        failed_names = "、".join(
            str(row["source"]) for row in heartbeat_info["items"] if row.get("status") == "failed"
        )
        warnings.append(f"运维心跳失败（{heartbeat_info['failed']} 项：{failed_names}）")
    if heartbeat_info["overdue"] > 0:
        has_error = True
        overdue_names = "、".join(
            str(row["source"]) for row in heartbeat_info["items"] if row.get("status") == "overdue"
        )
        warnings.append(f"运维心跳超时（{heartbeat_info['overdue']} 项：{overdue_names}）")
    if patrol_info["severe"] > 0:
        has_error = True
        severe_names = "、".join(
            str(item["name"]) for item in patrol_info["items"] if item["failures"] >= PATROL_ERROR_FAILURES
        )
        warnings.append(f"后台巡检连续失败 ≥{PATROL_ERROR_FAILURES} 次（{severe_names}）")
    elif patrol_info["failing"] > 0:
        failing_names = "、".join(
            str(item["name"]) for item in patrol_info["items"] if item["failures"] > 0
        )
        warnings.append(f"后台巡检最近失败（{patrol_info['failing']} 项：{failing_names}）")
    if undelivered > 0:
        warnings.append(f"有 {undelivered} 条通知尚未送达（待补发）")
    if storage_info["stateDirWarn"]:
        mb = storage_info["stateDirBytes"] / (1024 * 1024)
        warnings.append(f"状态目录体积偏大（{mb:.1f} MiB）")
    if storage_info["oversizedLedgers"]:
        warnings.append(f"台账体积偏大（{'、'.join(storage_info['oversizedLedgers'])}）")

    status = "error" if has_error else ("degraded" if warnings else "ok")
    return {
        "status": status,
        "checkedAt": moment.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "patrols": patrol_info,
        "heartbeats": heartbeat_info,
        "notifications": {
            "undelivered": undelivered,
            "quietHeld": quiet_held,
        },
        "storage": storage_info,
        "spendingCap": spending_info,
        "llmFailover": failover_info,
        "audit": audit_info,
        "memoryMetrics": memory_metrics,
        "warnings": warnings,
    }


def format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KiB"
    return f"{num_bytes / (1024 * 1024):.1f} MiB"
