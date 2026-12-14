"""定时异地备份与恢复演练（ADR-037 第 2 步第 4 项，主人 2026-12-14 定，docs/OFFSITE_BACKUP.md）。

默认不开：服务器的环境文件里配了 S3 兼容存储和所有者的公钥才开；``VORTOONE_BACKUP_OFFSITE=off`` 可以暂停，配置留着。

- **备份**：每天一次，先用 ``home_backup`` 做一份整个家的备份（含凭据），加密给所有者的公钥（``backup_crypto``），
  明文当场删掉，再上传到 ``<前缀><家的 id>/vortoone-backup-<时间>.vobak``；存储里这个家只留最新 ``KEEP`` 份。
- **自动演练**（每周）：服务器上没有私钥，解不开；它把最新一份下载回来，核对和上传时记下的 SHA-256 一致、
  文件头是这种格式。说明异地那份在、完整、没被换掉。
- **完整演练**（在有私钥的机器上跑 ``offsite-drill --private``）：下载、解开、核对备份包里的清单和每一项路径，
  读完每个文件。每月提醒一次。
- **恢复**：``offsite-fetch --private`` 下载并解开成一份普通的家备份，再用现有的 ``home-restore`` 恢复。

这个模块只做事、记结果（``.vortoone/offsite-backup.json``）；什么时候跑、怎么提醒由宿主（``web/runtime.py``）决定。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.utils import backup_crypto
from src.utils.s3_client import S3, S3Error, file_sha256
from src.utils.state_dir import state_dir

STATE_FILE = "offsite-backup.json"
SUFFIX = ".vobak"
KEEP_DEFAULT = 30
HOUR_DEFAULT = 3
DRILL_EVERY = timedelta(days=7)
RETRY_AFTER = timedelta(hours=3)
REMIND_FULL_DRILL = timedelta(days=30)
_NAME = re.compile(r"^vortoone-backup-(\d{8}T\d{6}Z)\.vobak$")
_LOCK = threading.Lock()
_running = threading.Event()


class OffsiteError(RuntimeError):
    """异地备份做不了；消息给人看，不含密钥。"""


# ── 配置 ─────────────────────────────────────────────────────────────────────────────────────────────

def _int_env(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default
    return min(high, max(low, value))


def settings() -> Dict[str, Any]:
    """异地备份配成什么样，给状态页看：不带访问密钥。``state``：off（没配或暂停）/ incomplete（缺项）/ on。"""
    from src.utils.s3_client import from_env
    paused = os.getenv("VORTOONE_BACKUP_OFFSITE", "").strip().lower() in {"0", "off", "false", "no"}
    endpoint = os.getenv("VORTOONE_BACKUP_S3_ENDPOINT", "").strip()
    public = os.getenv("VORTOONE_BACKUP_PUBLIC_KEY", "").strip()
    result: Dict[str, Any] = {"state": "off", "paused": paused, "problem": "",
                              "keep": _int_env("VORTOONE_BACKUP_KEEP", KEEP_DEFAULT, 1, 3650),
                              "hour": _int_env("VORTOONE_BACKUP_HOUR", HOUR_DEFAULT, 0, 23),
                              "bucket": os.getenv("VORTOONE_BACKUP_S3_BUCKET", "").strip(),
                              "endpoint": endpoint, "prefix": prefix()}
    if paused or not (endpoint or public):
        return result
    try:
        if from_env() is None:
            raise S3Error("存储地址没配")
        backup_crypto.check_public_key(public)
    except (S3Error, backup_crypto.BackupCryptoError) as error:
        return {**result, "state": "incomplete", "problem": str(error)}
    return {**result, "state": "on"}


def prefix() -> str:
    raw = os.getenv("VORTOONE_BACKUP_S3_PREFIX", "vortoone-backups/").strip().lstrip("/")
    return raw if not raw or raw.endswith("/") else raw + "/"


def _store() -> S3:
    from src.utils.s3_client import from_env
    store = from_env()
    if store is None:
        raise OffsiteError("异地备份没开：服务器环境文件里没配存储，或设了 VORTOONE_BACKUP_OFFSITE=off")
    return store


def _public_key() -> str:
    public = os.getenv("VORTOONE_BACKUP_PUBLIC_KEY", "").strip()
    backup_crypto.check_public_key(public)
    return public


def home_folder(root: str) -> str:
    """这个家在存储里的目录：前缀加家的 id。一个桶可以放好几个家，互不相干。"""
    from src.workflow.home_identity import ensure_home_identity
    return f"{prefix()}{ensure_home_identity(root)['home_instance_id']}/"


# ── 记录 ─────────────────────────────────────────────────────────────────────────────────────────────

def _state_path(root: str) -> Path:
    return state_dir(root) / STATE_FILE


def load(root: str) -> Dict[str, Any]:
    try:
        data = json.loads(_state_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(root: str, data: Dict[str, Any]) -> None:
    path = _state_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_name(f".{STATE_FILE}.{os.getpid()}.tmp")
    staged.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    os.replace(staged, path)


def _note(root: str, key: str, entry: Dict[str, Any]) -> None:
    with _LOCK:
        data = load(root)
        before = data.get(key) or {}
        entry["failures"] = 0 if entry["ok"] else int(before.get("failures") or 0) + 1
        if entry["ok"]:
            entry["lastOk"] = entry["at"]
        elif before.get("lastOk"):
            entry["lastOk"] = before["lastOk"]
        data[key] = entry
        _save(root, data)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse(value: Any) -> Optional[datetime]:
    try:
        moment = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _why(error: BaseException) -> str:
    """失败原因给人看：我们自己的报错原样，其余只报类型，免得把路径之外的东西带进通知。"""
    if isinstance(error, (OffsiteError, S3Error, backup_crypto.BackupCryptoError)):
        return str(error)[:300]
    from src.workflow.home_backup import BackupError
    if isinstance(error, BackupError):
        return str(error)[:300]
    return type(error).__name__


# ── 什么时候跑 ───────────────────────────────────────────────────────────────────────────────────────

def backup_due(record: Dict[str, Any], now: datetime, hour: int) -> bool:
    """每天 ``hour`` 点（本机时间）以后跑一次；当天成功过就不跑；失败了隔 3 小时再试。"""
    local = now.astimezone()
    if local.hour < hour:
        return False
    last = record.get("backup") or {}
    ok, at = _parse(last.get("lastOk")), _parse(last.get("at"))
    if ok is not None and ok.astimezone().date() == local.date():
        return False
    return at is None or now - at >= RETRY_AFTER


def drill_due(record: Dict[str, Any], now: datetime) -> bool:
    """每周一次，而且要有一份上传成功的备份。失败了也隔一周再试：失败本身已经告诉主人了。"""
    if not (record.get("backup") or {}).get("lastOk"):
        return False
    at = _parse((record.get("drill") or {}).get("at"))
    return at is None or now - at >= DRILL_EVERY


def full_drill_reminder_due(record: Dict[str, Any], now: datetime) -> bool:
    """每 30 天提醒一次在有私钥的电脑上做完整演练；从来没成功备份过就不提醒。"""
    if not (record.get("backup") or {}).get("lastOk"):
        return False
    at = _parse(record.get("fullDrillRemindedAt"))
    return at is None or now - at >= REMIND_FULL_DRILL


def mark_reminded(root: str, now: datetime) -> None:
    with _LOCK:
        data = load(root)
        data["fullDrillRemindedAt"] = _iso(now)
        _save(root, data)


def remember(root: str, key: str, value: str) -> bool:
    """记一个值，返回它是不是变了（同一件事只提醒一次用）。"""
    with _LOCK:
        data = load(root)
        if data.get(key) == value:
            return False
        data[key] = value
        _save(root, data)
    return True


def running() -> bool:
    return _running.is_set()


# ── 备份 ─────────────────────────────────────────────────────────────────────────────────────────────

def _objects(store: S3, folder: str) -> List[Any]:
    """这个家在存储里的备份，新的在前；不是我们命名的对象不碰。"""
    found = [item for item in store.list(folder) if _NAME.match(item.key[len(folder):])]
    return sorted(found, key=lambda item: item.key, reverse=True)


def backup(root: str, *, store: Optional[S3] = None, public_key: Optional[str] = None,
           keep: Optional[int] = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """做一份异地备份，返回结果并记下来。出错时记下失败、再抛 OffsiteError。同一时间只跑一份。"""
    from src.workflow import home_backup
    now = now or datetime.now(timezone.utc)
    if _running.is_set():
        raise OffsiteError("上一份异地备份还没做完")
    _running.set()
    try:
        store = store or _store()
        public_key = public_key or _public_key()
        keep = keep or settings()["keep"]
        folder = home_folder(root)
        with tempfile.TemporaryDirectory(prefix="vortoone-offsite-") as scratch:
            plain = Path(home_backup.backup(root, scratch, keep=1, reason="offsite")["path"])
            stamp = now.strftime("%Y%m%dT%H%M%SZ")
            sealed = Path(scratch) / f"vortoone-backup-{stamp}{SUFFIX}"
            with plain.open("rb") as source, sealed.open("wb") as target:
                backup_crypto.encrypt_stream(source, target, public_key)
            plain.unlink()                                   # 明文（含凭据）不在磁盘上多留
            digest = file_sha256(sealed)
            size = sealed.stat().st_size
            key = folder + sealed.name
            store.put_file(key, sealed, sha256=digest)
            if store.head(key) != size:
                raise OffsiteError("上传后核对大小不一致")
        removed = [item.key for item in _objects(store, folder)[keep:]]
        for old in removed:
            store.delete(old)
        result = {"ok": True, "at": _iso(now), "object": key, "bytes": size, "sha256": digest,
                  "removed": len(removed)}
        _remember_upload(root, key, digest, size)
    except Exception as error:  # noqa: BLE001 —— 任何失败都要记下并告诉主人；取消照常往外传
        _note(root, "backup", {"ok": False, "at": _iso(now), "error": _why(error)})
        raise OffsiteError(_why(error)) from error
    finally:
        _running.clear()
    _note(root, "backup", dict(result))
    return result


def _remember_upload(root: str, key: str, digest: str, size: int) -> None:
    """记下传上去的每份的摘要，演练时据此核对存储里的没被换掉。只留最近 100 份。"""
    with _LOCK:
        data = load(root)
        uploads = [item for item in data.get("uploads") or [] if isinstance(item, dict)]
        uploads.append({"object": key, "sha256": digest, "bytes": size})
        data["uploads"] = uploads[-100:]
        _save(root, data)


# ── 演练 ─────────────────────────────────────────────────────────────────────────────────────────────

def drill(root: str, *, store: Optional[S3] = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """服务器上的自动演练：下载最新一份，核对摘要与文件头。解不开（没有私钥），所以不解。"""
    now = now or datetime.now(timezone.utc)
    try:
        store = store or _store()
        folder = home_folder(root)
        found = _objects(store, folder)
        if not found:
            raise OffsiteError("存储里没有这个家的备份")
        latest = found[0]
        known = {item.get("object"): item for item in load(root).get("uploads") or [] if isinstance(item, dict)}
        with tempfile.TemporaryDirectory(prefix="vortoone-drill-") as scratch:
            copy = Path(scratch) / "copy.vobak"
            digest = store.get_to_file(latest.key, copy)
            with copy.open("rb") as handle:
                if not backup_crypto.looks_like_backup(handle):
                    raise OffsiteError("存储里最新那份不是加密备份的格式")
        expected = (known.get(latest.key) or {}).get("sha256")
        if expected is None:
            raise OffsiteError("存储里最新那份不是这台服务器传的，核对不了")
        if digest != expected:
            raise OffsiteError("存储里最新那份和上传时不一样")
        result = {"ok": True, "at": _iso(now), "object": latest.key, "copies": len(found)}
    except Exception as error:  # noqa: BLE001
        _note(root, "drill", {"ok": False, "at": _iso(now), "error": _why(error)})
        raise OffsiteError(_why(error)) from error
    _note(root, "drill", dict(result))
    return result


def _pick(store: S3, folder: str, name: str) -> str:
    found = _objects(store, folder)
    if not found:
        raise OffsiteError(f"存储里 {folder} 下没有备份")
    if not name:
        return found[0].key
    key = name if name.startswith(folder) else folder + name
    if key not in {item.key for item in found}:
        raise OffsiteError("存储里没有这一份")
    return key


def fetch(root: str, private_pem: bytes, into: str, *, name: str = "", home: str = "",
          store: Optional[S3] = None) -> Dict[str, Any]:
    """下载并解开一份异地备份，存成普通的家备份（``.tar.gz``），之后用 ``home-restore`` 恢复。

    ``home``：从别的家（例如坏掉的那台服务器）的目录取，在新装的服务器上恢复时用；默认是这个家。
    ``name``：哪一份；默认最新一份。``into`` 必须是还不存在的文件。"""
    store = store or _store()
    target = Path(into)
    if target.exists():
        raise OffsiteError("目标文件已经存在，换一个名字")
    folder = f"{prefix()}{home}/" if home else home_folder(root)
    key = _pick(store, folder, name)
    with tempfile.TemporaryDirectory(prefix="vortoone-fetch-") as scratch:
        sealed = Path(scratch) / "copy.vobak"
        store.get_to_file(key, sealed)
        staged = target.with_name(target.name + ".part")
        try:
            fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with sealed.open("rb") as source, os.fdopen(fd, "wb") as out:
                size = backup_crypto.decrypt_stream(source, out, private_pem)
            staged.replace(target)
        finally:
            staged.unlink(missing_ok=True)
    return {"object": key, "path": str(target), "bytes": size}


def full_drill(root: str, private_pem: bytes, *, name: str = "", home: str = "",
               store: Optional[S3] = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """完整演练（在有私钥的机器上跑）：下载、解开、核对备份包，读完每个文件，然后删掉。不动这台机器上的家。"""
    from src.workflow import home_backup
    now = now or datetime.now(timezone.utc)
    with tempfile.TemporaryDirectory(prefix="vortoone-full-drill-") as scratch:
        got = fetch(root, private_pem, str(Path(scratch) / "home.tar.gz"), name=name, home=home, store=store)
        checked = home_backup.verify(got["path"])
    return {"ok": True, "at": _iso(now), "object": got["object"], "files": checked["files"],
            "created": checked["created"]}


def listing(root: str, *, home: str = "", store: Optional[S3] = None) -> List[Dict[str, Any]]:
    """存储里的备份，新的在前。``home`` 为空时列这个家的；``*`` 列前缀下所有家的。"""
    store = store or _store()
    if home == "*":
        rows = [item for item in store.list(prefix()) if item.key.endswith(SUFFIX)]
        return [{"object": item.key, "bytes": item.size, "modified": item.modified}
                for item in sorted(rows, key=lambda item: item.key, reverse=True)]
    folder = f"{prefix()}{home}/" if home else home_folder(root)
    return [{"object": item.key, "bytes": item.size, "modified": item.modified} for item in _objects(store, folder)]


def status(root: str) -> Dict[str, Any]:
    """给 Desktop 和命令行看的状态：配成什么样、上次备份、上次演练、多少天没提醒完整演练。"""
    record = load(root)
    return {"settings": settings(), "backup": record.get("backup"), "drill": record.get("drill"),
            "running": running(), "fullDrillRemindedAt": record.get("fullDrillRemindedAt")}
