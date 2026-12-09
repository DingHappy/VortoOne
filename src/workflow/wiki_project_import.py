"""从已登记的本地 Git 项目一键导入 README 与 docs/**/*.md 到团队 Wiki。"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from src.workflow.workbench.resident_projects import load_resident_projects

_SKIP_DIRS = frozenset({
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    "target",
    ".vortoone",
    ".next",
    ".turbo",
})
_TOP_LEVEL_DOCS = ("README.md", "ARCHITECTURE.md", "CONTRIBUTING.md", "CHANGELOG.md")
_MAX_FILES = 100
_MAX_FILE_BYTES = 180_000
_H1_RE = re.compile(r"^\s*#\s+(.+?)\s*$", re.MULTILINE)


def _safe_within(root: Path, candidate: Path) -> bool:
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root)
        return not candidate.is_symlink()
    except (OSError, ValueError):
        return False


def _extract_title(text: str, fallback: str) -> str:
    match = _H1_RE.search(text)
    if match:
        title = match.group(1).strip().strip("#").strip()
        if title and len(title) <= 180 and not any(ord(c) < 32 for c in title):
            return title
    return fallback[:180]


def collect_project_markdown_notes(
    project_name: str,
    *,
    include_subdirs: list[str] | None = None,
    max_files: int = _MAX_FILES,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """扫描已登记本地 Git 项目的顶层文档与 docs/**/*.md，返回 (project_entry, notes)。"""
    projects = load_resident_projects()
    entry = next((item for item in projects if item["name"] == project_name), None)
    if entry is None:
        raise LookupError(f"未找到已登记的本地项目：{project_name}")

    repo_root = Path(entry["repo_root"]).resolve()
    if not repo_root.is_dir():
        raise FileNotFoundError(f"项目目录不存在：{repo_root}")

    subdirs = include_subdirs if include_subdirs is not None else ["docs"]
    clean_subdirs: list[str] = []
    for raw in subdirs:
        cleaned = str(raw or "").strip().strip("/")
        if not cleaned:
            continue
        parts = cleaned.split("/")
        if any(part in ("", ".", "..") or "\\" in part for part in parts):
            raise ValueError(f"无效的子目录路径：{raw}")
        clean_subdirs.append("/".join(parts))

    discovered: list[tuple[Path, str]] = []
    seen_paths: set[Path] = set()

    for name in _TOP_LEVEL_DOCS:
        candidate = repo_root / name
        if candidate.is_file() and _safe_within(repo_root, candidate):
            resolved = candidate.resolve()
            if resolved not in seen_paths:
                seen_paths.add(resolved)
                discovered.append((candidate, ""))

    for sub in clean_subdirs:
        base = repo_root / sub
        if not base.is_dir() or not _safe_within(repo_root, base):
            continue
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not d.startswith("."))
            current_dir = Path(dirpath)
            if not _safe_within(repo_root, current_dir):
                continue
            for fname in sorted(filenames):
                if not fname.lower().endswith(".md"):
                    continue
                candidate = current_dir / fname
                if not _safe_within(repo_root, candidate):
                    continue
                resolved = candidate.resolve()
                if resolved in seen_paths:
                    continue
                seen_paths.add(resolved)
                rel_parent = candidate.parent.relative_to(repo_root).as_posix()
                discovered.append((candidate, "" if rel_parent == "." else rel_parent))
                if len(discovered) >= max_files:
                    break
            if len(discovered) >= max_files:
                break

    notes: list[dict[str, Any]] = []
    for path, rel_folder in discovered[:max_files]:
        try:
            if path.stat().st_size > _MAX_FILE_BYTES:
                continue
            body = path.read_text(encoding="utf-8", errors="replace").replace("\0", "")
        except OSError:
            continue
        fallback_title = path.stem if path.stem.lower() != "readme" else f"{project_name} README"
        title = _extract_title(body, fallback_title)
        notes.append({
            "title": title,
            "folder": rel_folder,
            "body": body,
            "tags": [project_name, "project-docs"],
        })
    return entry, notes
