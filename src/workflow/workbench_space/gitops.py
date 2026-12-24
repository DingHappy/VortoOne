"""Worktree GitOps（Review -> Ship：状态、提交、确认门推送、开 PR 与 CI 检查，ADR-043 Phase 8）。

设计边界：
- 读取使用 personal_git，临时索引和显式推送沿用同一套 Git 隔离选项。
- 默认拒绝在受保护主分支（``main`` / ``master`` / detached ``HEAD``）上直接提交、推送或发 PR。
- 绝不暴露 ``git push --force``；推送与开 PR 的策略确认门由 ``WorkbenchService`` + ``PolicyGuard`` 强制校验。
- ``gh`` CLI 调用始终 ``shell=False`` 且带硬超时，缺失或离线时读接口优雅降级。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import urlsplit, urlunsplit
import uuid

from src.agents.worktree import personal_git, require_personal_git
from src.sandbox import policy as sandbox_policy
from src.utils.state_dir import STATE_DIRNAMES
from src.workflow.workbench_space.models import (
    WorkbenchConflict,
    WorkbenchError,
    WorkbenchSecurityError,
)
from src.workflow.workbench_space.worktree_pool import resolve_within_worktree

_PROTECTED_BRANCHES = frozenset({"main", "master", "HEAD", ""})
_SAFE_REMOTE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,128}$")
_PR_URL_RE = re.compile(r"https?://[^\s]+/pull/(\d+)")


def _sanitize_remote_url(raw: str) -> str:
    url = str(raw or "").strip()
    if not url:
        return ""
    if "://" in url:
        try:
            parts = urlsplit(url)
            host = parts.hostname or ""
            if ":" in host:
                host = f"[{host}]"
            netloc = f"{host}:{parts.port}" if parts.port else host
            return urlunsplit((parts.scheme, netloc, parts.path, "", ""))
        except ValueError:
            return ""
    # scp 风格地址也只展示目标主机与仓库路径。
    return re.sub(r"^[^/@\s]+@(?=[^/]+:)", "", url)


def _require_worktree_dir(worktree_path: str | Path, *, writing: bool = False) -> Path:
    wt = Path(worktree_path).expanduser().resolve()
    if not wt.is_dir():
        raise WorkbenchError(f"工作树目录不存在：{wt}")
    require_personal_git(wt)
    if writing:
        # 受管目录位于主仓库内部。元数据丢失后 Git 会自动向上找到主仓库。
        meta = wt / ".git"
        if not meta.is_file() or meta.is_symlink():
            raise WorkbenchSecurityError("仅允许在独立的受管 Git 工作树内执行写操作")
        info = personal_git(wt, "rev-parse", "--path-format=absolute", "--show-toplevel",
                            "--git-dir", "--git-common-dir", check=False)
        lines = info.stdout.splitlines()
        if info.returncode or len(lines) != 3:
            raise WorkbenchConflict("无法核对工作树身份，请重新打开会话")
        root, git_dir, common = (Path(line).resolve() for line in lines)
        if root != wt or git_dir.parent != common / "worktrees":
            raise WorkbenchSecurityError("当前目录不再是原来的独立工作树")
    return wt


def _revision(wt: Path) -> tuple[str, str]:
    ref = personal_git(wt, "symbolic-ref", "--quiet", "HEAD", check=False)
    branch = ref.stdout.strip().removeprefix("refs/heads/") if not ref.returncode else "HEAD"
    head = personal_git(wt, "rev-parse", "--verify", "HEAD^{commit}", check=False)
    if head.returncode:
        raise WorkbenchConflict("无法读取当前 Git 提交，请重新检查工作树")
    return branch, head.stdout.strip()


def _default_remote(wt: Path) -> str:
    remotes = personal_git(wt, "remote", check=False).stdout.splitlines()
    return "origin" if "origin" in remotes else next(iter(remotes), "")


def _push_url(wt: Path, remote: str) -> str:
    if not _SAFE_REMOTE_RE.fullmatch(remote) or remote.startswith("-"):
        raise WorkbenchSecurityError("无效的远端仓库名称")
    result = personal_git(wt, "remote", "get-url", "--push", "--all", remote, check=False)
    urls = result.stdout.splitlines()
    if result.returncode or len(urls) != 1 or not urls[0].strip():
        raise WorkbenchConflict("推送地址缺失或不唯一，请核对远端配置")
    return urls[0]


def _confirmed_target(
    wt: Path, remote: str, expected_branch: Optional[str], expected_head: Optional[str],
    expected_remote_url: Optional[str],
) -> tuple[str, str, str]:
    branch, head = _revision(wt)
    if not remote:
        raise WorkbenchConflict("未配置远端仓库")
    url = _push_url(wt, remote)
    display = _sanitize_remote_url(url)
    if (
        not display
        or (expected_branch is not None and branch != expected_branch)
        or (expected_head is not None and head != expected_head)
        or (expected_remote_url is not None and display != expected_remote_url)
    ):
        raise WorkbenchConflict("分支、提交或远端地址已变化，请刷新并重新确认")
    return branch, head, url


def _child_env() -> dict[str, str]:
    return {k: v for k, v in sandbox_policy.child_env().items() if not k.startswith("GIT_") and k != "GH_REPO"}


def _gh_repo_args(url: str) -> list[str]:
    """固定 gh 的目标仓库，避免其自动选择与 push URL 不同的 fork 上游。"""
    safe = _sanitize_remote_url(url)
    if safe.startswith(("https://", "ssh://")):
        parts = urlsplit(safe)
        repo = f"{parts.netloc}/{parts.path.lstrip('/')}"
    elif re.fullmatch(r"[\w.-]+:[^/][^:]+", safe):
        repo = safe.replace(":", "/", 1)
    else:
        return []  # 本地裸仓没有 GitHub 仓库地址。
    return ["--repo", repo.removesuffix(".git")]


def _parse_porcelain_files(porcelain: str) -> tuple[list[str], list[str], list[str]]:
    staged: list[str] = []
    unstaged: list[str] = []
    untracked: list[str] = []
    entries = [item for item in porcelain.split("\0") if item]
    idx = 0
    while idx < len(entries):
        entry = entries[idx]
        idx += 1
        if len(entry) < 4:
            continue
        x, y = entry[0], entry[1]
        path = entry[3:]
        if x in ("R", "C") or y in ("R", "C"):
            if idx < len(entries):
                idx += 1
        if x == "?" and y == "?":
            untracked.append(path)
        else:
            if x != " ":
                staged.append(path)
            if y != " ":
                unstaged.append(path)
    return staged, unstaged, untracked


def _scoped_status(
    wt: Path, excluded_paths: Sequence[str],
) -> tuple[list[str], list[str], list[str]]:
    status = personal_git(wt, "--no-optional-locks", "status", "--porcelain=v1", "--no-renames",
                          "--untracked-files=all", "-z", binary=True, check=False)
    if status.returncode:
        raise WorkbenchConflict("无法读取工作树 Git 状态")
    try:
        staged, unstaged, untracked = _parse_porcelain_files(status.stdout.decode("utf-8"))
    except UnicodeDecodeError as err:
        raise WorkbenchConflict("工作树包含无法安全预览的文件名") from err

    blocked = {p.rstrip("/") for p in excluded_paths} | STATE_DIRNAMES

    def eligible(paths: list[str]) -> list[str]:
        return [path for path in paths if not Path(path).match(".vortoone-save-*.tmp") and not any(
            path == p or path.startswith(p + "/") for p in blocked
        )]

    return eligible(staged), eligible(unstaged), eligible(untracked)


def _query_gh_pr(wt: Path, branch: str, remote_url: str) -> Optional[dict[str, Any]]:
    gh = shutil.which("gh")
    if not gh or not branch or branch in _PROTECTED_BRANCHES:
        return None
    try:
        proc = subprocess.run(
            [
                gh,
                "pr",
                "view",
                branch,
                *_gh_repo_args(remote_url),
                "--json",
                "number,url,state,title,isDraft,baseRefName,headRefName,statusCheckRollup",
            ],
            cwd=str(wt),
            env=_child_env(),
            capture_output=True,
            text=True,
            timeout=4.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return None
    if not isinstance(data, dict) or not data.get("url"):
        return None
    checks_raw = data.get("statusCheckRollup") or []
    checks: list[dict[str, str]] = []
    if isinstance(checks_raw, list):
        for item in checks_raw[:25]:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or item.get("context") or "check")[:80]
            status = str(item.get("conclusion") or item.get("status") or item.get("state") or "UNKNOWN").upper()
            checks.append({"name": name, "status": status})
    return {
        "number": data.get("number"),
        "url": _sanitize_remote_url(str(data.get("url") or "")),
        "state": str(data.get("state") or ""),
        "title": str(data.get("title") or ""),
        "isDraft": bool(data.get("isDraft")),
        "baseBranch": str(data.get("baseRefName") or ""),
        "headBranch": str(data.get("headRefName") or branch),
        "checks": checks,
    }


def inspect_worktree_git(
    worktree_path: str | Path,
    *,
    base_commit: Optional[str] = None,
    include_pr: bool = True,
    excluded_paths: Sequence[str] = (),
) -> dict[str, Any]:
    """读取 Worktree 的完整 GitOps 状态（分支、领先/落后、改动列表、远端与关联 PR/CI）。"""
    wt = _require_worktree_dir(worktree_path)
    branch, head = _revision(wt)
    staged, unstaged, untracked = _scoped_status(wt, excluded_paths)
    remote_name = _default_remote(wt)
    remote_url = _sanitize_remote_url(_push_url(wt, remote_name)) if remote_name else ""

    # 计算相对上游或 base_commit 的领先/落后提交数
    ahead = 0
    behind = 0
    compare_ref = ""
    upstream = personal_git(wt, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", check=False)
    if upstream.returncode == 0 and upstream.stdout.strip():
        compare_ref = upstream.stdout.strip()
    elif base_commit:
        compare_ref = base_commit
    if compare_ref:
        lr = personal_git(wt, "rev-list", "--left-right", "--count", f"{compare_ref}...HEAD", check=False)
        if lr.returncode == 0 and lr.stdout.strip():
            parts = lr.stdout.strip().split()
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                behind, ahead = int(parts[0]), int(parts[1])

    gh_available = bool(shutil.which("gh"))
    pr_info = _query_gh_pr(wt, branch, remote_url) if (include_pr and gh_available and remote_url) else None

    return {
        "worktreePath": str(wt),
        "branch": branch,
        "headCommit": head,
        "baseCommit": base_commit or "",
        "protectedBranch": branch in _PROTECTED_BRANCHES,
        "remote": remote_name,
        "remoteUrl": remote_url,
        "ahead": ahead,
        "behind": behind,
        "dirty": bool(staged or unstaged or untracked),
        "excludedPaths": list(excluded_paths),
        "stagedFiles": staged[:200],
        "unstagedFiles": unstaged[:200],
        "untrackedFiles": untracked[:200],
        "stagedCount": len(staged),
        "unstagedCount": len(unstaged),
        "untrackedCount": len(untracked),
        "ghAvailable": gh_available,
        "pullRequest": pr_info,
    }


def _isolated_git(
    wt: Path, *args: str, index: Optional[Path] = None, paths: Sequence[str] = (),
    protocols: str = "", timeout: Optional[float] = None, config: Optional[Mapping[str, str]] = None,
) -> subprocess.CompletedProcess[bytes]:
    """personal_git 屏蔽所有 GIT_*。仅在这里显式设置临时索引或已批准的推送协议。"""
    env = _child_env()
    env.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL=protocols, GIT_TERMINAL_PROMPT="0")
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    command = [
        "git", "--no-pager", "--literal-pathspecs", "-C", str(wt),
        "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
        "-c", "commit.gpgSign=false", "-c", "submodule.recurse=false",
        "-c", "maintenance.auto=false", "-c", "gc.auto=0",
    ]
    for i, (key, value) in enumerate((config or {}).items()):
        variable = f"WB_GIT_OPTION_{i}"
        env[variable] = value
        command.append(f"--config-env={key}={variable}")
    command.extend(args)
    payload = None
    if paths:
        command.extend(["--pathspec-from-file=-", "--pathspec-file-nul"])
        payload = b"".join(path.encode("utf-8") + b"\0" for path in paths)
    return subprocess.run(command, env=env, input=payload, capture_output=True, timeout=timeout, check=False)


def _cached_paths(wt: Path, index: Path, head: str) -> set[str]:
    diff = _isolated_git(wt, "diff", "--cached", "--name-only", "--no-renames", "-z", head, "--", index=index)
    if diff.returncode:
        raise WorkbenchConflict("无法核对暂存区")
    return set(filter(None, diff.stdout.decode("utf-8").split("\0")))


def commit_worktree_changes(
    worktree_path: str | Path,
    *,
    message: str,
    paths: Sequence[str] = (),
    stage_all: bool = True,
    allow_protected_branch: bool = False,
    excluded_paths: Sequence[str] = (),
    expected_paths: Optional[Sequence[str]] = None,
) -> dict[str, Any]:
    """指定路径提交工作区版本，无指定路径时按 stage_all 选择全部变化或仅暂存版本。"""
    wt = _require_worktree_dir(worktree_path, writing=True)
    clean_msg = str(message or "").strip()
    if not clean_msg or "\x00" in clean_msg:
        raise WorkbenchError("提交信息不能为空")
    if len(clean_msg) > 4000:
        raise WorkbenchError("提交信息不能超过 4000 字符")

    branch, head = _revision(wt)
    if branch in _PROTECTED_BRANCHES and not allow_protected_branch:
        raise WorkbenchSecurityError(f"拒绝在受保护或游离分支（{branch or 'HEAD'}）上直接提交，请使用受管功能分支")

    git_dir = Path(personal_git(wt, "rev-parse", "--absolute-git-dir").stdout.rstrip("\n"))
    index = git_dir / "index"
    lock = git_dir / "index.lock"
    if not index.is_file() or index.is_symlink():
        raise WorkbenchConflict("工作树索引不可用，请先检查仓库")
    try:
        locked = lock.open("xb")
    except FileExistsError as err:
        raise WorkbenchConflict("Git 正在更新暂存区，请稍后再试") from err
    released = False
    try:
        # 锁内复制真实索引，失败不覆盖任何暂存内容。局部提交还需保留其他文件已暂存的版本。
        with locked, index.open("rb") as source:
            shutil.copyfileobj(source, locked)
        if any((git_dir / marker).exists() for marker in (
            "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply",
        )) or personal_git(wt, "ls-files", "-u").stdout:
            raise WorkbenchConflict("请先完成进行中的 Git 操作或解决冲突")

        staged, unstaged, untracked = _scoped_status(wt, excluded_paths)
        work = set(unstaged) | set(untracked)
        eligible = set(staged) | work
        if paths:
            for raw in paths:
                resolve_within_worktree(wt, raw)
            selected = set(paths)
            if not selected <= eligible:
                raise WorkbenchConflict("选定文件已变化、已被排除或不在当前变更列表")
        else:
            selected = eligible if stage_all else set(staged)
        if not selected:
            raise WorkbenchConflict("没有可提交的改动")
        if expected_paths is not None and selected != set(expected_paths):
            raise WorkbenchConflict("待提交文件已变化，请刷新并重新确认")

        to_add = sorted(selected & work) if paths or stage_all else []
        if to_add and _isolated_git(wt, "add", "-A", index=lock, paths=to_add).returncode:
            raise WorkbenchConflict("暂存文件失败，请刷新后核对变更")
        with tempfile.TemporaryDirectory(dir=git_dir) as temp_dir:
            commit_index = Path(temp_dir) / "index"
            shutil.copyfile(lock, commit_index)
            other = _cached_paths(wt, commit_index, head) - selected
            if other and _isolated_git(
                wt, "restore", "--staged", f"--source={head}", index=commit_index, paths=sorted(other),
            ).returncode:
                raise WorkbenchConflict("无法分离其他暂存文件")
            if _cached_paths(wt, commit_index, head) != selected or _revision(wt) != (branch, head):
                raise WorkbenchConflict("待提交内容或分支已变化，请刷新并重新确认")
            commit = _isolated_git(wt, "commit", "-m", clean_msg, index=commit_index)
            if commit.returncode:
                raise WorkbenchError("Git 提交失败，请检查 Git 用户配置和工作树状态")
            if to_add:
                os.replace(lock, index)
                released = True
    finally:
        if not released:
            lock.unlink(missing_ok=True)

    new_head = personal_git(wt, "rev-parse", "HEAD").stdout.strip()
    return {
        "headCommit": new_head,
        "branch": branch,
        "message": clean_msg,
        "committedFiles": sorted(selected)[:200],
        "committedCount": len(selected),
    }


def _protocols(wt: Path, remote_url: str) -> str:
    lowered = remote_url.lower()
    if lowered.startswith(("ext::", "fd::", "http://")):
        raise WorkbenchSecurityError("拒绝不安全的 Git 传输协议，请改用 HTTPS 或 SSH")
    if lowered.startswith(("https://", "ssh://")) or re.fullmatch(r"(?:[^/@:\s]+@)?[\w.-]+:[^/][^:]+", remote_url):
        return "https:ssh"
    if lowered.startswith("file://") or (wt / Path(remote_url).expanduser()).is_dir():
        return "file"
    raise WorkbenchSecurityError("不支持的远端仓库协议")


def push_worktree_branch(
    worktree_path: str | Path,
    *,
    remote: str = "origin",
    allow_protected_branch: bool = False,
    expected_branch: Optional[str] = None,
    expected_head: Optional[str] = None,
    expected_remote_url: Optional[str] = None,
) -> dict[str, Any]:
    """仅推送已核实的提交，不让执行期间移动的 HEAD 改变交付内容。"""
    wt = _require_worktree_dir(worktree_path, writing=True)
    clean_remote = str(remote or "origin").strip()
    branch, head, remote_url = _confirmed_target(
        wt, clean_remote, expected_branch, expected_head, expected_remote_url,
    )
    if branch in _PROTECTED_BRANCHES and not allow_protected_branch:
        raise WorkbenchSecurityError(f"拒绝推送受保护或游离分支：{branch or 'HEAD'}")

    # 仅本次命令生效的远端，固定核对过的 push URL。避免 Git 再按别名解析到
    # 已修改的地址，也不在命令行、异常消息中展开 URL 中的凭据。
    destination = f"wb-confirmed-{uuid.uuid4().hex}"
    try:
        res = _isolated_git(
            wt, "push", "--no-follow-tags", destination, f"{head}:refs/heads/{branch}",
            protocols=_protocols(wt, remote_url), timeout=60.0,
            config={
                f"remote.{destination}.url": remote_url,
                f"remote.{destination}.pushurl": remote_url,
            },
        )
    except subprocess.TimeoutExpired as err:
        raise WorkbenchError("Git 推送超时，请检查网络连接与远端凭据") from err
    if res.returncode:
        # Git 的 stderr/stdout 可能包含带凭据的远端 URL，不能返回前端或写入审计记录。
        raise WorkbenchError("Git 推送失败，请检查远端权限与分支状态")
    # 用 SHA 作为源时 -u 不会自动设置分支上游。别名有变化时不更新它的跟踪记录。
    try:
        if _push_url(wt, clean_remote) == remote_url:
            tracking = f"refs/remotes/{clean_remote}/{branch}"
            personal_git(wt, "update-ref", tracking, head, check=False)
            personal_git(wt, "branch", "--set-upstream-to", tracking, branch, check=False)
    except WorkbenchConflict:
        pass  # 已推送成功，用户在此期间移除远端不应触发重复推送。
    return {
        "remote": clean_remote,
        "branch": branch,
        "headCommit": head,
        "output": f"{head[:12]} → {clean_remote}/{branch}",
    }


def create_worktree_pr(
    worktree_path: str | Path,
    *,
    title: str,
    body: str = "",
    base_branch: Optional[str] = None,
    draft: bool = False,
    expected_branch: Optional[str] = None,
    expected_head: Optional[str] = None,
    expected_remote_url: Optional[str] = None,
) -> dict[str, Any]:
    """使用本机 ``gh`` CLI 为当前 Worktree 分支创建 Pull Request（shell=False）。"""
    wt = _require_worktree_dir(worktree_path, writing=True)
    branch, head, remote_url = _confirmed_target(
        wt, _default_remote(wt), expected_branch, expected_head, expected_remote_url,
    )
    gh = shutil.which("gh")
    if not gh:
        raise WorkbenchError("本机未安装 GitHub CLI（`gh`），请先安装并执行 `gh auth login`")

    clean_title = str(title or "").strip()
    if not clean_title or "\x00" in clean_title or "\n" in clean_title:
        raise WorkbenchError("PR 标题不能为空且不能包含换行符")
    if len(clean_title) > 256:
        raise WorkbenchError("PR 标题不能超过 256 字符")
    clean_body = str(body or "").strip()[:16000]

    if branch in _PROTECTED_BRANCHES:
        raise WorkbenchSecurityError(f"拒绝从受保护或游离分支（{branch or 'HEAD'}）发起 PR")

    argv = [gh, "pr", "create", *_gh_repo_args(remote_url),
            "--title", clean_title, "--body", clean_body, "--head", branch]
    clean_base = str(base_branch or "").strip()
    if clean_base:
        if clean_base.startswith("-") or not _SAFE_BRANCH_RE.fullmatch(clean_base):
            raise WorkbenchSecurityError(f"无效的目标基准分支名：{base_branch!r}")
        argv.extend(["--base", clean_base])
    if draft:
        argv.append("--draft")

    # gh 按分支创建 PR，而非按提交号。只有确认之后才能联网核对实际推送目标。
    destination = f"wb-confirmed-{uuid.uuid4().hex}"
    ref = f"refs/heads/{branch}"
    try:
        remote_ref = _isolated_git(
            wt, "ls-remote", "--exit-code", "--refs", destination, ref,
            protocols=_protocols(wt, remote_url), timeout=20.0,
            config={f"remote.{destination}.url": remote_url},
        )
    except (OSError, subprocess.TimeoutExpired) as err:
        raise WorkbenchConflict("无法核对远端分支，请确认推送状态后重试") from err
    if remote_ref.returncode or remote_ref.stdout.strip() != f"{head}\t{ref}".encode():
        raise WorkbenchConflict("远端分支尚未推送或提交已变化，请先推送并重新确认")

    try:
        proc = subprocess.run(
            argv,
            cwd=str(wt),
            env=_child_env(),
            capture_output=True,
            text=True,
            timeout=30.0,
            check=False,
        )
    except subprocess.TimeoutExpired as err:
        raise WorkbenchError("创建 PR 超时，请检查网络或 `gh` 登录状态") from err
    except OSError as err:
        raise WorkbenchError(f"无法调用 `gh`：{str(err)[:200]}") from err

    if proc.returncode != 0:
        raise WorkbenchError("创建 PR 失败，请检查远端分支和 GitHub CLI 登录状态")

    pr_url = ""
    pr_number: Optional[int] = None
    match = _PR_URL_RE.search(proc.stdout or "")
    if match:
        pr_url = _sanitize_remote_url(match.group(0))
        pr_number = int(match.group(1))

    return {
        "url": pr_url,
        "number": pr_number,
        "title": clean_title,
        "branch": branch,
        "baseBranch": clean_base,
        "draft": draft,
    }
