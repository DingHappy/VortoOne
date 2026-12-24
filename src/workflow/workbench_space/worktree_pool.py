"""受管 Worktree 池（ADR-043 Phase 1）。

让同一工作桌下的多个工具会话（例如并行 Claude Code 与 Codex）各自拥有独立的
``.vortoone/worktrees/wb-<id>`` 隔离副本与 ``vorto/wb-<id>`` 分支，绝不碰主工作区。
所有 Git 操作经 ``personal_git`` + ``require_personal_git`` 隔离钩子与外部驱动，
并按仓库根加进程内串行锁避免并行建删 worktree 争抢 ``.git`` 元数据。
"""

from __future__ import annotations

from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
import re
import threading
from typing import Any, Iterator, Optional
import uuid

from src.agents.worktree import (
    checkout_personal_worktree,
    personal_git,
    remove_worktree,
    require_personal_git,
)
from src.agents.worktree_bindings import forget_worktree_binding, record_worktree_binding
from src.utils.state_dir import STATE_DIRNAMES, ensure_state_gitignore, state_dir
from src.workflow.workbench_space.models import (
    ManagedWorktree,
    WorkbenchConflict,
    WorkbenchError,
    WorkbenchSecurityError,
)

WORKBENCH_PREFIX = "wb-"
BRANCH_PREFIX = "vorto/wb-"
_SAFE_HINT_RE = re.compile(r"[^a-z0-9-]+")

_LOCKS_GUARD = threading.Lock()
_REPO_LOCKS: dict[str, threading.Lock] = {}


def _repo_lock(repo_root: str) -> threading.Lock:
    with _LOCKS_GUARD:
        lock = _REPO_LOCKS.get(repo_root)
        if lock is None:
            lock = threading.Lock()
            _REPO_LOCKS[repo_root] = lock
        return lock


def _worktrees_root(repo_root: str | Path) -> Path:
    return (state_dir(repo_root) / "worktrees").resolve()


def resolve_git_repo_root(path: str | Path) -> Path:
    """核验并规范化本地 Git 仓库根目录，拒绝含恶意外部 Git 助手的仓库。"""
    candidate = Path(path).expanduser().resolve()
    if not candidate.is_dir():
        raise WorkbenchError(f"仓库目录不存在：{candidate}")
    res = personal_git(candidate, "rev-parse", "--show-toplevel", check=False)
    if res.returncode != 0 or not res.stdout.strip():
        raise WorkbenchError(f"指定目录不是有效的 Git 仓库：{candidate}")
    top = Path(res.stdout.strip()).resolve()
    require_personal_git(top)
    return top


def resolve_within_worktree(worktree_path: str | Path, relative_path: str) -> Path:
    """将相对路径严格限定在 worktree 目录内，阻止路径穿越、符号链接逃逸与 .git 篡改。"""
    if not isinstance(relative_path, str) or not relative_path.strip() or "\x00" in relative_path:
        raise WorkbenchSecurityError("无效的目标路径")
    raw = relative_path.strip().replace("\\", "/")
    if raw.startswith("/") or Path(raw).is_absolute():
        raise WorkbenchSecurityError("不允许使用绝对路径越出隔离工作树")
    parts = Path(raw).parts
    if any(part in ("..", "") for part in parts):
        raise WorkbenchSecurityError("不允许包含父目录跳转（..）")
    if parts and (parts[0] == ".git" or parts[0] in STATE_DIRNAMES):
        raise WorkbenchSecurityError("不允许访问 Git 元数据或 VortoOne 私有状态目录")

    root = Path(worktree_path).resolve()
    if not root.is_dir():
        raise WorkbenchError(f"工作树目录不存在：{root}")

    # 逐级检查符号链接目标，防止通过软链跳出 worktree
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink():
            target = current.resolve()
            try:
                target.relative_to(root)
            except ValueError as error:
                raise WorkbenchSecurityError("拒绝通过符号链接访问工作树之外的路径") from error

    resolved = (root / raw).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as error:
        raise WorkbenchSecurityError("目标路径越出隔离工作树范围") from error
    return resolved


