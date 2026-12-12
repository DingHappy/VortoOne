"""Local Git baselines for owner-private Codex project copies. Never fetch or move a project ref."""
from __future__ import annotations

import re
import unicodedata

from src.agents.worktree import _DIFF_ARTIFACT_IGNORES, personal_git, require_personal_git


def _commit(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", value):
        raise ValueError("个人 Codex 的项目基线无效")
    return value


def _ref(repo, name: str) -> str | None:
    check = personal_git(repo, "rev-parse", "--verify", "--quiet", name, check=False)
    if check.returncode == 1 and not check.stderr:
        return None
    check.check_returncode()
    return _commit(check.stdout.strip())


def mainline(repo) -> tuple[str, str]:
    """Use the local counterpart of origin's default, or a local convention on an unconfigured repo."""
    prefix = "refs/remotes/origin/"
    default = personal_git(repo, "symbolic-ref", "--quiet", prefix + "HEAD", check=False)
    if default.returncode not in (0, 1):
        default.check_returncode()
    ref = default.stdout.strip()
    names = [ref[len(prefix):]] if ref.startswith(prefix) else ["main", "master"]
    for name in names:
        head = _ref(repo, f"refs/heads/{name}")
        if head:
            return name, head
    return "HEAD", _commit(personal_git(repo, "rev-parse", "--verify", "HEAD").stdout.strip())


def _ancestor(repo, old: str, target: str) -> bool:
    result = personal_git(repo, "merge-base", "--is-ancestor", _commit(old), _commit(target), check=False)
    if result.returncode not in (0, 1):
        result.check_returncode()
    return result.returncode == 0


def included(repo, head: str, target: str) -> bool:
    """Recognize ordinary merges and exact path contents after squash/cherry-pick, never fuzzy matches."""
    if _ancestor(repo, head, target):
        return True
    # Require a single-parent delivery based on this history. Compare tree entries (including
    # deletions and file modes), not subjects, patch whitespace, filename patterns or model opinions.
    parents = personal_git(repo, "rev-list", "-1", "--parents", head).stdout.split()
    if len(parents) != 2 or not _ancestor(repo, parents[1], target):
        return False

    def changed(left, right):
        names = personal_git(repo, "diff", "--no-renames", "--no-ext-diff", "--no-textconv",
                             "--name-only", "-z", left, right, "--").stdout
        return set(names.split("\0")) - {""}

    touched = changed(parents[1], head)
    return bool(touched) and touched.isdisjoint(changed(head, target))


def matching_snapshot(path, old: str, target: str) -> str | None:
    """Bounded proof for legacy handoffs: even the unchanged files must match an integrated tree."""
    if old == target or not _ancestor(path, old, target):
        return None
    tree = personal_git(path, "write-tree").stdout.strip()
    log = personal_git(path, "log", "--format=%H %T", "-64", "--ancestry-path", f"{old}..{target}", "--")
    for line in log.stdout.splitlines():
        commit, candidate = line.split()
        if tree == candidate:
            return _commit(commit)
    return None


def _check_untracked(path, target):
    # Git can overwrite ignored files on checkout. Also check directory/file collisions,
    # including case-only differences on default macOS filesystems.
    excludes = [f"--exclude={pattern}" for pattern in _DIFF_ARTIFACT_IGNORES]
    if personal_git(path, "ls-files", "--others", "--exclude-standard", *excludes, "-z").stdout:
        raise ValueError("项目副本还保留改动，未同步主线，请先在 Codex 核对")
    others = personal_git(path, "ls-files", "--others", "--directory", "-z").stdout
    if not others:
        return

    def names(output):
        return {unicodedata.normalize("NFC", name.rstrip("/")).casefold() for name in output.split("\0") if name}

    files = names(personal_git(path, "ls-tree", "-r", "--name-only", "-z", target).stdout)
    parents = {name.rsplit("/", 1)[0] for name in files if "/" in name}
    dirs = set()
    while parents:
        dirs.update(parents)
        parents = {name.rsplit("/", 1)[0] for name in parents if "/" in name}
    for name in names(others):
        if name in dirs or name in files:
            raise ValueError("主线与副本中的本地文件路径冲突，未覆盖文件")
        while "/" in name:
            name = name.rsplit("/", 1)[0]
            if name in files:
                raise ValueError("主线与副本中的本地文件路径冲突，未覆盖文件")


def advance(path, old: str, target: str, *, staged_head: str | None = None) -> bool:
    """Only move an idle detached copy with a fully accounted-for index and worktree.

    The caller holds its per-session lease. Never stage unknown work to check cleanliness.
    """
    require_personal_git(path)
    if (personal_git(path, "symbolic-ref", "-q", "HEAD", check=False).returncode != 1
            or _ref(path, "HEAD") != _commit(old)):
        raise ValueError("个人 Codex 项目副本的分支或基线已变化，请先核对")
    if (old == target and not staged_head) or not _ancestor(path, old, target):
        return False
    expected = _commit(staged_head or old)
    # The snapshot of a prior delivery may include additions and deletions. Match the whole
    # index, including modes, then check unstaged and untracked files independently.
    if (personal_git(path, "diff", "--cached", "--quiet", "--no-ext-diff", "--no-textconv",
                     expected, "--", check=False).returncode
            or personal_git(path, "diff", "--quiet", "--no-ext-diff", "--no-textconv", "--", check=False).returncode):
        raise ValueError("项目副本还保留改动，未同步主线，请先在 Codex 核对")
    _check_untracked(path, target)
    # Keep HEAD detached and never write a branch via a symbolic ref.
    personal_git(path, "read-tree", "-m", "-u", expected, target)
    try:
        personal_git(path, "update-ref", "--no-deref", "HEAD", target, old)
    except Exception:
        personal_git(path, "read-tree", "-m", "-u", target, expected)
        raise
    return True
