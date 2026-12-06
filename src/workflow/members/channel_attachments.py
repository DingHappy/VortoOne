"""团队频道与私聊共享附件存储（ADR-036 / P1 #7）。

边界与安全设计：
- 与所有者私有 Drive 完全物理隔离，独立落在 ``<state_dir>/members/channel_attachments/``（目录 0700、文件 0600）。
- 每条附件强绑定 ``channel_id``（频道或 DM），由调用方在写入与读取前均核验当前用户对该频道/DM 的在册访问权。
- 严格校验单文件上限（8 MB）、全空间共享附件配额（256 MB / 500 个文件）及合法 ID 格式（``chatt_<32hex>``）。
"""
from __future__ import annotations

import contextlib
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import tempfile
import threading
from typing import Any, Dict, Iterator, Optional, Tuple
import uuid

from src.utils.state_dir import state_dir

_LOCK = threading.RLock()
_ID_RE = re.compile(r"^chatt_[a-f0-9]{32}$")
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_WORKSPACE_BYTES = 256 * 1024 * 1024
MAX_WORKSPACE_FILES = 500


class ChannelAttachmentQuotaError(ValueError):
    """共享附件超过单文件或工作空间配额限制。"""


def is_channel_attachment_id(raw: str) -> bool:
    return bool(_ID_RE.fullmatch(str(raw or "").strip()))


class ChannelAttachments:
    """按频道/DM 隔离的团队共享附件存储。"""

    def __init__(self, root: str) -> None:
        self.root = str(Path(root).resolve())
        self._dir = state_dir(self.root) / "members" / "channel_attachments"
        self._index_path = self._dir / "index.json"
        self._lock_path = self._dir / ".lock"

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._dir.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(self._dir, 0o700)
        with _LOCK:
            with open(self._lock_path, "a+", encoding="utf-8") as handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _read_index(self) -> Dict[str, Dict[str, Any]]:
        if not self._index_path.exists():
            return {}
        try:
            raw = json.loads(self._index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        items = raw.get("items") if isinstance(raw, dict) else None
        return dict(items) if isinstance(items, dict) else {}

    def _write_index(self, items: Dict[str, Dict[str, Any]]) -> None:
        fd, tmp = tempfile.mkstemp(prefix=".chatt-idx-", dir=str(self._dir))
        try:
            os.chmod(tmp, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"schema_version": 1, "items": items}, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self._index_path)
        except Exception:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    def save(
        self,
        *,
        channel_id: str,
        uploader_id: str,
        filename: str,
        title: str,
        mime_type: str,
        data: bytes,
    ) -> Dict[str, Any]:
        cid = str(channel_id or "").strip()
        if not cid or len(cid) > 128 or ".." in cid or "/" in cid or "\\" in cid:
            raise ValueError("无效的频道编号")
        if not data:
            raise ValueError("附件内容不能为空")
        if len(data) > MAX_FILE_BYTES:
            raise ChannelAttachmentQuotaError("单个附件不能超过 8 MB")

        att_id = f"chatt_{uuid.uuid4().hex}"
        blob_path = self._dir / f"{att_id}.bin"
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")

        with self._locked():
            items = self._read_index()
            if len(items) >= MAX_WORKSPACE_FILES:
                raise ChannelAttachmentQuotaError("空间共享附件数量已达上限")
            total_size = sum(int(entry.get("size") or 0) for entry in items.values() if isinstance(entry, dict))
            if total_size + len(data) > MAX_WORKSPACE_BYTES:
                raise ChannelAttachmentQuotaError("空间共享附件总容量已达上限（256 MB）")

            fd, tmp = tempfile.mkstemp(prefix=".chatt-bin-", dir=str(self._dir))
            try:
                os.chmod(tmp, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp, blob_path)
            except Exception:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
                raise

            record: Dict[str, Any] = {
                "id": att_id,
                "channel_id": cid,
                "uploader_id": str(uploader_id or "").strip()[:120],
                "filename": str(filename or "attachment.bin")[:160],
                "title": str(title or filename or "attachment.bin")[:180],
                "mime_type": str(mime_type or "application/octet-stream").strip().lower()[:120],
                "size": len(data),
                "created_at": now,
            }
            items[att_id] = record
            self._write_index(items)
            return dict(record)

    def get_meta(self, attachment_id: str) -> Optional[Dict[str, Any]]:
        clean = str(attachment_id or "").strip()
        if not is_channel_attachment_id(clean):
            return None
        with self._locked():
            entry = self._read_index().get(clean)
            return dict(entry) if isinstance(entry, dict) else None

    def read_bytes(self, attachment_id: str) -> Optional[Tuple[Dict[str, Any], bytes]]:
        clean = str(attachment_id or "").strip()
        if not is_channel_attachment_id(clean):
            return None
        with self._locked():
            entry = self._read_index().get(clean)
            if not isinstance(entry, dict):
                return None
            blob_path = self._dir / f"{clean}.bin"
            if not blob_path.exists() or blob_path.is_symlink():
                return None
            return dict(entry), blob_path.read_bytes()