def create_managed_worktree(
    repo_root: str | Path,
    *,
    session_hint: str = "",
    base_ref: str = "HEAD",
) -> ManagedWorktree:
    """在 ``.vortoone/worktrees/wb-*`` 下创建一个带独立 ``vorto/wb-*`` 分支的隔离工作树。"""
    top = resolve_git_repo_root(repo_root)
    slug = _SAFE_HINT_RE.sub("-", (session_hint or "").lower()).strip("-")[:16]
    token = uuid.uuid4().hex[:8]
    wid = f"{WORKBENCH_PREFIX}{slug}-{token}" if slug else f"{WORKBENCH_PREFIX}{token}"
    branch_name = f"{BRANCH_PREFIX}{slug}-{token}" if slug else f"{BRANCH_PREFIX}{token}"

    with _repo_lock(str(top)):
        ensure_state_gitignore(str(top))
        ref_check = personal_git(top, "rev-parse", "--verify", f"{base_ref}^{{commit}}", check=False)
        if ref_check.returncode != 0 or not ref_check.stdout.strip():
            raise WorkbenchError(f"无法解析基准分支或提交：{base_ref}")
        base_commit = ref_check.stdout.strip()

        wt_root = _worktrees_root(top)
        wt_root.mkdir(parents=True, exist_ok=True)
        wt_path = (wt_root / wid).resolve()
        if wt_path.exists():
            raise WorkbenchError("目标隔离工作树已存在，未覆盖")

        add = personal_git(
            top,
            "worktree",
            "add",
            "--no-checkout",
            "-b",
            branch_name,
            str(wt_path),
            base_commit,
            check=False,
        )
        if add.returncode != 0:
            raise WorkbenchError((add.stderr or "创建隔离工作树失败").strip()[:300])

        try:
            checkout_personal_worktree(wt_path)
            from src.workflow.workbench_space.bootstrap import copy_worktree_includes

            copied = copy_worktree_includes(top, wt_path)
            record_worktree_binding(str(top), wid)
        except Exception:
            remove_worktree(top, wt_path, personal=True)
            personal_git(top, "branch", "-D", branch_name, check=False)
            raise

    return ManagedWorktree(
        worktree_id=wid,
        repo_root=str(top),
        worktree_path=str(wt_path),
        branch_name=branch_name,
        base_commit=base_commit,
        included_files=tuple(copied),
    )


@contextmanager
def locked_managed_worktree(repo_root: str, worktree_path: str, branch: str) -> Iterator[None]:
    """与创建、清理共用仓库锁。目录残留时绝不能让 Git 退回父仓库。"""
    top = Path(repo_root)
    wt = Path(worktree_path)
    with _repo_lock(repo_root):
        if (
            not wt.is_dir() or wt.resolve() != wt or wt.parent != _worktrees_root(top)
            or not wt.name.startswith(WORKBENCH_PREFIX) or not branch.startswith(BRANCH_PREFIX)
            or resolve_git_repo_root(wt) != wt
        ):
            raise WorkbenchConflict("隔离工作树已失效，请重新创建会话")
        require_personal_git(top)
        result = personal_git(top, "worktree", "list", "--porcelain", "-z", check=False)
        for entry in result.stdout.split("\0\0") if result.returncode == 0 else ():
            fields = entry.split("\0")
            if fields[0] == f"worktree {wt}" and f"branch refs/heads/{branch}" in fields:
                yield
                return
        raise WorkbenchConflict("工作树已移除或分支发生变化，请核对后重新操作")


