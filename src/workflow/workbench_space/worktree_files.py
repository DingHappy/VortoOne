"""Worktree 文件树与轻量代码快速编辑引擎（ADR-043 Phase 9）。

安全约束：
- 所有目录列举、读取与保存均严格通过 ``resolve_within_worktree`` 限制在受管隔离工作树内，
  拒绝 ``..`` 穿越、绝对路径、逃逸符号链接、``.git`` 与 VortoOne 私有状态目录。
- 自动跳过二进制文件（NUL 字节检测）与超大文件（> 512 KB），避免拖垮浏览器或破坏二进制资产。
- 既有文件必须提供原始 SHA-256。同路径保存串行；不遵守锁的外部编辑在提交前再次核对，
  支持原子交换的文件系统还会检查被换出的版本。
"""

from __future__ import annotations

import ctypes
import errno
import hashlib
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
from typing import Any, Optional
import uuid

from src.agents.worktree import personal_git, require_personal_git
from src.utils.state_dir import STATE_DIRNAMES
from src.workflow.workbench_space.bootstrap import _entry, _plain
from src.workflow.workbench_space.models import (
    WorkbenchConflict,
    WorkbenchError,
    WorkbenchSecurityError,
)
from src.workflow.workbench_space.worktree_pool import resolve_within_worktree

MAX_EDITABLE_BYTES = 512 * 1024
MAX_TREE_ENTRIES = 500
_SAVE_LOCKS = tuple(threading.Lock() for _ in range(128))
_CONFLICT = "该文件已被 Agent 或其他进程修改，请先重新加载最新内容后再保存"
_IGNORED_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".venv",
        "venv",
        "dist",
        "build",
        "target",
        ".next",
        ".turbo",
        *STATE_DIRNAMES,
    }
)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _temporary(name: str) -> bool:
    return name.startswith(".vortoone-save-") and name.endswith(".tmp")


def _relative(wt: Path, raw: str) -> str:
    # resolve_within_worktree 会解析内部软链。编辑器保留原路径身份，不允许通过别名写文件。
    if not isinstance(raw, str) or raw != raw.strip() or "\\" in raw or "\x00" in raw:
        raise WorkbenchSecurityError("无效的工作树相对路径")
    current = wt
    for part in raw.split("/"):
        if (
            part in ("", ".", "..") or part.casefold() in {".git", *STATE_DIRNAMES}
            or _temporary(part) or (os.name == "nt" and (":" in part or part.endswith((" ", "."))))
        ):
            raise WorkbenchSecurityError("拒绝访问工作树之外或保留路径")
        current = current / part
        if current.is_symlink():
            raise WorkbenchSecurityError("拒绝通过符号链接访问文件")
    if resolve_within_worktree(wt, raw) != current:
        raise WorkbenchSecurityError("目标路径已改变")
    return raw


def _dirty_paths(wt: Path) -> set[str]:
    try:
        res = personal_git(wt, "status", "--porcelain=v1", "--untracked-files=all", "-z", check=False)
        if res.returncode != 0:
            return set()
        out: set[str] = set()
        entries = [item for item in (res.stdout or "").split("\0") if item]
        idx = 0
        while idx < len(entries):
            entry = entries[idx]
            idx += 1
            if len(entry) < 4:
                continue
            x, y = entry[0], entry[1]
            rel = entry[3:]
            if x in ("R", "C") or y in ("R", "C"):
                if idx < len(entries):
                    idx += 1
            out.add(rel.replace("\\", "/"))
        return out
    except Exception:
        return set()


