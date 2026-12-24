"""Worktree GitOps（Review -> Ship：状态、提交、确认门推送、开 PR 与 CI 检查，ADR-043 Phase 8）。

设计边界：
- 所有 Git 命令均经由 ``personal_git`` + ``require_personal_git`` 执行（屏蔽仓库恶意钩子/驱动）。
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
from typing import Any, Optional, Sequence
from urllib.parse import urlsplit, urlunsplit

from src.agents.worktree import personal_git, require_personal_git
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
        parts = urlsplit(url)
        if parts.username or parts.password:
            host = parts.hostname or ""
            netloc = f"{host}:{parts.port}" if parts.port else host
            return urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    return url


def _require_worktree_dir(worktree_path: str | Path) -> Path:
    wt = Path(worktree_path).expanduser().resolve()
    if not wt.is_dir():
        raise WorkbenchError(f"工作树目录不存在：{wt}")
    require_personal_git(wt)
    return wt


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


def _query_gh_pr(wt: Path, branch: str) -> Optional[dict[str, Any]]:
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
                "--json",
                "number,url,state,title,isDraft,baseRefName,headRefName,statusCheckRollup",
            ],
            cwd=str(wt),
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
        "url": str(data.get("url") or ""),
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
) -> dict[str, Any]:
    """读取 Worktree 的完整 GitOps 状态（分支、领先/落后、改动列表、远端与关联 PR/CI）。"""
    wt = _require_worktree_dir(worktree_path)
    head = personal_git(wt, "rev-parse", "HEAD", check=False).stdout.strip()
    branch = personal_git(wt, "rev-parse", "--abbrev-ref", "HEAD", check=False).stdout.strip()
    status = personal_git(wt, "status", "--porcelain=v1", "--untracked-files=all", "-z", check=False)
    if status.returncode != 0:
        raise WorkbenchConflict(f"无法读取工作树 Git 状态：{wt}")
    staged, unstaged, untracked = _parse_porcelain_files(status.stdout or "")

    remotes_out = personal_git(wt, "remote", check=False).stdout.splitlines()
    remotes = [r.strip() for r in remotes_out if r.strip()]
    remote_name = "origin" if "origin" in remotes else (remotes[0] if remotes else "")
    remote_url = ""
    if remote_name:
        url_res = personal_git(wt, "remote", "get-url", remote_name, check=False)
        if url_res.returncode == 0:
            remote_url = _sanitize_remote_url(url_res.stdout)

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
    pr_info = _query_gh_pr(wt, branch) if (include_pr and gh_available and remote_name) else None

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
        "stagedFiles": staged[:200],
        "unstagedFiles": unstaged[:200],
        "untrackedFiles": untracked[:200],
        "stagedCount": len(staged),
        "unstagedCount": len(unstaged),
        "untrackedCount": len(untracked),
        "ghAvailable": gh_available,
        "pullRequest": pr_info,
    }


def commit_worktree_changes(
    worktree_path: str | Path,
    *,
    message: str,
    paths: Sequence[str] = (),
    stage_all: bool = True,
    allow_protected_branch: bool = False,
) -> dict[str, Any]:
    """在受管 Worktree 内安全暂存并创建 Git 提交（拒绝主分支直接提交与越界路径）。"""
    wt = _require_worktree_dir(worktree_path)
    clean_msg = str(message or "").strip()
    if not clean_msg or "\x00" in clean_msg:
        raise WorkbenchError("提交信息不能为空")
    if len(clean_msg) > 4000:
        raise WorkbenchError("提交信息不能超过 4000 字符")

    branch = personal_git(wt, "rev-parse", "--abbrev-ref", "HEAD", check=False).stdout.strip()
    if branch in _PROTECTED_BRANCHES and not allow_protected_branch:
        raise WorkbenchSecurityError(f"拒绝在受保护或游离分支（{branch or 'HEAD'}）上直接提交，请使用受管功能分支")

    clean_paths: list[str] = []
    if paths:
        for raw in paths:
            resolved = resolve_within_worktree(wt, raw)
            clean_paths.append(str(resolved.relative_to(wt)))
        add = personal_git(wt, "add", "--", *clean_paths, check=False)
        if add.returncode != 0:
            raise WorkbenchError((add.stderr or "暂存指定文件失败").strip()[:300])
    elif stage_all:
        add = personal_git(wt, "add", "-A", check=False)
        if add.returncode != 0:
            raise WorkbenchError((add.stderr or "暂存改动失败").strip()[:300])

    cached = personal_git(wt, "diff", "--cached", "--name-only", check=False)
    staged_list = [line.strip() for line in (cached.stdout or "").splitlines() if line.strip()]
    if not staged_list:
        raise WorkbenchConflict("暂存区没有可提交的改动")

    commit = personal_git(wt, "commit", "-m", clean_msg, check=False)
    if commit.returncode != 0:
        detail = (commit.stderr or commit.stdout or "Git 提交失败").strip()[:300]
        raise WorkbenchError(detail)

    new_head = personal_git(wt, "rev-parse", "HEAD", check=False).stdout.strip()
    return {
        "headCommit": new_head,
        "branch": branch,
        "message": clean_msg,
        "committedFiles": staged_list[:200],
        "committedCount": len(staged_list),
    }


def push_worktree_branch(
    worktree_path: str | Path,
    *,
    remote: str = "origin",
    allow_protected_branch: bool = False,
) -> dict[str, Any]:
    """安全推送受管 Worktree 分支到远端（绝不强推 --force，拒绝推送主分支）。"""
    wt = _require_worktree_dir(worktree_path)
    clean_remote = str(remote or "origin").strip()
    if not _SAFE_REMOTE_RE.fullmatch(clean_remote) or clean_remote.startswith("-"):
        raise WorkbenchSecurityError(f"无效的远端仓库名称：{remote!r}")

    branch = personal_git(wt, "rev-parse", "--abbrev-ref", "HEAD", check=False).stdout.strip()
    if branch in _PROTECTED_BRANCHES and not allow_protected_branch:
        raise WorkbenchSecurityError(f"拒绝推送受保护或游离分支：{branch or 'HEAD'}")

    url_res = personal_git(wt, "remote", "get-url", clean_remote, check=False)
    remote_url = (url_res.stdout or "").strip()
    if url_res.returncode != 0 or not remote_url:
        raise WorkbenchError(f"仓库未配置远端：{clean_remote}")

    lowered = remote_url.lower()
    if lowered.startswith(("ext::", "fd::")):
        raise WorkbenchSecurityError("拒绝向不安全的自定义 Git 传输协议推送")
    if lowered.startswith("http://"):
        raise WorkbenchSecurityError("拒绝向明文 HTTP 远端仓库推送，请改用 HTTPS 或 SSH")

    # personal_git 默认设置 GIT_ALLOW_PROTOCOL="" 以防隐式联网；经人工确认门显式授权 git_push 后，
    # 仅放行 https/ssh（或本地目录裸仓的 file 协议），并继续屏蔽仓库钩子与交互提示。
    if lowered.startswith(("https://", "ssh://")) or (
        "://" not in remote_url and ":" in remote_url and not Path(remote_url).exists()
    ):
        allowed_proto = "https:ssh"
    elif lowered.startswith("file://") or Path(remote_url).expanduser().is_dir():
        allowed_proto = "file"
    else:
        raise WorkbenchSecurityError(f"不支持的远端仓库协议：{_sanitize_remote_url(remote_url)}")

    head = personal_git(wt, "rev-parse", "HEAD", check=False).stdout.strip()
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        GIT_NO_LAZY_FETCH="1",
        GIT_ALLOW_PROTOCOL=allowed_proto,
        GIT_TERMINAL_PROMPT="0",
    )
    try:
        res = subprocess.run(
            [
                "git",
                "--no-pager",
                "-C",
                str(wt),
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "core.fsmonitor=false",
                "-c",
                "commit.gpgSign=false",
                "-c",
                "submodule.recurse=false",
                "-c",
                "maintenance.auto=false",
                "-c",
                "gc.auto=0",
                "push",
                "-u",
                clean_remote,
                f"HEAD:refs/heads/{branch}",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=60.0,
            check=False,
        )
    except subprocess.TimeoutExpired as err:
        raise WorkbenchError("Git 推送超时，请检查网络连接与远端凭据") from err
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "Git 推送失败").strip()[:400]
        raise WorkbenchError(detail)

    return {
        "remote": clean_remote,
        "branch": branch,
        "headCommit": head,
        "output": (res.stderr or res.stdout or "").strip()[:500],
    }


def create_worktree_pr(
    worktree_path: str | Path,
    *,
    title: str,
    body: str = "",
    base_branch: Optional[str] = None,
    draft: bool = False,
) -> dict[str, Any]:
    """使用本机 ``gh`` CLI 为当前 Worktree 分支创建 Pull Request（shell=False）。"""
    wt = _require_worktree_dir(worktree_path)
    gh = shutil.which("gh")
    if not gh:
        raise WorkbenchError("本机未安装 GitHub CLI（`gh`），请先安装并执行 `gh auth login`")

    clean_title = str(title or "").strip()
    if not clean_title or "\x00" in clean_title or "\n" in clean_title:
        raise WorkbenchError("PR 标题不能为空且不能包含换行符")
    if len(clean_title) > 256:
        raise WorkbenchError("PR 标题不能超过 256 字符")
    clean_body = str(body or "").strip()[:16000]

    branch = personal_git(wt, "rev-parse", "--abbrev-ref", "HEAD", check=False).stdout.strip()
    if branch in _PROTECTED_BRANCHES:
        raise WorkbenchSecurityError(f"拒绝从受保护或游离分支（{branch or 'HEAD'}）发起 PR")

    argv = [gh, "pr", "create", "--title", clean_title, "--body", clean_body, "--head", branch]
    clean_base = str(base_branch or "").strip()
    if clean_base:
        if clean_base.startswith("-") or not _SAFE_BRANCH_RE.fullmatch(clean_base):
            raise WorkbenchSecurityError(f"无效的目标基准分支名：{base_branch!r}")
        argv.extend(["--base", clean_base])
    if draft:
        argv.append("--draft")

    try:
        proc = subprocess.run(
            argv,
            cwd=str(wt),
            capture_output=True,
            text=True,
            timeout=30.0,
            check=False,
        )
    except subprocess.TimeoutExpired as err:
        raise WorkbenchError("创建 PR 超时，请检查网络或 `gh` 登录状态") from err
    except OSError as err:
        raise WorkbenchError(f"无法调用 `gh`：{str(err)[:200]}") from err

    combined = f"{proc.stdout or ''}\n{proc.stderr or ''}".strip()
    if proc.returncode != 0:
        raise WorkbenchError(combined[:400] or "创建 PR 失败")

    pr_url = ""
    pr_number: Optional[int] = None
    match = _PR_URL_RE.search(combined)
    if match:
        pr_url = match.group(0).strip()
        pr_number = int(match.group(1))
    else:
        for line in (proc.stdout or "").splitlines():
            s = line.strip()
            if s.startswith(("https://", "http://")):
                pr_url = s
                break

    return {
        "url": pr_url,
        "number": pr_number,
        "title": clean_title,
        "branch": branch,
        "baseBranch": clean_base,
        "draft": draft,
    }
