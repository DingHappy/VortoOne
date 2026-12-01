"""上下文压缩与长期记忆召回的只读/累积观测计数（Framework Review 11.6 / 11.8）。

只统计次数、token/字符体量与截断/命中计数，**绝不记录**用户查询原文、对话正文、记忆内容或凭据。
持久化在 ``.vortoone/logs/memory_metrics.json``（位于既有自忽略的 ``logs/`` 下），供
``host_health``、``vc doctor`` 与设置页主机健康卡片离线读取，先拿到实测数据再调优策略。
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

from src.utils.state_dir import state_dir

_LOCK = threading.Lock()
_FILENAME = "memory_metrics.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _path(repo_root: str) -> Path:
    return state_dir(repo_root) / "logs" / _FILENAME


def _empty_state() -> Dict[str, Any]:
    return {
        "compaction": {
            "autoSummaryCount": 0,
            "manualSummaryCount": 0,
            "microFoldCount": 0,
            "microFoldedMessages": 0,
            "failedCount": 0,
            "truncatedCount": 0,
            "chunksTotal": 0,
            "notesExtracted": 0,
            "tokensBeforeTotal": 0,
            "tokensAfterTotal": 0,
            "tokensSavedTotal": 0,
            "summaryCharsTotal": 0,
            "lastCompactedAt": None,
            "lastBeforeTokens": None,
            "lastAfterTokens": None,
            "lastTrigger": None,
        },
        "recall": {
            "autoAttempts": 0,
            "autoHits": 0,
            "autoMisses": 0,
            "autoErrors": 0,
            "autoItemsTotal": 0,
            "autoCharsTotal": 0,
            "autoCandidatesTotal": 0,
            "autoCoverageLimited": 0,
            "manualAttempts": 0,
            "manualHits": 0,
            "manualMisses": 0,
            "manualErrors": 0,
            "manualItemsTotal": 0,
            "manualCharsTotal": 0,
            "lastRecallAt": None,
        },
    }


def _safe_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _merge_loaded(raw: Any) -> Dict[str, Any]:
    data = _empty_state()
    if not isinstance(raw, dict):
        return data
    for section in ("compaction", "recall"):
        src = raw.get(section)
        if not isinstance(src, dict):
            continue
        target = data[section]
        for key, default in list(target.items()):
            if key not in src:
                continue
            val = src[key]
            if isinstance(default, int):
                target[key] = _safe_int(val)
            elif val is None or isinstance(val, (str, int)):
                target[key] = val
    return data


def _load(path: Path) -> Dict[str, Any]:
    try:
        if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
            return _empty_state()
        raw = json.loads(path.read_text(encoding="utf-8"))
        return _merge_loaded(raw)
    except (OSError, ValueError):
        return _empty_state()


def _save(repo_root: str, path: Path, data: Dict[str, Any], *, create_state_dir: bool) -> bool:
    try:
        base = state_dir(repo_root)
        if base.is_symlink():
            return False
        if not create_state_dir and not base.is_dir():
            return False
        from src.utils.state_dir import ensure_state_gitignore

        ensure_state_gitignore(str(repo_root))
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.parent.is_symlink() or path.is_symlink():
            return False
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return True
    except (OSError, TypeError, ValueError):
        return False


def record_compaction(
    repo_root: str,
    event: Dict[str, Any],
    *,
    create_state_dir: bool = True,
) -> bool:
    """累加一次上下文压缩（microcompaction / 自动摘要 / 手动摘要）的观测计数。"""
    if not repo_root:
        return False
    trigger = str(event.get("trigger") or "auto_summary")
    if trigger not in {"micro", "auto_summary", "manual_summary"}:
        trigger = "auto_summary"
    ok = bool(event.get("ok", True))
    before_tokens = _safe_int(event.get("before_tokens"))
    after_tokens = _safe_int(event.get("after_tokens"))
    folded_messages = _safe_int(event.get("folded_messages"))
    chunks = _safe_int(event.get("chunks"))
    truncated = bool(event.get("truncated", False))
    summary_chars = _safe_int(event.get("summary_chars"))
    notes_extracted = _safe_int(event.get("notes_extracted"))

    path = _path(repo_root)
    with _LOCK:
        data = _load(path)
        comp = data["compaction"]
        if not ok:
            comp["failedCount"] += 1
        else:
            if trigger == "micro":
                comp["microFoldCount"] += 1
                comp["microFoldedMessages"] += folded_messages
            elif trigger == "manual_summary":
                comp["manualSummaryCount"] += 1
            else:
                comp["autoSummaryCount"] += 1
            if truncated:
                comp["truncatedCount"] += 1
            comp["chunksTotal"] += chunks
            comp["notesExtracted"] += notes_extracted
            comp["tokensBeforeTotal"] += before_tokens
            comp["tokensAfterTotal"] += after_tokens
            comp["tokensSavedTotal"] += max(0, before_tokens - after_tokens)
            comp["summaryCharsTotal"] += summary_chars
            comp["lastCompactedAt"] = _now()
            comp["lastBeforeTokens"] = before_tokens
            comp["lastAfterTokens"] = after_tokens
            comp["lastTrigger"] = trigger
        return _save(repo_root, path, data, create_state_dir=create_state_dir)


def record_recall(
    repo_root: str,
    *,
    automatic: bool,
    ok: bool = True,
    hit_count: int = 0,
    candidate_count: int = 0,
    injected_chars: int = 0,
    coverage_limited: bool = False,
    create_state_dir: bool = False,
) -> bool:
    """累加一次长期记忆召回（自动 / 手动）的命中与截断计数。默认不主动创建空白状态目录。"""
    if not repo_root:
        return False
    hits = _safe_int(hit_count)
    candidates = _safe_int(candidate_count)
    chars = _safe_int(injected_chars)
    path = _path(repo_root)
    with _LOCK:
        data = _load(path)
        rec = data["recall"]
        if automatic:
            rec["autoAttempts"] += 1
            if not ok:
                rec["autoErrors"] += 1
            elif hits > 0:
                rec["autoHits"] += 1
                rec["autoItemsTotal"] += hits
                rec["autoCharsTotal"] += chars
            else:
                rec["autoMisses"] += 1
            rec["autoCandidatesTotal"] += candidates
            if coverage_limited:
                rec["autoCoverageLimited"] += 1
        else:
            rec["manualAttempts"] += 1
            if not ok:
                rec["manualErrors"] += 1
            elif hits > 0:
                rec["manualHits"] += 1
                rec["manualItemsTotal"] += hits
                rec["manualCharsTotal"] += chars
            else:
                rec["manualMisses"] += 1
        rec["lastRecallAt"] = _now()
        return _save(repo_root, path, data, create_state_dir=create_state_dir)


def snapshot(repo_root: str) -> Dict[str, Any]:
    """返回只读的压缩与召回统计快照（绝不写文件，无数据时返回全零结构）。"""
    with _LOCK:
        data = _load(_path(repo_root))
    comp = dict(data["compaction"])
    rec = dict(data["recall"])
    total_compactions = (
        int(comp["microFoldCount"])
        + int(comp["autoSummaryCount"])
        + int(comp["manualSummaryCount"])
    )
    comp["totalCount"] = total_compactions
    comp["avgSavedTokens"] = (
        round(int(comp["tokensSavedTotal"]) / total_compactions)
        if total_compactions > 0
        else None
    )
    auto_attempts = int(rec["autoAttempts"])
    manual_attempts = int(rec["manualAttempts"])
    rec["autoHitRate"] = (
        round(int(rec["autoHits"]) / auto_attempts, 4) if auto_attempts > 0 else None
    )
    rec["manualHitRate"] = (
        round(int(rec["manualHits"]) / manual_attempts, 4) if manual_attempts > 0 else None
    )
    return {
        "compaction": comp,
        "recall": rec,
    }