def list_worktree_files(
    worktree_path: str | Path,
    *,
    subdir: str = "",
    query: str = "",
    limit: int = MAX_TREE_ENTRIES,
) -> dict[str, Any]:
    """列出隔离工作树内的文件与目录（支持子目录浏览与文件名过滤，标注 Git 改动状态）。"""
    wt = Path(worktree_path).expanduser().resolve()
    if not wt.is_dir():
        raise WorkbenchError(f"工作树目录不存在：{wt}")
    require_personal_git(wt)

    clean_sub = _relative(wt, subdir) if subdir else ""
    base = wt / clean_sub
    if not base.is_dir():
        raise WorkbenchError(f"目标路径不是目录：{clean_sub or '.'}")

    cap = max(1, min(int(limit), MAX_TREE_ENTRIES))
    needle = str(query or "").strip().lower()
    dirty = _dirty_paths(wt)
    entries: list[dict[str, Any]] = []
    truncated = False

    if needle:
        # 递归文件名快速检索（跳过常见构建噪音目录与逃逸软链）
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if d.casefold() not in _IGNORED_DIRS and not _temporary(d))
            cur = Path(dirpath)
            for fname in sorted(filenames):
                fpath = cur / fname
                if fpath.is_symlink() or _temporary(fname) or fname.casefold() in _IGNORED_DIRS:
                    continue
                rel = str(fpath.relative_to(wt)).replace("\\", "/")
                if needle not in rel.lower():
                    continue
                try:
                    st = fpath.stat()
                except OSError:
                    continue
                if not _plain(st, stat.S_IFREG):
                    continue
                entries.append(
                    {
                        "path": rel,
                        "name": fname,
                        "kind": "file",
                        "size": st.st_size,
                        "dirty": rel in dirty,
                    }
                )
                if len(entries) >= cap:
                    truncated = True
                    break
            if truncated:
                break
    else:
        children = sorted(
            base.iterdir(),
            key=lambda p: (0 if p.is_dir() else 1, p.name.lower()),
        )
        for child in children:
            name = child.name
            if name.casefold() in _IGNORED_DIRS or _temporary(name) or child.is_symlink():
                continue
            rel = str(child.relative_to(wt)).replace("\\", "/")
            if child.is_dir():
                dir_dirty = any(p == rel or p.startswith(rel + "/") for p in dirty)
                entries.append(
                    {
                        "path": rel,
                        "name": name,
                        "kind": "dir",
                        "size": 0,
                        "dirty": dir_dirty,
                    }
                )
            elif child.is_file():
                try:
                    size = child.stat().st_size
                except OSError:
                    size = 0
                entries.append(
                    {
                        "path": rel,
                        "name": name,
                        "kind": "file",
                        "size": size,
                        "dirty": rel in dirty,
                    }
                )
            if len(entries) >= cap:
                truncated = True
                break

    return {
        "dir": clean_sub,
        "query": needle,
        "entries": entries,
        "truncated": truncated,
    }


def _snapshot(leaf: str, parent: Optional[int]) -> tuple[bytes, os.stat_result]:
    """按已打开的父目录取有限快照，避免并发修改后继续读取超限文件。"""
    before = os.stat(leaf, dir_fd=parent, follow_symlinks=False)
    if not _plain(before, stat.S_IFREG):
        raise WorkbenchSecurityError("仅支持编辑普通文件")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(leaf, flags, dir_fd=parent), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not _plain(info, stat.S_IFREG) or not os.path.samestat(before, info):
            raise WorkbenchConflict(_CONFLICT)
        data = stream.read(MAX_EDITABLE_BYTES + 1)
        if len(data) > MAX_EDITABLE_BYTES:
            raise WorkbenchError(f"文件体积超过在线快速编辑上限（{MAX_EDITABLE_BYTES // 1024} KB）")
        if info.st_size != len(data) or os.fstat(stream.fileno()).st_ctime_ns != info.st_ctime_ns:
            raise WorkbenchConflict(_CONFLICT)
    if b"\0" in data:
        raise WorkbenchError("二进制文件不支持在线文本编辑，请使用外部 IDE 打开")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as err:
        raise WorkbenchError("仅支持 UTF-8 文本，请使用外部 IDE 打开") from err
    return data, info


