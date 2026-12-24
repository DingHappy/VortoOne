"""独立于模型自述的 Git Diff 解析器与行级批注对账引擎（ADR-043 Phase 1）。

设计原则：
- 仅使用 ``personal_git``（禁用钩子、外部 diff 驱动与 textconv），绝不修改仓库索引（不跑 ``git add``）。
- 显式计入未跟踪新文件，但对大文件与二进制文件设严格上限，避免大构建产物拖垮进程。
- 行级批注对账（``reconcile_annotations``）核对锚定行内容，代码改动漂移后自动标 ``outdated``。
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Iterable, Optional, Sequence

from src.agents.worktree import personal_git, require_personal_git
from src.workflow.workbench_space.models import (
    DiffAnnotationRecord,
    DiffHunk,
    DiffLine,
    FileDiff,
    WorkbenchError,
    WorktreeDiffSnapshot,
)

MAX_DIFF_BYTES = 1_500_000
MAX_FILES = 300
MAX_UNTRACKED_FILE_BYTES = 256 * 1024

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")
_DIFF_HEADER_RE = re.compile(r"^diff --git a/(.+) b/(.+)$")
_NOISE_PREFIXES = (
    ".vortoone/",
    ".vortocode/",
    "__pycache__/",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ruff_cache/",
)


def _is_noise(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/")
    if norm.endswith((".pyc", ".pyo")):
        return True
    parts = norm.split("/")
    for prefix in _NOISE_PREFIXES:
        token = prefix.rstrip("/")
        if token in parts:
            return True
    return False


def _parse_unified_diff(raw_diff: str) -> tuple[list[FileDiff], bool]:
    """解析标准 git unified diff 为结构化 FileDiff 列表。"""
    truncated = False
    if len(raw_diff.encode("utf-8", errors="replace")) > MAX_DIFF_BYTES:
        raw_diff = raw_diff[:MAX_DIFF_BYTES]
        truncated = True

    lines = raw_diff.splitlines()
    files: list[FileDiff] = []
    idx = 0
    total = len(lines)

    while idx < total:
        line = lines[idx]
        m = _DIFF_HEADER_RE.match(line)
        if not m:
            idx += 1
            continue
        if len(files) >= MAX_FILES:
            truncated = True
            break

        old_path_raw, new_path_raw = m.group(1), m.group(2)
        idx += 1

        status: str = "modified"
        old_path: Optional[str] = None
        path = new_path_raw
        is_binary = False
        hunks: list[DiffHunk] = []
        additions = 0
        deletions = 0

        # 读取文件头元信息直到下一个 diff 或 hunk
        while idx < total and not lines[idx].startswith("diff --git ") and not lines[idx].startswith("@@ "):
            meta = lines[idx]
            if meta.startswith("new file mode "):
                status = "added"
            elif meta.startswith("deleted file mode "):
                status = "deleted"
                path = old_path_raw
            elif meta.startswith("rename from "):
                status = "renamed"
                old_path = meta[len("rename from "):].strip()
            elif meta.startswith("rename to "):
                path = meta[len("rename to "):].strip()
            elif meta.startswith("Binary files ") or meta == "GIT binary patch":
                is_binary = True
            idx += 1

        # 解析所有 hunks
        while idx < total and not lines[idx].startswith("diff --git "):
            hm = _HUNK_RE.match(lines[idx])
            if not hm:
                if lines[idx].startswith("Binary files ") or lines[idx] == "GIT binary patch":
                    is_binary = True
                idx += 1
                continue

            old_start = int(hm.group(1))
            old_count = int(hm.group(2)) if hm.group(2) is not None else 1
            new_start = int(hm.group(3))
            new_count = int(hm.group(4)) if hm.group(4) is not None else 1
            header = lines[idx]
            idx += 1

            old_ln = old_start
            new_ln = new_start
            hunk_lines: list[DiffLine] = []

            while idx < total and not lines[idx].startswith("diff --git ") and not lines[idx].startswith("@@ "):
                hline = lines[idx]
                idx += 1
                if hline.startswith("\\ No newline at end of file"):
                    continue
                if hline.startswith("+"):
                    hunk_lines.append(
                        DiffLine(kind="add", old_lineno=None, new_lineno=new_ln, text=hline[1:])
                    )
                    new_ln += 1
                    additions += 1
                elif hline.startswith("-"):
                    hunk_lines.append(
                        DiffLine(kind="del", old_lineno=old_ln, new_lineno=None, text=hline[1:])
                    )
                    old_ln += 1
                    deletions += 1
                elif hline.startswith(" "):
                    hunk_lines.append(
                        DiffLine(kind="context", old_lineno=old_ln, new_lineno=new_ln, text=hline[1:])
                    )
                    old_ln += 1
                    new_ln += 1

            hunks.append(
                DiffHunk(
                    old_start=old_start,
                    old_count=old_count,
                    new_start=new_start,
                    new_count=new_count,
                    header=header,
                    lines=tuple(hunk_lines),
                )
            )

        if not _is_noise(path):
            files.append(
                FileDiff(
                    path=path,
                    old_path=old_path,
                    status=status,  # type: ignore[arg-type]
                    is_binary=is_binary,
                    additions=additions,
                    deletions=deletions,
                    hunks=tuple(hunks),
                )
            )

    return files, truncated


def _untracked_file_diff(worktree: Path, rel_path: str) -> Optional[FileDiff]:
    if _is_noise(rel_path):
        return None
    target = worktree / rel_path
    if target.is_symlink() or not target.is_file():
        return None
    try:
        raw = target.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:8192] or len(raw) > MAX_UNTRACKED_FILE_BYTES:
        return FileDiff(
            path=rel_path,
            old_path=None,
            status="untracked",
            is_binary=True,
            additions=0,
            deletions=0,
            hunks=(),
        )
    text_lines = raw.decode("utf-8", errors="replace").splitlines()
    diff_lines = tuple(
        DiffLine(kind="add", old_lineno=None, new_lineno=i, text=content)
        for i, content in enumerate(text_lines, start=1)
    )
    hunk = (
        DiffHunk(
            old_start=0,
            old_count=0,
            new_start=1,
            new_count=len(diff_lines),
            header=f"@@ -0,0 +1,{len(diff_lines)} @@",
            lines=diff_lines,
        ),
    ) if diff_lines else ()
    return FileDiff(
        path=rel_path,
        old_path=None,
        status="untracked",
        is_binary=False,
        additions=len(diff_lines),
        deletions=0,
        hunks=hunk,
    )


def collect_worktree_diff(
    worktree_path: str | Path,
    *,
    base_commit: Optional[str] = None,
) -> WorktreeDiffSnapshot:
    """只读收集 worktree 相对 ``base_commit``（默认 HEAD）的全部改动与未跟踪文件。"""
    wt = Path(worktree_path).resolve()
    if not wt.is_dir():
        raise WorkbenchError(f"工作树目录不存在：{wt}")
    require_personal_git(wt)

    head_res = personal_git(wt, "rev-parse", "HEAD", check=False)
    head_commit = head_res.stdout.strip() if head_res.returncode == 0 else ""
    branch_res = personal_git(wt, "rev-parse", "--abbrev-ref", "HEAD", check=False)
    branch = branch_res.stdout.strip() if branch_res.returncode == 0 else ""

    target_base = (base_commit or "").strip() or head_commit
    if not target_base:
        raise WorkbenchError("无法确定工作树的基准提交（HEAD 不存在）")

    verify_base = personal_git(wt, "rev-parse", "--verify", f"{target_base}^{{commit}}", check=False)
    if verify_base.returncode != 0:
        raise WorkbenchError(f"无效的基准提交：{target_base}")
    resolved_base = verify_base.stdout.strip()

    diff_res = personal_git(
        wt,
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--find-renames",
        "--unified=3",
        resolved_base,
        check=False,
    )
    if diff_res.returncode != 0:
        raise WorkbenchError((diff_res.stderr or "读取 git diff 失败").strip()[:300])

    files, truncated = _parse_unified_diff(diff_res.stdout or "")
    seen_paths = {item.path for item in files}

    untracked_res = personal_git(wt, "ls-files", "--others", "--exclude-standard", "-z", check=False)
    if untracked_res.returncode == 0 and untracked_res.stdout:
        for rel in untracked_res.stdout.split("\0"):
            if not rel or rel in seen_paths:
                continue
            if len(files) >= MAX_FILES:
                truncated = True
                break
            entry = _untracked_file_diff(wt, rel)
            if entry is not None:
                files.append(entry)
                seen_paths.add(rel)

    total_add = sum(item.additions for item in files)
    total_del = sum(item.deletions for item in files)
    return WorktreeDiffSnapshot(
        worktree_path=str(wt),
        base_commit=resolved_base,
        head_commit=head_commit,
        branch=branch,
        truncated=truncated,
        total_additions=total_add,
        total_deletions=total_del,
        files=tuple(files),
    )


def _extract_range_snippet(file_diff: FileDiff, side: str, start_line: int, end_line: int) -> Optional[str]:
    """从结构化 Diff 中按 side 与行号范围提取当前代码行片段；缺失任何目标行则返回 None。"""
    by_line: dict[int, str] = {}
    for hunk in file_diff.hunks:
        for line in hunk.lines:
            lineno = line.old_lineno if side == "old" else line.new_lineno
            if lineno is not None:
                by_line[lineno] = line.text
    collected: list[str] = []
    for ln in range(start_line, end_line + 1):
        if ln not in by_line:
            return None
        collected.append(by_line[ln])
    return "\n".join(collected)


def reconcile_annotations(
    snapshot: WorktreeDiffSnapshot,
    annotations: Iterable[DiffAnnotationRecord],
) -> list[str]:
    """核对未决批注与最新 Diff，返回已漂移失效（应标为 outdated）的批注 ID 列表。"""
    by_path = {item.path: item for item in snapshot.files}
    outdated_ids: list[str] = []
    for ann in annotations:
        if ann.status not in {"open", "sent"}:
            continue
        file_diff = by_path.get(ann.file_path)
        if file_diff is None or file_diff.is_binary:
            outdated_ids.append(ann.id)
            continue
        current_snippet = _extract_range_snippet(file_diff, ann.side, ann.start_line, ann.end_line)
        if current_snippet is None:
            outdated_ids.append(ann.id)
            continue
        if ann.line_snippet and current_snippet.strip() != ann.line_snippet.strip():
            outdated_ids.append(ann.id)
    return outdated_ids


def format_annotations_prompt(
    annotations: Sequence[DiffAnnotationRecord],
    *,
    extra_instruction: str = "",
) -> str:
    """将选中的行级 Diff 批注打包成确定性修改清单，发回给任意 ToolSession 执行修正。"""
    if not annotations and not extra_instruction.strip():
        raise WorkbenchError("没有可发送的批注或指令")
    parts: list[str] = []
    if extra_instruction.strip():
        parts.append(extra_instruction.strip())
    if annotations:
        parts.append("请按以下行级代码评审批注逐条修改，并在改完后运行相关测试：")
        for idx, ann in enumerate(annotations, start=1):
            line_span = (
                f"L{ann.start_line}"
                if ann.start_line == ann.end_line
                else f"L{ann.start_line}-L{ann.end_line}"
            )
            block = [f"{idx}. 文件 `{ann.file_path}`（{ann.side} 侧 {line_span}）：{ann.comment}"]
            if ann.line_snippet.strip():
                quoted = "\n".join(f"   > {row}" for row in ann.line_snippet.splitlines()[:12])
                block.append(quoted)
            parts.append("\n".join(block))
    return "\n\n".join(parts)