def worktree_status(worktree_path: str | Path) -> dict[str, Any]:
    """只读读取工作树当前分支、HEAD 提交与改动概况。"""
    wt = Path(worktree_path).resolve()
    if not wt.is_dir():
        raise WorkbenchError(f"工作树目录不存在：{wt}")
    require_personal_git(wt)

    head = personal_git(wt, "rev-parse", "HEAD", check=False).stdout.strip()
    branch = personal_git(wt, "rev-parse", "--abbrev-ref", "HEAD", check=False).stdout.strip()
    status = personal_git(wt, "status", "--porcelain=v1", "--untracked-files=all", "-z", check=False)
    if status.returncode:
        raise WorkbenchConflict(f"无法核对工作树改动，已保留目录：{wt}")
    porcelain = status.stdout or ""

    staged = 0
    unstaged = 0
    untracked = 0
    entries = [item for item in porcelain.split("\0") if item]
    idx = 0
    while idx < len(entries):
        entry = entries[idx]
        idx += 1
        if len(entry) < 3:
            continue
        x, y = entry[0], entry[1]
        if x in ("R", "C") or y in ("R", "C"):
            idx += 1  # porcelain -z 对重命名多吐一个原路径项
        if x == "?" and y == "?":
            untracked += 1
        else:
            if x != " ":
                staged += 1
            if y != " ":
                unstaged += 1

    return {
        "worktree_path": str(wt),
        "branch": branch,
        "head_commit": head,
        "dirty": bool(staged or unstaged or untracked),
        "staged": staged,
        "unstaged": unstaged,
        "untracked": untracked,
    }


def list_managed_worktrees(
    repo_root: str | Path, *, paths: Optional[set[str]] = None
) -> list[dict[str, Any]]:
    """列出属于本仓库、且位于 ``.vortoone/worktrees/wb-*`` 下的受管工作台工作树。"""
    top = resolve_git_repo_root(repo_root)
    wt_root = _worktrees_root(top)
    if not wt_root.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for child in sorted(wt_root.iterdir()):
        if paths is not None and str(child) not in paths:
            continue
        if child.is_symlink() or not child.is_dir() or not child.name.startswith(WORKBENCH_PREFIX):
            continue
        try:
            info = worktree_status(child)
            info["worktree_id"] = child.name
            items.append(info)
        except Exception:
            items.append(
                {
                    "worktree_id": child.name,
                    "worktree_path": str(child.resolve()),
                    "branch": "",
                    "head_commit": "",
                    "dirty": False,
                    "unreadable": True,
                }
            )
    return items


def check_worktree_removal(
    repo_root: str | Path, worktree_path: str | Path, *, discard_changes: bool = False
) -> tuple[Path, Path]:
    """清理前检查受管范围和未提交内容。结束运行中的会话不等于丢弃改动。"""
    top = resolve_git_repo_root(repo_root)
    target = Path(worktree_path).resolve()
    if target.parent != _worktrees_root(top) or not target.name.startswith(WORKBENCH_PREFIX):
        raise WorkbenchSecurityError("只允许清理 .vortoone/worktrees 下的受管工作树（wb-*）")
    if target.exists():
        if resolve_git_repo_root(target) != target:
            raise WorkbenchSecurityError("目录不是独立的 Git 工作树")
        if not discard_changes and worktree_status(target)["dirty"]:
            raise WorkbenchConflict(f"工作树有未提交或未跟踪文件，请先提交或保留工作树：{target}")
    return top, target


def remove_managed_worktree(
    repo_root: str | Path,
    worktree_path: str | Path,
    *,
    delete_branch: bool = False,
    branch_name: Optional[str] = None,
    discard_changes: bool = False,
    lease: Optional[AbstractContextManager[None]] = None,
) -> None:
    """仅显式确认丢弃改动时才允许 Git 强制清理。Git 拒绝时绝不递归删除目录。"""
    top = resolve_git_repo_root(repo_root)
    with _repo_lock(str(top)), (lease if lease is not None else nullcontext()):
        _, target = check_worktree_removal(top, worktree_path, discard_changes=discard_changes)
        if not target.exists():
            return
        detected_branch = branch_name
        if delete_branch or lease is not None:
            actual = personal_git(target, "rev-parse", "--abbrev-ref", "HEAD", check=False).stdout.strip()
            if not actual.startswith(BRANCH_PREFIX) or (detected_branch and detected_branch != actual):
                raise WorkbenchSecurityError("只允许自动删除当前 vorto/wb-* 隔离分支")
            detected_branch = actual
        flags = ("--force",) if discard_changes else ()
        removed = personal_git(top, "worktree", "remove", *flags, str(target), check=False)
        if removed.returncode:
            raise WorkbenchConflict(f"Git 拒绝清理工作树，请检查改动或锁定状态：{target}")
        forget_worktree_binding(str(top), target.name)
        if delete_branch and detected_branch:
            personal_git(top, "branch", "-D", detected_branch, check=False)