def _matches(leaf: str, parent: Optional[int], data: bytes, info: os.stat_result) -> bool:
    try:
        raw, current = _snapshot(leaf, parent)
    except (OSError, WorkbenchError):
        return False
    # rename / 创建硬链接会改变 ctime，比较 inode、内容、权限及 mtime。
    return (
        os.path.samestat(current, info) and current.st_mode == info.st_mode
        and current.st_mtime_ns == info.st_mtime_ns and raw == data
    )


def _exchange(parent: Optional[int], first: str, second: str) -> bool:
    """原子互换两个目录项，保留外部编辑器在最后一次检查之后提交的版本。"""
    if parent is None or sys.platform not in ("darwin", "linux"):
        return False
    libc = ctypes.CDLL(None, use_errno=True)
    func = getattr(libc, "renameatx_np" if sys.platform == "darwin" else "renameat2", None)
    if func is None:
        return False
    func.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    func.restype = ctypes.c_int
    # Darwin RENAME_SWAP 与 Linux RENAME_EXCHANGE 都是 0x2。
    if func(parent, os.fsencode(first), parent, os.fsencode(second), 2) == 0:
        return True
    error = ctypes.get_errno()
    if error in (errno.ENOSYS, errno.ENOTSUP, errno.EINVAL):
        return False
    raise OSError(error, os.strerror(error))


def _recover(wt: Path, displaced: str, parent: Optional[int]) -> str:
    """仅发生最终竞态时保留文件，放在 Git 元数据中，避免被普通工作树暂存操作带入。"""
    result = personal_git(wt, "rev-parse", "--path-format=absolute", "--git-common-dir", check=False)
    if not result.returncode and result.stdout.strip():
        try:
            directory = Path(tempfile.mkdtemp(prefix="vortoone-recovery-", dir=result.stdout.rstrip("\n")))
            backup = directory / "displaced"
            os.rename(displaced, backup, src_dir_fd=parent)
            return str(backup)
        except OSError:
            pass
    # 存储设备故障或跨卷移动失败时，不能删除唯一的冲突副本。
    return f"原文件同目录下的 {Path(displaced).name}"


def _temp_name(leaf: str) -> str:
    return str(Path(leaf).with_name(f".vortoone-save-{uuid.uuid4().hex}.tmp"))


