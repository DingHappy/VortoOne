"""Shared, redacted audit ledger for every VortoOne client.

The ledger intentionally stores metadata, not tool payloads or results.  Desktop,
Web, TUI, and later remote clients may render the same JSONL stream without
turning it into a second secret store.

Rotation & health (Framework Review 8.13):
- Active writes always append to ``.vortoone/audit.log`` (preserving existing readers).
- When the calendar month rolls over (UTC ``YYYY-MM``) or ``audit.log`` reaches
  ``VORTOONE_AUDIT_MAX_BYTES`` (default 20 MiB), it is rotated into
  ``.vortoone/audit-archive/audit-YYYY-MM[.seq].log`` and archives older than
  ``VORTOONE_AUDIT_RETENTION_MONTHS`` (default 6 months) are pruned.
- Consecutive write failures are tracked per state root, reported in ``audit_health()``
  (surfaced in ``host_health``), and notify the owner once per outage streak.
- High-risk decisions (``deliver`` / ``irreversible``) are written durably and
  return ``False`` on failure so the kernel confirmation gate refuses execution.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import re
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from src.utils.state_dir import state_dir

logger = logging.getLogger(__name__)

_MAX_READ_BYTES = 2 * 1024 * 1024
_MAX_ENTRIES = 500
_MAX_TEXT = 360
_LOCK = threading.Lock()
_ARCHIVE_DIR = "audit-archive"
_ARCHIVE_RE = re.compile(r"^audit-(\d{4}-(?:0[1-9]|1[0-2]))(?:\.(\d+))?\.log$")
_MONTH_RE = re.compile(r"^(\d{4}-(?:0[1-9]|1[0-2]))")
DEFAULT_RETENTION_MONTHS = 6
# 保留期限的上下限（主人 2026-12-14 定）：最少 6 个月，国内网络安全法要求网络日志留存不少于六个月；最多 7 年。
RETENTION_MIN_MONTHS = 6
RETENTION_MAX_MONTHS = 84
_RETENTION_FILE = "audit-retention.json"
DEFAULT_MAX_BYTES = 20 * 1024 * 1024
_MIN_MAX_BYTES = 4096
FAILURE_NOTIFY_THRESHOLD = 3
_DURABLE_DECISION_KINDS = frozenset({"deliver", "irreversible"})

_SECRET_KEY = re.compile(
    r"(?:api[_-]?key|token|authorization|password|passwd|secret|cookie|credential)",
    re.IGNORECASE,
)
_CONTENT_KEY = re.compile(
    r"(?:content|new_content|old_text|new_text|patch|diff|body|image|audio|data|result|prompt|text)",
    re.IGNORECASE,
)
_INLINE_SECRET = re.compile(
    r"(?i)\b([A-Z0-9_]*(?:API[_-]?KEY|TOKEN|PASSWORD|PASSWD|SECRET|COOKIE|AUTHORIZATION))"
    r"\s*([=:])\s*([^\s,;]+)"
)
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")


@dataclass
class _WriteHealth:
    consecutive_failures: int = 0
    total_failures: int = 0
    last_error: Optional[str] = None
    last_failure_at: Optional[str] = None
    notified: bool = False


_HEALTH: Dict[str, _WriteHealth] = {}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _root_key(repo_root: str) -> str:
    try:
        return os.path.realpath(str(repo_root))
    except OSError:
        return str(repo_root)


def _clamp_retention(months: int) -> int:
    return min(RETENTION_MAX_MONTHS, max(RETENTION_MIN_MONTHS, months))


def _env_retention() -> Optional[int]:
    raw = os.getenv("VORTOONE_AUDIT_RETENTION_MONTHS", "").strip()
    try:
        return _clamp_retention(int(raw)) if raw else None
    except ValueError:
        return None


def _saved_retention(state: Path) -> Optional[int]:
    """所有者在设置里定的保留月数；没定过或读不出来就是 None（读不出来时宁可按默认多留，不按 0 删）。"""
    path = state / _RETENTION_FILE
    try:
        if path.is_symlink() or not path.is_file():
            return None
        months = json.loads(path.read_text(encoding="utf-8")).get("months")
    except (OSError, ValueError, AttributeError):
        return None
    valid = isinstance(months, int) and not isinstance(months, bool)
    return months if valid and RETENTION_MIN_MONTHS <= months <= RETENTION_MAX_MONTHS else None


def _retention_months(state: Optional[Path] = None) -> int:
    """保留几个月：所有者在设置里定的，其次环境变量，最后默认 6 个月；都夹在上下限之间。"""
    saved = _saved_retention(state) if state is not None else None
    if saved is not None:
        return saved
    env = _env_retention()
    return env if env is not None else DEFAULT_RETENTION_MONTHS


def retention(repo_root: str) -> Dict[str, Any]:
    """审计保留期限，给设置页看：月数、从哪来（setting / env / default）和可选的上下限。"""
    state = state_dir(repo_root)
    source = ("setting" if _saved_retention(state) is not None
              else "env" if _env_retention() is not None else "default")
    return {"months": _retention_months(state), "source": source,
            "min": RETENTION_MIN_MONTHS, "max": RETENTION_MAX_MONTHS}


def set_retention(repo_root: str, months: int) -> Dict[str, Any]:
    """所有者改保留月数。缩短不当场删：超出的归档在下一次按月轮转时才清掉，改回来还来得及。"""
    if isinstance(months, bool) or not isinstance(months, int):
        raise ValueError("保留月数要是整数")
    if not RETENTION_MIN_MONTHS <= months <= RETENTION_MAX_MONTHS:
        raise ValueError(f"保留月数要在 {RETENTION_MIN_MONTHS} 到 {RETENTION_MAX_MONTHS} 之间")
    state = state_dir(repo_root)
    state.mkdir(parents=True, exist_ok=True)
    path = state / _RETENTION_FILE
    if path.is_symlink():
        raise OSError("保留期限设置不能是符号链接")
    staged = path.with_name(f".{_RETENTION_FILE}.{os.getpid()}.tmp")
    with _LOCK:
        staged.write_text(json.dumps({"months": months}), encoding="utf-8")
        os.replace(staged, path)
    return retention(repo_root)


def _max_bytes() -> int:
    raw = os.getenv("VORTOONE_AUDIT_MAX_BYTES", "").strip()
    if not raw:
        return DEFAULT_MAX_BYTES
    try:
        val = int(raw)
    except ValueError:
        return DEFAULT_MAX_BYTES
    return max(_MIN_MAX_BYTES, val)


def _month_from_ts(ts: Any) -> Optional[str]:
    match = _MONTH_RE.match(str(ts or "").strip())
    return match.group(1) if match else None


def _month_index(ym: str) -> int:
    year_str, month_str = ym.split("-", 1)
    return int(year_str) * 12 + (int(month_str) - 1)


def _file_month(path: Path) -> Optional[str]:
    try:
        with path.open("rb") as handle:
            head = handle.read(4096)
        for raw_line in head.splitlines():
            if not raw_line.strip():
                continue
            try:
                rec = json.loads(raw_line.decode("utf-8", errors="replace"))
            except ValueError:
                break
            if isinstance(rec, dict):
                ym = _month_from_ts(rec.get("ts") or rec.get("timestamp"))
                if ym:
                    return ym
            break
    except OSError:
        pass
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).strftime("%Y-%m")
    except OSError:
        return None


def _next_archive_path(archive_dir: Path, ym: str) -> Path:
    base = archive_dir / f"audit-{ym}.log"
    if not base.exists():
        return base
    seq = 1
    while True:
        candidate = archive_dir / f"audit-{ym}.{seq}.log"
        if not candidate.exists():
            return candidate
        seq += 1


def _prune_archives(archive_dir: Path, current_ym: str, retention_months: int) -> None:
    if not archive_dir.is_dir() or archive_dir.is_symlink():
        return
    cutoff = _month_index(current_ym) - retention_months
    try:
        entries = list(archive_dir.iterdir())
    except OSError:
        return
    for item in entries:
        if item.is_symlink() or not item.is_file():
            continue
        match = _ARCHIVE_RE.match(item.name)
        if not match:
            continue
        if _month_index(match.group(1)) < cutoff:
            try:
                item.unlink()
            except OSError:
                continue


def _rotate_if_needed(path: Path, incoming_month: str) -> None:
    """Called under ``_LOCK`` right before appending to ``audit.log``."""
    try:
        if path.is_symlink() or not path.is_file():
            return
        size = path.stat().st_size
    except OSError:
        return
    if size <= 0:
        return
    existing_month = _file_month(path) or incoming_month
    need_month_roll = _month_index(existing_month) < _month_index(incoming_month)
    need_size_roll = size >= _max_bytes()
    if not need_month_roll and not need_size_roll:
        return
    archive_dir = path.parent / _ARCHIVE_DIR
    archive_dir.mkdir(parents=True, exist_ok=True)
    dest = _next_archive_path(archive_dir, existing_month)
    os.replace(path, dest)
    _prune_archives(archive_dir, incoming_month, _retention_months(path.parent))


def _archive_files_newest_first(repo_root: str) -> List[Path]:
    archive_dir = state_dir(repo_root) / _ARCHIVE_DIR
    try:
        if archive_dir.is_symlink() or not archive_dir.is_dir():
            return []
        entries = list(archive_dir.iterdir())
    except OSError:
        return []
    matched: List[Tuple[str, int, Path]] = []
    for item in entries:
        try:
            if item.is_symlink() or not item.is_file():
                continue
        except OSError:
            continue
        match = _ARCHIVE_RE.match(item.name)
        if not match:
            continue
        ym = match.group(1)
        seq = int(match.group(2) or 0)
        matched.append((ym, seq, item))
    matched.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return [row[2] for row in matched]


def _archive_stats(repo_root: str) -> Tuple[int, int]:
    """Return ``(file_count, total_bytes)`` across rotated audit archives."""
    files = _archive_files_newest_first(repo_root)
    total = 0
    for item in files:
        try:
            total += int(item.stat().st_size)
        except OSError:
            continue
    return len(files), total


def _dispatch_audit_failure_notice(repo_root: str, failures: int, error_text: str) -> None:
    """Best-effort one-shot alert to owner on consecutive audit write failures."""
    text = (
        f"⚠ 审计日志连续写入失败 {failures} 次（{error_text}），"
        "对外发送与不可撤回操作将被自动拒绝。请检查磁盘空间与状态目录权限。"
    )
    logger.error("审计日志连续写入失败 %d 次（%s）：%s", failures, repo_root, error_text)
    try:
        from src.scheduling import notices

        notices.record_notice(repo_root, text, source="audit-health", trigger="system")
        broadcaster = getattr(notices, "_notice_broadcaster", None)
        if callable(broadcaster):
            broadcaster(text)
    except Exception:  # noqa: BLE001 —— 通知自身失败绝不能阻塞或再抛异常
        pass
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _push_remote() -> None:
        try:
            from src.gateway.im_runtime import notify_owner
            await notify_owner(f"🔔 {text}")
        except Exception:  # noqa: BLE001
            pass
        try:
            from src.gateway.mobile_push import push_owner
            await push_owner(repo_root, text, category=None)
        except Exception:  # noqa: BLE001
            pass

    try:
        loop.create_task(_push_remote())
    except RuntimeError:
        pass


def audit_health(repo_root: str) -> Dict[str, Any]:
    """Read-only audit ledger health summary (for ``host_health`` / ``vc doctor``)."""
    key = _root_key(repo_root)
    with _LOCK:
        state = _HEALTH.get(key)
        consecutive = state.consecutive_failures if state else 0
        total_failures = state.total_failures if state else 0
        last_error = state.last_error if state else None
        last_failure_at = state.last_failure_at if state else None
    active_path = state_dir(repo_root) / "audit.log"
    try:
        active_bytes = int(active_path.stat().st_size) if not active_path.is_symlink() and active_path.is_file() else 0
    except OSError:
        active_bytes = 0
    archive_files, archive_bytes = _archive_stats(repo_root)
    return {
        "status": "error" if consecutive > 0 else "ok",
        "consecutiveFailures": consecutive,
        "totalFailures": total_failures,
        "lastError": last_error,
        "lastFailureAt": last_failure_at,
        "activeBytes": active_bytes,
        "archiveFiles": archive_files,
        "archiveBytes": archive_bytes,
        "retentionMonths": _retention_months(),
        "maxBytes": _max_bytes(),
    }


def _reset_health_for_tests(repo_root: Optional[str] = None) -> None:
    with _LOCK:
        if repo_root is None:
            _HEALTH.clear()
        else:
            _HEALTH.pop(_root_key(repo_root), None)


def _clip_text(value: Any, limit: int = _MAX_TEXT) -> str:
    text = str(value or "")
    text = _BEARER.sub("Bearer [REDACTED]", text)
    text = _INLINE_SECRET.sub(lambda match: f"{match.group(1)}{match.group(2)}[REDACTED]", text)
    return text if len(text) <= limit else text[:limit] + "…"


def sanitize_audit_value(value: Any, *, key: str = "", depth: int = 0) -> Any:
    """Return a bounded JSON value with secret/content fields removed."""
    if _SECRET_KEY.search(str(key)):
        return "[REDACTED]"
    if _CONTENT_KEY.fullmatch(str(key)):
        if isinstance(value, str) and re.fullmatch(r"<\d+ chars>", value):
            return value
        try:
            size = len(value)
        except TypeError:
            size = len(str(value or ""))
        return f"<{size} chars>"
    if depth >= 3:
        return "<nested>"
    if isinstance(value, dict):
        return {
            _clip_text(name, 80): sanitize_audit_value(item, key=str(name), depth=depth + 1)
            for name, item in list(value.items())[:30]
        }
    if isinstance(value, (list, tuple, set)):
        return [sanitize_audit_value(item, depth=depth + 1) for item in list(value)[:20]]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _clip_text(value)


def append_audit(repo_root: str, record: Dict[str, Any], *, durable: bool = False) -> bool:
    """Append one bounded record with monthly/size rotation and failure telemetry."""
    payload = dict(record or {})
    payload.setdefault("id", "audit-" + uuid.uuid4().hex[:12])
    payload.setdefault("ts", _now())
    incoming_month = _month_from_ts(payload.get("ts")) or _now()[:7]
    path = state_dir(repo_root) / "audit.log"
    key = _root_key(repo_root)
    notify_payload: Optional[Tuple[int, str]] = None
    try:
        from src.utils.state_dir import ensure_state_gitignore

        ensure_state_gitignore(str(repo_root))
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        with _LOCK:
            _rotate_if_needed(path, incoming_month)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line)
                if durable:
                    handle.flush()
                    os.fsync(handle.fileno())
                    if os.name != "nt":
                        fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                        try:
                            os.fsync(fd)
                        finally:
                            os.close(fd)
            state = _HEALTH.get(key)
            if state is not None:
                state.consecutive_failures = 0
                state.last_error = None
                state.notified = False
        return True
    except (OSError, TypeError, ValueError) as exc:
        err_text = _clip_text(f"{type(exc).__name__}: {exc}", 200)
        with _LOCK:
            state = _HEALTH.setdefault(key, _WriteHealth())
            state.consecutive_failures += 1
            state.total_failures += 1
            state.last_error = err_text
            state.last_failure_at = _now()
            if state.consecutive_failures >= FAILURE_NOTIFY_THRESHOLD and not state.notified:
                state.notified = True
                notify_payload = (state.consecutive_failures, err_text)
        if notify_payload is not None:
            _dispatch_audit_failure_notice(repo_root, notify_payload[0], notify_payload[1])
        return False


def record_tool_audit(
    repo_root: str,
    *,
    session: str,
    mode: str,
    name: str,
    args: Dict[str, Any] | None,
    result: Any,
) -> bool:
    return append_audit(repo_root, {
        "category": "tool",
        "session": _clip_text(session, 120),
        "mode": _clip_text(mode, 32),
        "tool": _clip_text(name, 120),
        "args": sanitize_audit_value(args or {}),
        "result_len": len(str(result or "")),
    })


def record_decision_audit(
    repo_root: str,
    *,
    session: str,
    mode: str,
    operation: str,
    decision: bool,
    tainted: bool,
    approval: Dict[str, Any] | None = None,
    durable: bool = False,
) -> bool:
    from src.agents.confirmation_context import approval_context
    metadata = approval if approval is not None else approval_context()
    details = _approval_fields(metadata) if metadata is not None else {}
    must_sync = durable or (decision and details.get("operation_kind") in _DURABLE_DECISION_KINDS)
    return append_audit(repo_root, {
        "category": "decision",
        "session": _clip_text(session, 120),
        "mode": _clip_text(mode, 32),
        "operation": _clip_text(operation, 1000),
        "decision": "allowed" if decision else "denied",
        "tainted": bool(tainted),
        **details,
    }, durable=must_sync)


def _approval_fields(value: Dict[str, Any]) -> Dict[str, Any]:
    """只保存有限元数据；不把审批正文、工具参数或凭据复制进新的历史字段。"""
    from src.agents.trust import KINDS
    limits = {"operation_kind": (*KINDS, "unknown"), "risk": ("normal", "high", "unknown"),
              "required_key": ("device", "approval", "unknown"),
              "approval_scope": ("once", "turn", "existing_trust", "task_workspace", "protective", "task", "standing", "none", "unknown"),
              "approval_source": ("main", "staff", "routine", "registration", "other"),
              "approval_event": ("decision", "scope_grant"),
              "decision_source": ("user", "preauthorized", "system", "timeout", "cancelled", "unknown"),
              "approval_outcome": ("approved", "denied", "expired", "cancelled", "unknown")}
    fields = {key: value[key] if isinstance(value.get(key), str) and value[key] in allowed else "unknown"
              for key, allowed in limits.items() if key in value}
    ref = value.get("app_card_ref")
    if isinstance(ref, str) and re.fullmatch(r"[0-9a-f]{64}", ref):
        fields["app_card_ref"] = ref
    seconds = value.get('wait_seconds')
    try:
        valid_seconds = (
            isinstance(seconds, (int, float))
            and not isinstance(seconds, bool)
            and math.isfinite(seconds)
            and seconds >= 0
        )
    except OverflowError:
        valid_seconds = False
    if valid_seconds:
        fields['wait_seconds'] = seconds
    source_id = value.get('source_id')
    if isinstance(source_id, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,160}', source_id):
        fields['source_id'] = source_id
    return fields


def _read_bounded_files_newest_first(repo_root: str) -> Tuple[List[List[str]], str]:
    """Read active audit.log + rotated archives newest-first under ``_MAX_READ_BYTES``.

    Returns ``(chunks_newest_first, status)`` where status is ``"current"``, ``"partial"``,
    or ``"unavailable"``.
    """
    active = state_dir(repo_root) / "audit.log"
    archives = _archive_files_newest_first(repo_root)
    candidates: List[Path] = []
    active_missing = False
    try:
        active.stat()
        candidates.append(active)
    except FileNotFoundError:
        active_missing = True
    except OSError:
        return [], "unavailable"
    candidates.extend(archives)
    if not candidates:
        return [], "current"

    remaining = _MAX_READ_BYTES
    partial = False
    chunks: List[List[str]] = []
    for idx, file_path in enumerate(candidates):
        if remaining <= 0:
            partial = True
            break
        try:
            size = file_path.stat().st_size
            lines = (
                _tail_lines(file_path)
                if remaining >= _MAX_READ_BYTES
                else _tail_lines_bounded(file_path, remaining)
            )
        except OSError:
            if idx == 0 and not active_missing:
                return [], "unavailable"
            partial = True
            continue
        if size > remaining:
            partial = True
            remaining = 0
        else:
            remaining -= size
        chunks.append(lines)
    return chunks, ("partial" if partial else "current")


def approval_history(repo_root: str) -> dict:
    """L0 metadata projection of the bounded audit tail, without the timeline's 500-row cap.

    No action body, arguments or result leaves this reader. Truncation is explicit;
    missing old fields remain missing rather than invented measurements.
    """
    chunks, status = _read_bounded_files_newest_first(repo_root)
    if status == "unavailable":
        return {'entries': [], 'status': 'unavailable'}
    partial = status == "partial"
    entries: List[Dict[str, Any]] = []
    for lines in reversed(chunks):
        for line in lines:
            try:
                record = json.loads(line)
                if not isinstance(record, dict):
                    raise ValueError('invalid record')
                if record.get('category') != 'decision':
                    continue
                item = {key: record[key] for key in ('ts', 'timestamp', 'decision', 'tainted') if key in record}
                item.update(_approval_fields(record))
                for key in ('staff_task', 'staff_action', 'session'):
                    value = record.get(key)
                    if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,160}', value):
                        item[key] = value
                entries.append(item)
            except (ValueError, TypeError):
                partial = True
    return {'entries': entries, 'status': 'partial' if partial else 'current'}


def record_event_audit(
    repo_root: str,
    *,
    session: str,
    mode: str,
    event: str,
    data: Dict[str, Any] | None = None,
) -> bool:
    return append_audit(repo_root, {
        "category": "event",
        "session": _clip_text(session, 120),
        "mode": _clip_text(mode, 32),
        "event": _clip_text(event, 120),
        "data": sanitize_audit_value(data or {}),
    })


def _tail_lines_bounded(path: Path, max_bytes: int) -> list[str]:
    cap = max(1, int(max_bytes))
    with path.open("rb") as handle:
        handle.seek(0, 2)
        size = handle.tell()
        start = max(0, size - cap)
        handle.seek(start)
        raw = handle.read(cap)
    if start:
        split = raw.find(b"\n")
        raw = raw[split + 1:] if split >= 0 else b""
    return raw.decode("utf-8", errors="replace").splitlines()


def _tail_lines(path: Path) -> list[str]:
    return _tail_lines_bounded(path, _MAX_READ_BYTES)


def _normalize(record: Dict[str, Any], line_number: int) -> Dict[str, Any]:
    category = str(record.get("category") or ("tool" if record.get("tool") else "event"))
    raw_id = str(record.get("id") or "")
    if not raw_id:
        digest = hashlib.sha256(
            json.dumps(record, sort_keys=True, ensure_ascii=False).encode("utf-8", errors="replace")
        ).hexdigest()[:12]
        raw_id = f"legacy-{line_number}-{digest}"
    item: Dict[str, Any] = {
        "id": _clip_text(raw_id, 80),
        "ts": _clip_text(record.get("ts") or record.get("timestamp") or "", 80),
        "category": category if category in {"tool", "decision", "event", "hook"} else "event",
        "session": _clip_text(record.get("session") or "", 120),
        "mode": _clip_text(record.get("mode") or "", 32),
    }
    if item["category"] == "tool":
        item.update(
            tool=_clip_text(record.get("tool") or "unknown", 120),
            args=sanitize_audit_value(record.get("args") or {}),
            result_len=max(0, int(record.get("result_len") or 0)),
        )
    elif item["category"] == "decision":
        decision = str(record.get("decision") or "denied")
        item.update(
            operation=_clip_text(record.get("operation") or "", 1000),
            decision=decision if decision in {"allowed", "denied"} else "denied",
            tainted=bool(record.get("tainted")),
            **_approval_fields(record),
        )
    else:
        item.update(
            event=_clip_text(record.get("event") or record.get("name") or "event", 120),
            data=sanitize_audit_value(record.get("data") or {}),
        )
    return item


def audit_snapshot(repo_root: str, limit: int = 100) -> dict:
    """Bounded read with explicit source health; unreadable history is never empty success."""
    bounded = max(1, min(int(limit), _MAX_ENTRIES))
    chunks, status = _read_bounded_files_newest_first(repo_root)
    if status == "unavailable":
        return {"entries": [], "status": "unavailable", "bounded": True}
    output: list[Dict[str, Any]] = []
    malformed = False
    for lines in chunks:
        for line_number, line in reversed(list(enumerate(lines))):
            try:
                record = json.loads(line)
                if not isinstance(record, dict):
                    malformed = True
                    continue
                output.append(_normalize(record, line_number))
            except (TypeError, ValueError):
                malformed = True
                continue
            if len(output) >= bounded:
                break
        if len(output) >= bounded:
            break
    final_status = "partial" if malformed or status == "partial" else "current"
    return {"entries": output, "status": final_status, "bounded": True}


def entries_between(repo_root: str, since: str, until: str, *, limit: int) -> Tuple[List[Dict[str, Any]], str]:
    """导出用：``since``～``until``（含两头，UTC 日期 ``YYYY-MM-DD``）的全部记录，旧的在前，归档和活跃文件都读全。

    不像 ``audit_snapshot`` 只读最近 2 MiB：按归档文件名的月份跳过范围外的文件，其余逐行读。最多 ``limit`` 条，
    多了就停，状态记 ``truncated``；有读不出来的文件或坏行记 ``partial``，否则 ``current``。"""
    first, last = since[:7], until[:7]
    files: List[Path] = []
    for path in reversed(_archive_files_newest_first(repo_root)):           # 旧的在前
        match = _ARCHIVE_RE.match(path.name)
        if match and first <= match.group(1) <= last:
            files.append(path)
    active = state_dir(repo_root) / "audit.log"
    if active.is_file() and not active.is_symlink():
        files.append(active)
    output: List[Dict[str, Any]] = []
    status = "current"
    for path in files:
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                for line_number, line in enumerate(handle):
                    if not line.strip():
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        status = "partial"
                        continue
                    if not isinstance(record, dict):
                        status = "partial"
                        continue
                    day = str(record.get("ts") or record.get("timestamp") or "")[:10]
                    if not since <= day <= until:
                        continue
                    if len(output) >= limit:
                        return output, "truncated"
                    output.append(_normalize(record, line_number))
        except OSError:
            status = "partial"
    return output, status


def list_audit(repo_root: str, limit: int = 100) -> list[Dict[str, Any]]:
    """Compatibility projection for existing clients."""
    return audit_snapshot(repo_root, limit)["entries"]
