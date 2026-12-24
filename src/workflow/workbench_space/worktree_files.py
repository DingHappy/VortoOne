"""Worktree 文件树与轻量代码快速编辑引擎（ADR-043 Phase 9）。

安全约束：
- 所有目录列举、读取与保存均严格通过 ``resolve_within_worktree`` 限制在受管隔离工作树内，
  拒绝 ``..`` 穿越、绝对路径、逃逸符号链接、``.git`` 与 VortoOne 私有状态目录。
- 自动跳过二进制文件（NUL 字节检测）与超大文件（> 512 KB），避免拖垮浏览器或破坏二进制资产。
- 写入支持乐观并发校验（``expected_sha256``）：若 AI Agent 在后台并发改写了该文件，返回
  ``WorkbenchConflict``（409），绝不静默覆盖 Agent 的改动；写入采用临时文件原子替换。
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Optional

from src.agents.worktree import personal_git, require_personal_git
from src.utils.state_dir import STATE_DIRNAMES
from src.workflow.workbench_space.models import (
    WorkbenchConflict,
    WorkbenchError,
    WorkbenchSecurityError,
)
from src.workflow.workbench_space.worktree_pool import resolve_within_worktree

MAX_EDITABLE_BYTES = 512 * 1024
MAX_TREE_ENTRIES = 500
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


def _is_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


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

    clean_sub = str(subdir or "").strip().replace("\\", "/").strip("/")
    base = resolve_within_worktree(wt, clean_sub) if clean_sub else wt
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
            dirnames[:] = sorted(d for d in dirnames if d not in _IGNORED_DIRS)
            cur = Path(dirpath)
            for fname in sorted(filenames):
                fpath = cur / fname
                if fpath.is_symlink():
                    continue
                rel = str(fpath.relative_to(wt)).replace("\\", "/")
                if needle not in rel.lower():
                    continue
                try:
                    st = fpath.stat()
                except OSError:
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
            if name in _IGNORED_DIRS:
                continue
            if child.is_symlink():
                try:
                    resolved = child.resolve()
                    resolved.relative_to(wt)
                except (OSError, ValueError):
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


def read_worktree_file(worktree_path: str | Path, relative_path: str) -> dict[str, Any]:
    """只读加载工作树内单个文本文件及其 SHA-256 指纹（防二进制与超大文件）。"""
    wt = Path(worktree_path).expanduser().resolve()
    if not wt.is_dir():
        raise WorkbenchError(f"工作树目录不存在：{wt}")
    require_personal_git(wt)

    target = resolve_within_worktree(wt, relative_path)
    if not target.exists():
        raise WorkbenchError(f"文件不存在：{relative_path}")
    if not target.is_file():
        raise WorkbenchError(f"目标不是常规文件：{relative_path}")
    size = target.stat().st_size
    if size > MAX_EDITABLE_BYTES:
        raise WorkbenchError(f"文件体积超过在线快速编辑上限（{MAX_EDITABLE_BYTES // 1024} KB），请使用外部 IDE 打开")
    raw = target.read_bytes()
    if _is_binary(raw):
        raise WorkbenchError("二进制文件不支持在线文本编辑，请使用外部 IDE 打开")
    text = raw.decode("utf-8", errors="replace")
    rel = str(target.relative_to(wt)).replace("\\", "/")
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
    """原子保存工作树内单个文本文件，支持乐观并发 SHA-256 校验（防止覆盖后台 Agent 修改）。"""
    wt = Path(worktree_path).expanduser().resolve()
    if not wt.is_dir():
        raise WorkbenchError(f"工作树目录不存在：{wt}")
    require_personal_git(wt)

    if not isinstance(content, str) or "\x00" in content:
        raise WorkbenchSecurityError("文件内容无效或包含非法空字节")
    encoded = content.encode("utf-8")
    if len(encoded) > MAX_EDITABLE_BYTES:
        raise WorkbenchError(f"写入内容超过上限（{MAX_EDITABLE_BYTES // 1024} KB）")

    target = resolve_within_worktree(wt, relative_path)
    if target.is_dir():
        raise WorkbenchError("不能覆盖同名目录")
    if target.is_symlink():
        raise WorkbenchSecurityError("拒绝直接改写符号链接目标")

    if expected_sha256 is not None:
        current_hash = _sha256_bytes(target.read_bytes()) if target.is_file() else ""
        if current_hash != expected_sha256.strip():
            raise WorkbenchConflict(
                "该文件已被 Agent 或其他进程修改，请先重新加载最新内容后再保存"
            )

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.vorto_tmp_{os.getpid()}")
    try:
        tmp.write_bytes(encoded)
        os.replace(tmp, target)
    except Exception:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        raise

    rel = str(target.relative_to(wt)).replace("\\", "/")
    return {
        "path": rel,
        "size": len(encoded),
        "sha256": _sha256_bytes(encoded),
        "lineCount": content.count("\n") + (1 if content else 0),
    }