def _install(
    wt: Path, leaf: str, parent: Optional[int], encoded: bytes,
    previous: Optional[tuple[bytes, os.stat_result]],
) -> None:
    temp = _temp_name(leaf)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(temp, flags, 0o600, dir_fd=parent)
    cleanup = {temp}
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            if previous:
                mode = previous[1].st_mode & 0o777
                if hasattr(os, "fchmod"):
                    os.fchmod(stream.fileno(), mode)
                else:
                    os.chmod(temp, mode)
            os.fsync(stream.fileno())
            written = os.fstat(stream.fileno())

        if previous is None:
            # 创建必须是排他的，不能让 os.replace 覆盖其他进程刚创建的文件。
            os.link(temp, leaf, src_dir_fd=parent, dst_dir_fd=parent)
            return
        if not _matches(leaf, parent, *previous):
            raise WorkbenchConflict(_CONFLICT)

        if _exchange(parent, temp, leaf):
            displaced = temp
            cleanup.remove(temp)
            if not _matches(displaced, parent, *previous):
                # 若目标仍是本次写入的版本，换回外部版本。再次发生竞争则保留被换出的内容。
                if _matches(leaf, parent, encoded, written) and _exchange(parent, temp, leaf):
                    if _matches(temp, parent, encoded, written):
                        cleanup.add(temp)
                        raise WorkbenchConflict(_CONFLICT)
                recovery = _recover(wt, displaced, parent)
                raise WorkbenchConflict(f"{_CONFLICT}。冲突版本保存在 {recovery}")
            cleanup.add(temp)
        else:
            # 无原子交换时用硬链接保护旧 inode，可发现原地并发写入。外部进程同时
            # rename 的最后一瞬间没有可移植的条件替换原语，故在替换前再次复核。
            backup = _temp_name(leaf)
            os.link(leaf, backup, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
            cleanup.add(backup)
            if not _matches(leaf, parent, *previous):
                raise WorkbenchConflict(_CONFLICT)
            os.replace(temp, leaf, src_dir_fd=parent, dst_dir_fd=parent)
            cleanup.remove(temp)
            if not _matches(backup, parent, *previous):
                cleanup.remove(backup)
                recovery = _recover(wt, backup, parent)
                raise WorkbenchConflict(f"{_CONFLICT}。冲突版本保存在 {recovery}")
        if not _matches(leaf, parent, encoded, written):
            raise WorkbenchConflict(_CONFLICT)
    finally:
        for name in cleanup:
            try:
                os.unlink(name, dir_fd=parent)
            except FileNotFoundError:
                pass


def read_worktree_file(worktree_path: str | Path, relative_path: str) -> dict[str, Any]:
    """只读加载工作树内单个 UTF-8 文件及其原始字节 SHA-256。"""
    wt = Path(worktree_path).expanduser().resolve()
    if not wt.is_dir():
        raise WorkbenchError(f"工作树目录不存在：{wt}")
    require_personal_git(wt)
    rel = _relative(wt, relative_path)
    try:
        with _entry(wt, rel) as (leaf, parent):
            raw, _ = _snapshot(leaf, parent)
    except OSError as err:
        raise WorkbenchError(f"文件不存在或无法读取：{rel}") from err
    text = raw.decode("utf-8")
    return {
        "path": rel,
        "content": text,
        "size": len(raw),
        "sha256": _sha256_bytes(raw),
        "lineCount": text.count("\n") + (1 if text else 0),
    }


def write_worktree_file(
    worktree_path: str | Path,
    relative_path: str,
    *,
    content: str,
    expected_sha256: Optional[str] = None,
) -> dict[str, Any]:
    """保存既有文件要求提供读时 SHA-256；缺省或空指纹只可排他创建新文件。"""
    wt = Path(worktree_path).expanduser().resolve()
    if not wt.is_dir():
        raise WorkbenchError(f"工作树目录不存在：{wt}")
    require_personal_git(wt)
    rel = _relative(wt, relative_path)
    if not isinstance(content, str) or "\x00" in content:
        raise WorkbenchSecurityError("文件内容无效或包含非法空字节")
    try:
        encoded = content.encode("utf-8")
    except UnicodeEncodeError as err:
        raise WorkbenchError("仅支持有效的 UTF-8 文本") from err
    if len(encoded) > MAX_EDITABLE_BYTES:
        raise WorkbenchError(f"写入内容超过上限（{MAX_EDITABLE_BYTES // 1024} KB）")

    expected = (expected_sha256 or "").strip()
    lock = _SAVE_LOCKS[hash(str(wt / rel).casefold()) % len(_SAVE_LOCKS)]
    try:
        with lock, _entry(wt, rel, create_parents=not expected) as (leaf, parent):
            try:
                previous = _snapshot(leaf, parent)
            except FileNotFoundError:
                previous = None
            if previous is not None and not expected:
                raise WorkbenchConflict("保存已有文件必须提供读取时的 SHA-256，请先加载文件")
            if expected and (previous is None or _sha256_bytes(previous[0]) != expected):
                raise WorkbenchConflict(_CONFLICT)
            _install(wt, leaf, parent, encoded, previous)
    except (FileNotFoundError, FileExistsError, NotADirectoryError) as err:
        raise WorkbenchConflict(_CONFLICT) from err
    except OSError as err:
        raise WorkbenchError(f"保存失败，请检查文件权限和可用空间：{rel}") from err

    return {
        "path": rel,
        "size": len(encoded),
        "sha256": _sha256_bytes(encoded),
        "lineCount": content.count("\n") + (1 if content else 0),
    }
