"""主助理外部 Harness 原生持久会话管理（Claude Code `--resume` / Codex `persist_session`）。

设计原则：
- 仅依赖标准库与 ``src.utils.state_dir``，不导入 ``src.web`` / ``src.workflow``，保持分层纯净。
- 每个外部 Harness 拥有各自独立的空隔离目录 ``.vortoone/harness_scratch/<harness_id>``，
  既保证不接触工作区源码，又能让 CLI 复用原生会话上下文。
- 会话元数据原子写入 ``.vortoone/main_harness_sessions.json``（``0o600`` 私有权限），
  切换 Harness 时各引擎会话互不覆盖，且支持随时一键重置。
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import threading
from typing import Any, Dict, List, Optional
import uuid

from src.utils.state_dir import state_dir

PERSISTENT_HARNESSES = frozenset({"claude-code", "codex"})
_LOCK = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class MainHarnessSessions:
    """按工作区与 Harness ID 持久化主助理的原生外部 CLI 会话。"""

    def __init__(self, root: str):
        self.root = str(Path(root).resolve())
        self._state = state_dir(self.root)
        self._file = self._state / "main_harness_sessions.json"
        self._scratch_root = self._state / "harness_scratch"

    def _load(self) -> Dict[str, Dict[str, Any]]:
        try:
            raw = json.loads(self._file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        out: Dict[str, Dict[str, Any]] = {}
        for key, value in raw.items():
            if isinstance(key, str) and isinstance(value, dict):
                out[key] = dict(value)
        return out

    def _save(self, data: Dict[str, Dict[str, Any]]) -> None:
        self._file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._file.with_suffix(".json.tmp")
        payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        os.replace(tmp, self._file)

    def _scratch_dir(self, harness_id: str) -> Path:
        safe = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in harness_id) or "harness"
        path = self._scratch_root / safe
        path.mkdir(parents=True, exist_ok=True)
        return path

    def get(self, harness_id: str) -> Dict[str, Any]:
        """读取或初始化指定外部 Harness 的持久会话信息。"""
        with _LOCK:
            data = self._load()
            rec = data.get(harness_id)
            scratch = str(self._scratch_dir(harness_id))
            if rec is None:
                rec = {
                    "sessionId": str(uuid.uuid4()) if harness_id == "claude-code" else "",
                    "resumed": False,
                    "turns": 0,
                    "updatedAt": "",
                }
                data[harness_id] = rec
                self._save(data)
            return {
                "harnessId": harness_id,
                "sessionId": str(rec.get("sessionId") or ""),
                "resumed": bool(rec.get("resumed")),
                "turns": int(rec.get("turns") or 0),
                "updatedAt": str(rec.get("updatedAt") or ""),
                "cwd": scratch,
            }

    def record_turn(self, harness_id: str, *, session_id: Optional[str] = None) -> Dict[str, Any]:
        """在一轮成功对话后记录原生会话 ID 与轮次，后续轮次将自动续聊。"""
        with _LOCK:
            data = self._load()
            rec = dict(data.get(harness_id) or {})
            if session_id is not None and session_id.strip():
                rec["sessionId"] = session_id.strip()
            elif not rec.get("sessionId") and harness_id == "claude-code":
                rec["sessionId"] = str(uuid.uuid4())
            rec["resumed"] = bool(rec.get("sessionId"))
            rec["turns"] = int(rec.get("turns") or 0) + 1
            rec["updatedAt"] = _now_iso()
            data[harness_id] = rec
            self._save(data)
            return {**rec, "harnessId": harness_id, "cwd": str(self._scratch_dir(harness_id))}

    def reset(self, harness_id: Optional[str] = None) -> List[str]:
        """重置指定外部 Harness（或全部外部 Harness）的持久会话，下一轮重新开启干净会话。"""
        with _LOCK:
            data = self._load()
            if harness_id:
                targets = [harness_id]
                data.pop(harness_id, None)
            else:
                targets = list(data.keys())
                data.clear()
            self._save(data)
            for hid in targets:
                safe = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in hid) or "harness"
                shutil.rmtree(self._scratch_root / safe, ignore_errors=True)
            return targets

    def summary(self) -> Dict[str, Dict[str, Any]]:
        """只读状态摘要，供前端展示每个 Harness 是否有活跃持久会话。"""
        with _LOCK:
            data = self._load()
        return {
            hid: {
                "active": bool(rec.get("resumed") and rec.get("sessionId")),
                "turns": int(rec.get("turns") or 0),
                "updatedAt": str(rec.get("updatedAt") or "") or None,
            }
            for hid, rec in data.items()
        }
