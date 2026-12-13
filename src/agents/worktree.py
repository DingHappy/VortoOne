"""git worktree 隔离——运行、收集 diff；正常清理，需核对的尝试保留现场。

让可写子 agent 在隔离的 worktree 里改代码，**绝不碰主工作区/主分支**；改动整体产出
unified diff 待人工确认。这是大工程量"并行实现"的地基（本步先做单个、串行、不自动并入）。
worktree 建在 .vortoone/worktrees/<id>（gitignored），不污染 git status。

本模块不依赖任何 agent/UI：跑什么由调用方注入（work 回调 / build_agent），便于确定性测试。
"""
from __future__ import annotations

import os
import re

import asyncio
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Awaitable, Callable, Optional
from src.utils.async_ops import await_thread
from src.agents.tool import ToolTurnYield
from src.agents.backends.recovery import RecoveryRequired
from src.utils.state_dir import state_dir


def _git(cwd, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(cwd), *args],
                          capture_output=True, text=True, check=check)


_EXTERNAL_GIT_HELPERS = (r"^(filter\..+\.(clean|smudge|process)|diff\.external|"
                         r"diff\..+\.(command|textconv)|merge\..+\.driver|interactive\.difffilter)$")


def personal_git(cwd, *args: str, check: bool = True, stdin: Optional[str] = None,
                 binary: bool = False, timeout: Optional[float] = None) -> subprocess.CompletedProcess:
    """Host-side Git for the private Codex path. No hooks, signing or lazy fetching."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="")
    data = stdin.encode() if binary and stdin is not None else stdin
    return subprocess.run(["git", "--no-pager", "-C", str(cwd), "-c", "core.hooksPath=/dev/null", "-c",
                           "core.fsmonitor=false", "-c", "commit.gpgSign=false", "-c", "submodule.recurse=false",
                           "-c", "maintenance.auto=false", "-c", "gc.auto=0", *args], env=env, input=data,
                          capture_output=True, text=not binary, check=check, timeout=timeout)


def require_personal_git(cwd) -> None:
    """Reject configured helpers before checkout, patch application or staging.

    A checkout can select any configured driver via its own .gitattributes, including
    when that file was changed by the agent. Only inspect keys, never helper contents.
    """
    result = personal_git(cwd, "config", "--includes", "--name-only", "--get-regexp", _EXTERNAL_GIT_HELPERS, check=False)
    if result.returncode != 1 or result.stdout or result.stderr:
        raise ValueError("项目配置了外部 Git 助手或无法安全核对，个人 Codex 未使用这个项目")


def checkout_personal_worktree(path) -> None:
    # .git includes can differ by worktree path and current branch. Check again
    # after the metadata-only worktree creation, before any tracked file is read.
    require_personal_git(path)
    personal_git(path, "reset", "--hard", "HEAD")


# 共享 .git 上的写操作（worktree add/remove/prune、分支建/提交/apply）必须串行：多个并行
# run_isolated_task（asyncio.gather）若真并发跑这些会在 worktree 登记表/refs 上竞争。此前它们是
# 同步 subprocess 直接在事件循环上跑——侥幸被单线程串行化，但**冻住整个事件循环**（UI 卡死），
# 且"并行 worktree"在 git 阶段并未真并行。改用 _git_op：丢线程（不冻循环）+ 全局锁（防竞争），
# 而慢的子 agent 实现 / 跑测试在锁外 → 真并行。（py310+ 的 asyncio.Lock 可安全在模块级创建。）
_GIT_LOCK = asyncio.Lock()


async def _git_op(fn: Callable, *args, **kwargs):
    """把一个会碰共享 repo 的同步 git 操作丢线程执行并全局串行化（不冻事件循环、不竞争 .git）。"""
    async with _GIT_LOCK:
        return await await_thread(fn, *args, **kwargs)


def _worktrees_dir(repo_root) -> Path:
    return state_dir(repo_root) / "worktrees"


def _apply_diff(path, diff: str, *, personal: bool = False) -> tuple[bool, str]:
    """把一个 unified diff 应用到 worktree。先直 apply；失败退一步 `--3way`。

    并行集成里前一块改过的上下文常让后一块直 apply 因"上下文不匹配"被拒，但真实改动并不重叠
    ——`--3way` 用 diff 的 base blob 做三方合并，这种情况能干净合上（rc=0、无冲突 marker）。
    真冲突时 3way 返回非 0 并留 `<<<<<<<` marker → 当失败处理（调用方会 reset 清掉，绝不提交 marker）。
    返回 (是否干净应用, 错误信息)。
    """
    def apply(*flags):
        if personal:
            require_personal_git(path)
            return personal_git(path, "apply", "--whitespace=nowarn", *flags, stdin=diff, check=False)
        return subprocess.run(["git", "-C", str(path), "apply", "--whitespace=nowarn", *flags],
                              input=diff, capture_output=True, text=True)

    ap = apply()
    if ap.returncode == 0:
        return True, ""
    ap3 = apply("--3way")
    if ap3.returncode == 0:                       # 三方干净合上（无 marker）
        return True, ""
    return False, (ap3.stderr or ap.stderr or "").strip()[:300]


def add_worktree(repo_root, wid: str) -> Path:
    """在 .vortoone/worktrees/<wid> 建一个基于当前 HEAD 的 detached worktree。"""
    from src.utils.state_dir import ensure_state_gitignore
    ensure_state_gitignore(repo_root)              # dev_isolated-only 流程也要自忽略（没有计划文件可触发）
    path = _worktrees_dir(repo_root) / wid
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise RuntimeError("隔离工作区已存在，请先核对并显式清理；未覆盖原工作区")
    _git(repo_root, "worktree", "add", "--detach", str(path), "HEAD")
    include_local_files(repo_root, path)
    from src.agents.worktree_bindings import record_worktree_binding
    record_worktree_binding(str(repo_root), wid)
    return path


# ── 本地配置带进 worktree（显式选择） ─────────────────────────────────────────
# worktree 只有被跟踪的文件；.env 这类被 gitignore 的本地配置不在里面，依赖它的测试会红在
# 「缺配置」上而不是改动上。仓库根目录的 .worktreeinclude（gitignore 语法，一行一个）声明哪些要带进去。
# **只复制同时被 gitignore 的文件**（它们不会混进 diff），**不复制 .vortoone/ 与 .git/**。
# 代价要说清楚：子 Agent（模型）能读到复制进去的内容，.env 里的密钥也一样——所以必须显式写这个文件才会发生。
WORKTREE_INCLUDE = ".worktreeinclude"
_INCLUDE_MAX_FILES = 200
_INCLUDE_MAX_BYTES = 5 * 1024 * 1024
_SECRET_LIKE = re.compile(r"(^|/)(\.env(\.[^/]*)?|[^/]*\.(pem|key|p12|pfx)|[^/]*(credential|secret|token)[^/]*|id_(rsa|ed25519|ecdsa))$",
                          re.IGNORECASE)


def local_includes(repo_root) -> list[str]:
    """.worktreeinclude 选中、且被 gitignore 的本地文件（相对路径，已按数量/体积上限截断）。"""
    root = Path(repo_root)
    spec = root / WORKTREE_INCLUDE
    if not spec.is_file():
        return []
    listed = _git(root, "ls-files", "-z", "--others", "--ignored", f"--exclude-from={spec}", check=False)
    candidates = [name for name in (listed.stdout or "").split("\0")
                  if name and not name.startswith((".vortoone/", ".vortocode/", ".git/")) and ".." not in Path(name).parts]
    if not candidates:
        return []
    checked = subprocess.run(["git", "-C", str(root), "check-ignore", "-z", "--stdin"],
                             input="\0".join(candidates) + "\0", capture_output=True, text=True)
    ignored = {name for name in (checked.stdout or "").split("\0") if name}
    chosen: list[str] = []
    total = 0
    for name in candidates:
        source = root / name
        if name not in ignored or source.is_symlink() or not source.is_file():
            continue
        size = source.stat().st_size
        if len(chosen) >= _INCLUDE_MAX_FILES or total + size > _INCLUDE_MAX_BYTES:
            break
        chosen.append(name)
        total += size
    return chosen


def include_local_files(repo_root, worktree) -> list[str]:
    """把 local_includes 选中的文件复制进 worktree（已存在的不覆盖）；返回实际复制了哪些。"""
    copied: list[str] = []
    for name in local_includes(repo_root):
        target = Path(worktree) / name
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(Path(repo_root) / name, target)
        copied.append(name)
    return copied


def included_note(copied: list[str]) -> str:
    """报告里的一句话：带进了哪些本地文件，疑似密钥要点名。"""
    if not copied:
        return ""
    secrets = [name for name in copied if _SECRET_LIKE.search(name)]
    shown = "、".join(copied[:3]) + (f" 等 {len(copied)} 个" if len(copied) > 3 else "")
    warn = f"；其中 {'、'.join(secrets[:3])} 疑似含密钥，子 Agent 能读到" if secrets else ""
    return f"（按 {WORKTREE_INCLUDE} 带进隔离区的本地文件：{shown}{warn}）"


# 收集 diff 时兜底排除的构建/缓存噪音（gitignore 语法）：隔离实现子 agent 自测会生成
# __pycache__/*.pyc 等产物，它们随 `git add -A` 进 diff 后，落分支的 `git apply` 会栽在
# 二进制补丁上（"cannot apply binary patch ... without full index line"）→ 绿了也落不了分支。
# 目标仓库没配 .gitignore 时必中招；VortoOne 自己有 .gitignore，故 dogfooding 一直没暴露。
# 这里用临时 excludesFile 在 `git add` 阶段就挡掉，不依赖目标仓库的 .gitignore。
_DIFF_ARTIFACT_IGNORES = (
    "__pycache__/",
    "*.py[cod]",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ruff_cache/",
    "*.egg-info/",
    "node_modules/",
    ".DS_Store",
)


# 只碰这些后缀的改动，跑 Python 测试套件是**零信号的表演**（本仓已核实：没有任何测试断言
# 仓库真实 README/docs 的内容）。白名单从严：出现任何不在表里的路径 → 一律按代码改动走全量。
_DOC_ONLY_SUFFIXES = (".md", ".markdown", ".rst", ".txt")

_TIER_DOCS = "docs"
_TIER_FULL = "full"


def diff_paths(diff: str) -> list[str]:
    """从 unified diff 里抽出被改动的路径（含新增/删除/改名的两侧）。"""
    paths: list[str] = []
    for line in (diff or "").splitlines():
        if not line.startswith("diff --git "):
            continue
        # `diff --git a/x b/y`——两侧都取（改名时 a≠b，任一侧是代码就得走全量）
        parts = line.split()
        for token in parts[2:4]:
            p = token[2:] if token[:2] in ("a/", "b/") else token
            if p and p != "/dev/null":
                paths.append(p)
    return paths


def verify_tier(diff: str) -> str:
    """按改动面判定验证档位：docs（纯文档，测试无信号）/ full（其余一律全量）。

    真机实测（2026-07-26）：README 改一行也要跑两遍全量测试（自测 + 集成，各约 4 分钟），
    13 分钟的任务里 8 分钟花在零信号的测试上。分档只砍这种表演，**不放松任何代码路径**：
    空 diff、无法解析、出现任何非文档后缀 → 全部落回 full。
    """
    paths = diff_paths(diff)
    if not paths:
        return _TIER_FULL
    return _TIER_DOCS if all(p.lower().endswith(_DOC_ONLY_SUFFIXES) for p in paths) else _TIER_FULL


def _skipped_verification(paths_hint: str = "") -> dict:
    """文档档位的验证结果：**如实标注跳过**（本仓铁律：跳过 ≠ 通过），别谎报"全绿"。"""
    return {"ok": True, "skipped": True, "tier": _TIER_DOCS,
            "output": "纯文档改动（" + (paths_hint or "仅 .md/.txt 等") + "）："
                      "已跳过测试套件——对文档改动它不产生任何信号。**跳过 ≠ 通过**："
                      "本次未获得任何测试证据。",
            "cmd": "(skipped: docs-only)"}


def collect_diff(worktree, *, personal: bool = False) -> str:
    """worktree 内相对 HEAD 的全部改动（含新增文件）的 unified diff。

    用临时 excludesFile 把构建/缓存噪音（见 _DIFF_ARTIFACT_IGNORES）挡在 `git add` 之外，
    不依赖目标仓库自带 .gitignore——否则自测生成的 .pyc 等会污染 diff 并令落分支失败。
    """
    with tempfile.NamedTemporaryFile("w", suffix=".gitexclude",
                                     delete=False, encoding="utf-8") as f:
        f.write("\n".join(_DIFF_ARTIFACT_IGNORES) + "\n")
        excludes = f.name
    try:
        if personal:
            require_personal_git(worktree)
            personal_git(worktree, "-c", f"core.excludesFile={excludes}", "add", "-A")
            return personal_git(worktree, "diff", "--cached", "--binary", "--no-ext-diff", "--no-textconv").stdout
        # `git add` 默认跳过被忽略的未跟踪文件；用 -c 注入 excludesFile 即兜底忽略上面这些。
        _git(worktree, "-c", f"core.excludesFile={excludes}", "add", "-A")
        return _git(worktree, "diff", "--cached", "--binary").stdout
    finally:
        Path(excludes).unlink(missing_ok=True)


def remove_worktree(repo_root, path, *, personal: bool = False) -> None:
    """移除 worktree 并清理目录与登记（幂等、不抛）。"""
    path = Path(path)
    git = personal_git if personal else _git
    git(repo_root, "worktree", "remove", "--force", str(path), check=False)
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)
    git(repo_root, "worktree", "prune", check=False)
    from src.agents.worktree_bindings import forget_worktree_binding
    forget_worktree_binding(str(repo_root), path.name)


def apply_diff_to_branch(repo_root, branch: str, diff: str, message: str, *, run_hooks: bool = True,
                         base: str = "HEAD") -> dict:
    """把 diff 应用到一个**新分支**并提交——用一次性 worktree，绝不碰主工作区/当前分支/main。

    返回 {ok, branch, error}。失败（apply/commit 出错）则删掉刚建的空分支，不留残留。
    """
    path = _worktrees_dir(repo_root) / ("apply-" + branch.replace("/", "-"))
    path.parent.mkdir(parents=True, exist_ok=True)
    if not run_hooks:
        require_personal_git(repo_root)
    if path.exists():
        remove_worktree(repo_root, path, personal=not run_hooks)
    git = _git if run_hooks else personal_git
    checkout = () if run_hooks else ("--no-checkout",)
    add = git(repo_root, "worktree", "add", *checkout, "-b", branch, str(path), base, check=False)
    if add.returncode != 0:
        return {"ok": False, "branch": branch, "error": (add.stderr or "worktree add 失败").strip()[:300]}
    ok = False
    try:
        if not run_hooks:
            checkout_personal_worktree(path)
        applied, err = _apply_diff(path, diff, personal=not run_hooks)    # 直 apply，失败退一步 3way
        if not applied:
            return {"ok": False, "branch": branch, "error": "git apply 失败: " + err}
        if not run_hooks:
            require_personal_git(path)
        git(path, "add", "-A")
        cm = git(path, "commit", "-m", message, check=False)
        if cm.returncode != 0:
            return {"ok": False, "branch": branch, "error": "commit 失败: " + (cm.stderr or "").strip()[:300]}
        ok = True
        return {"ok": True, "branch": branch, "error": ""}
    finally:
        remove_worktree(repo_root, path, personal=not run_hooks)
        if not ok:
            git(repo_root, "branch", "-D", branch, check=False)   # 失败：删掉残留空分支


def apply_diffs_to_branch(repo_root, branch: str, items: list,
                          test_cmd: Optional[list] = None) -> dict:
    """把多个 (diff, message) 依次 apply+commit 到**一个**新分支（一次性 worktree，不碰 main/工作区）。

    用于并行实现的"集成"：每块绿 diff 作为一个提交。某块应用不干净（如互相冲突）则跳过并记账。
    返回 {ok, branch, applied:[msg...], failed:[{msg,error}...], integration}。
    一块都没应用则删掉空分支。

    **集成后验证（给了 test_cmd 时）**：各块只在自己的隔离 worktree（同一 base HEAD）单独验证过，
    组合到一个分支上可能语义冲突/相互破坏（A 改了 B 依赖的行为、共用的测试被同时影响…）——
    全部 apply+commit 后，在集成分支的 worktree 里**再跑一遍测试**，抓"单独绿、合起来红"。
    integration = {ok, output, cmd}（未给 test_cmd 则 None）。集成测试红**不删分支**（保留待修），
    但如实把 integration.ok 标 False，让上层别再谎报"全绿"。
    """
    path = _worktrees_dir(repo_root) / ("apply-" + branch.replace("/", "-"))
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        remove_worktree(repo_root, path)
    add = _git(repo_root, "worktree", "add", "-b", branch, str(path), "HEAD", check=False)
    if add.returncode != 0:
        return {"ok": False, "branch": branch, "applied": [], "integration": None,
                "failed": [{"msg": "(worktree add)", "error": (add.stderr or "").strip()[:300]}]}
    applied: list = []
    failed: list = []
    integration: Optional[dict] = None
    base = _git(path, "rev-parse", "HEAD", check=False).stdout.strip()
    include_local_files(repo_root, path)                  # 被 gitignore 的，不会被下面的 add -A 提交
    try:
        for diff, msg in items:
            if not (diff or "").strip():
                continue
            applied_ok, err = _apply_diff(path, diff)   # 直 apply，失败退一步 3way
            if not applied_ok:
                failed.append({"msg": msg, "error": err})
                _git(path, "reset", "--hard", "HEAD", check=False)   # 清掉 3way 冲突 marker/半成品
                _git(path, "clean", "-fd", check=False)              # 顺带清未跟踪残留，保持干净给下一块
                continue
            _git(path, "add", "-A")
            cm = _git(path, "commit", "-m", msg, check=False)
            if cm.returncode != 0:
                failed.append({"msg": msg, "error": "commit 失败: " + (cm.stderr or "").strip()[:200]})
                continue
            applied.append(msg)
        # 集成后验证：在合并了全部绿块的分支上再跑一遍测试（worktree 还没拆，正好就地测）
        if applied and test_cmd:
            merged = "\n".join(d for d, _m in items if (d or "").strip())
            if verify_tier(merged) == _TIER_DOCS:      # 整批都是文档：同样如实跳过，别演一遍
                integration = _skipped_verification(", ".join(diff_paths(merged))[:120])
            else:
                integration = compare_with_base(repo_root, base, retry_failed(path, run_tests(path, test_cmd)))
        return {"ok": bool(applied), "branch": branch, "applied": applied,
                "failed": failed, "integration": integration}
    finally:
        remove_worktree(repo_root, path)
        if not applied:
            _git(repo_root, "branch", "-D", branch, check=False)


async def in_worktree(repo_root, wid: str,
                      work: Callable[[Path], Awaitable]) -> tuple[str, object]:
    """隔离运行并收集 diff；普通退出清理，需人工核对的尝试保留。"""
    path = _worktrees_dir(repo_root) / wid
    retain, created = False, False

    def create():
        nonlocal created
        result = add_worktree(repo_root, wid)
        created = True  # Set inside the thread before cancellation can discard its return value.
        return result

    try:
        path = await _git_op(create)
        result = await work(path)                          # work（子 agent）在锁外 → 并行时真并发
        return await _git_op(collect_diff, path), result
    except RecoveryRequired as error:
        retain = True
        error.workspace = str(path)
        raise
    finally:
        if created and not retain:
            await _git_op(remove_worktree, repo_root, path)


def _test_timeout(default: int = 1200) -> int:
    """测试超时（秒）：`VORTOONE_TEST_TIMEOUT` 可调（慢机器上全量要更久），非法值用默认。"""
    try:
        value = int(os.getenv("VORTOONE_TEST_TIMEOUT", "") or default)
    except ValueError:
        return default
    return value if value > 0 else default


def _parallel_pytest(cmd: list) -> list:
    """`VORTOONE_TEST_WORKERS`（如 auto / 4）：pytest 命令加 xdist 并行（按文件分发，与本仓门禁同口径）。
    没装 xdist 或命令里已指定 -n 就原样返回——只是提速，不改变测什么。"""
    workers = os.getenv("VORTOONE_TEST_WORKERS", "").strip()
    if not workers or not any("pytest" in str(part) for part in cmd) or "-n" in cmd:
        return cmd
    import importlib.util
    if importlib.util.find_spec("xdist") is None:
        return cmd
    return [*cmd, "-n", workers, "--dist", "loadfile"]


def run_tests(worktree, cmd: Optional[list] = None, timeout: Optional[int] = None, *,
              require_isolation: bool = True, output_limit: int = 4000) -> dict:
    """在 worktree 里跑测试做逐件验证；生成代码默认必须在 OS 沙箱中执行。

    ``VORTOONE_SANDBOX=off`` 是可信环境的显式宿主机 escape hatch。结果携带
    ``sandbox`` 决策证据，避免 autonomous 路径静默降级。
    """
    from src.sandbox.policy import child_env, resolve_sandbox, sandboxed_exec_argv
    from src.utils.python_exe import pytest_argv
    cmd = _parallel_pytest(list(cmd) if cmd else pytest_argv("-q"))
    timeout = timeout or _test_timeout()
    decision = resolve_sandbox(require_isolation=require_isolation)
    evidence = decision.to_dict()
    shown = " ".join(cmd)
    if not decision.allowed:
        return {"ok": False, "output": decision.reason, "cmd": shown,
                "sandbox": evidence, "warning": ""}
    exec_cmd = (sandboxed_exec_argv(worktree, cmd, backend=decision.backend)
                if decision.isolated else cmd)
    # 被测的是候选改动，不是宿主服务：服务自己的运行配置（.env 读进来的 VORTOONE_IM_ROLE、
    # 白名单、调度开关……）不许漏进测试进程——否则用例按宿主的配置走，红在环境而不在改动上
    # （真机 2026-10-11：常驻电脑上 test_im_in_gateway 因继承 IM_ROLE=notify 红）。与本地门禁同口径。
    # 旧名字 VORTOCODE_*（ADR-018 批次 B 之前）也一并挡掉。
    env = {key: value for key, value in child_env().items()
           if not key.startswith(("VORTOONE_", "VORTOCODE_"))}
    if decision.isolated:
        # 让被测代码看得见"我在沙箱里"。沙箱按设计禁掉 fork PTY / 起子进程等能力，
        # 依赖这些能力的用例在这里必红——那是环境限制，不是候选改动的问题。
        # 没有这个标记，流水线的验证关会对**任何**改动一律判红（真机复盘：护城河曾因此全堵）。
        env = {**env, "VORTOONE_IN_SANDBOX": "1"}
    cache_dir = None
    if decision.isolated:
        # 沙箱里 $HOME 只读：jedi / pip / pre-commit 这类往 ~/.cache 写缓存的工具会直接失败，
        # 用例红在「写不了缓存」而不是候选改动上（真机 2026-10-11：test_rename_symbol_tool_cancel）。
        # 给一个跑完即删的临时缓存目录；系统临时目录在两种沙箱里都可写。
        cache_dir = tempfile.mkdtemp(prefix="vortocode-test-cache-")
        env = {**env, "XDG_CACHE_HOME": cache_dir}
    try:
        r = subprocess.run(exec_cmd, cwd=str(worktree), env=env,
                           capture_output=True, text=True, timeout=timeout)
        warning = decision.reason if not decision.isolated else ""
        combined = r.stdout + r.stderr + (("\n" + warning) if warning else "")
        return {"ok": r.returncode == 0, "output": combined[-output_limit:],
                "cmd": shown, "sandbox": evidence, "warning": warning}
    except subprocess.TimeoutExpired:
        warning = decision.reason if not decision.isolated else ""
        output = f"测试超时（>{timeout}s）" + (("\n" + warning) if warning else "")
        return {"ok": False, "output": output, "cmd": shown,
                "sandbox": evidence, "warning": warning}
    except Exception as e:  # noqa: BLE001
        warning = decision.reason if not decision.isolated else ""
        output = f"测试无法运行: {e}" + (("\n" + warning) if warning else "")
        return {"ok": False, "output": output, "cmd": shown,
                "sandbox": evidence, "warning": warning}
    finally:
        if cache_dir:
            shutil.rmtree(cache_dir, ignore_errors=True)


_FAILED_TEST = re.compile(r"^(?:FAILED|ERROR) (\S+?)(?: - .*)?$", re.M)
_BASELINE_MAX = 50


def failed_test_ids(output: str) -> list[str]:
    """pytest 简要汇总里 FAILED / ERROR 的测试 id（去重保序）。"""
    seen: dict = {}
    for match in _FAILED_TEST.finditer(output or ""):
        seen.setdefault(match.group(1), None)
    return list(seen)


def retry_failed(worktree, result: dict) -> dict:
    """测试红了，先把失败的那几个在**同一份代码**上原样重跑一次：重跑通过的是不稳定测试，不算这次改动的错。

    只重跑一次；重跑通过的如实列在 ``flaky`` 里（上层要写进报告）。仍然失败的照常往下交给
    ``compare_with_base`` 判断是不是改动前就红。超时、没解析出失败 id、失败太多、不是 pytest 的原样返回。
    否则偶发失败的测试拿到改动前的代码上多半通过，会被误算成「改动新弄坏的」（真机 2026-10-11）。
    """
    if result.get("ok") or result.get("skipped") or "pytest" not in str(result.get("cmd") or ""):
        return result
    failed = failed_test_ids(result.get("output") or "")
    if not failed or len(failed) > _BASELINE_MAX:
        return result
    from src.utils.python_exe import pytest_argv
    rerun = run_tests(worktree, pytest_argv("-q", *failed))
    output = str(rerun.get("output") or "")
    if "超时" in output[:40] or "无法运行" in output[:40]:
        return result
    still = set(failed_test_ids(output)) if not rerun.get("ok") else set()
    if not rerun.get("ok") and not still:
        return result                                    # 重跑红了却读不出是哪几个：不冒险
    flaky = [test for test in failed if test not in still]
    if not flaky:
        return result
    note = (f"⚠ {len(flaky)} 个测试第一次失败、原样重跑通过（不稳定，未计入本次改动）："
            + "、".join(flaky[:5]) + "\n\n")
    if still:
        # 只把仍然失败的交给下一关；输出换成重跑的，免得下一关又把不稳定的那几个算进去
        return {**result, "flaky": flaky, "output": note + output}
    return {**result, "ok": True, "flaky": flaky, "output": note + str(result.get("output") or "")}


def compare_with_base(repo_root, base: Optional[str], result: dict) -> dict:
    """测试红了，就把失败的那几个测试拿到改动前的代码（base）上再跑一遍。

    改动前就失败的不算这次改动的错：结果改判 ok，并在 ``baseline.preexisting`` 里如实列出
    （上层要写进报告，不能当成全绿）。改动后才出现的失败照样判红，列在 ``baseline.new``。
    跳过的、超时的、找不到失败测试 id 的、失败太多的、不是 pytest 的，原样返回——宁可误判红，
    不可误判绿。在基线上偶发通过的不稳定测试会被算成新失败，同样是偏保守的一侧。
    """
    if result.get("ok") or result.get("skipped") or not base:
        return result
    if "pytest" not in str(result.get("cmd") or ""):
        return result
    failed = failed_test_ids(result.get("output") or "")
    if not failed or len(failed) > _BASELINE_MAX:
        return result
    from src.utils.python_exe import pytest_argv
    import uuid
    path = _worktrees_dir(repo_root) / f"base-{uuid.uuid4().hex[:8]}"
    path.parent.mkdir(parents=True, exist_ok=True)
    add = _git(repo_root, "worktree", "add", "--detach", str(path), base, check=False)
    if add.returncode != 0:
        return result
    include_local_files(repo_root, path)
    try:
        # 改动新加的测试文件在基线上不存在；混进去 pytest 会整轮报「找不到文件」，什么都没跑
        present = [test for test in failed if (path / test.split("::", 1)[0]).exists()]
        if not present:
            return result
        rerun = run_tests(path, pytest_argv("-q", *present))
    finally:
        remove_worktree(repo_root, path)
    if "超时" in str(rerun.get("output") or "")[:40]:
        return result
    on_base = set(failed_test_ids(rerun.get("output") or "")) if not rerun.get("ok") else set()
    new = [test for test in failed if test not in on_base]
    preexisting = [test for test in failed if test in on_base]
    if not preexisting:
        return result
    baseline = {"base": base, "preexisting": preexisting, "new": new}
    if new:
        return {**result, "baseline": baseline}
    return {**result, "ok": True, "baseline": baseline,
            "output": (f"⚠ {len(preexisting)} 个失败的测试在改动前的代码上同样失败，不计入本次改动："
                       + "、".join(preexisting[:5]) + "\n\n" + str(result.get("output") or ""))}


def baseline_note(verification: Optional[dict]) -> str:
    """报告里的一句话：通过是「除了主干上本来就红的那些」。没有就空串。"""
    pre = ((verification or {}).get("baseline") or {}).get("preexisting") or []
    flaky = (verification or {}).get("flaky") or []
    notes = []
    if pre:
        shown = "、".join(pre[:3]) + (f" 等 {len(pre)} 个" if len(pre) > 3 else "")
        notes.append(f"另有 {shown} 测试在改动前的代码上就失败，未计入本次改动，主干需要单独修")
    if flaky:
        shown = "、".join(flaky[:3]) + (f" 等 {len(flaky)} 个" if len(flaky) > 3 else "")
        notes.append(f"{shown} 测试第一次失败、重跑通过，是不稳定测试，需要单独修")
    return f"（{'；'.join(notes)}）" if notes else ""


async def run_isolated_task(repo_root, wid: str, description: str,
                            build_agent: Callable[[str], object],
                            mode: str = "build",
                            test_cmd: Optional[list] = None) -> tuple[str, object, Optional[dict]]:
    """在隔离 worktree 里让可写子 agent 实现 description；给了 test_cmd 就在其中跑测试逐件验证。

    返回 (diff, 子 agent 结论, verification)。verification 为 None（未要求）或 {ok, output, cmd}。
    diff 在跑测试**之前**收集，避免测试产物混入（虽然 __pycache__/.pytest_cache 已 gitignore）。
    build_agent(worktree_path) -> 有 run_turn 的 agent（注入便于测试、也避免本模块依赖 MainAgent）。
    """
    path = _worktrees_dir(repo_root) / wid
    retain, created = False, False

    def create():
        nonlocal created
        result = add_worktree(repo_root, wid)
        created = True
        return result

    try:
        path = await _git_op(create)
        agent = build_agent(str(path))
        from src.agents.taint import merge_nested_taint
        with merge_nested_taint():
            conclusion = await agent.run_turn(
                description, mode=mode, emit=lambda _t: None
            )  # 锁外，真并发
        diff = await _git_op(collect_diff, path)           # 先收 diff，再跑测试
        # 空 diff 没有可验证之物："绿测试 + 空 diff"永远不构成成功（上层要求 diff 非空才算绿），
        # 跑全量测试纯烧时间（本仓一轮 ~4 分钟）——短路跳过，让上层直接走 no-op/通道故障分类。
        if not (test_cmd and diff.strip()):
            return diff, conclusion, None
        if verify_tier(diff) == _TIER_DOCS:            # 纯文档：测试给不出任何信号，如实跳过
            return diff, conclusion, _skipped_verification(", ".join(diff_paths(diff))[:120])
        # pytest 慢且阻塞：丢线程跑（锁外），既不冻 UI、并行时多个测试也能真并发（各自独立 worktree）
        verification = await await_thread(run_tests, path, test_cmd)
        if not verification.get("ok"):              # 改动前就红的测试不算这次改动的错
            head = _git(path, "rev-parse", "HEAD", check=False).stdout.strip()
            verification = await await_thread(compare_with_base, repo_root, head, verification)
        return diff, conclusion, verification
    except RecoveryRequired as error:
        retain = True
        error.workspace = str(path)
        raise
    finally:
        if created and not retain:
            await _git_op(remove_worktree, repo_root, path)


def ensure_branch(repo_root, branch: str, base: str = "HEAD") -> None:
    """branch 不存在则在 base 处建（不切换、不碰工作区/当前分支）。幂等。给依赖子任务一个落脚的基底分支。"""
    exists = _git(repo_root, "rev-parse", "--verify", "--quiet", branch, check=False).returncode == 0
    if not exists:
        _git(repo_root, "branch", branch, base, check=False)


async def run_dependent_on_branch(repo_root, wid: str, branch: str, description: str,
                                  build_agent: Callable[[str], object], message: str,
                                  test_cmd: Optional[list] = None) -> dict:
    """在 branch **之上**跑一个有依赖的子任务（接力）：worktree 检出 branch（于是子 agent 看得见
    前面已落的改动）→ 实现+自测 → 绿则**就地 commit 到 branch**（推进 tip，供下一个依赖子任务看见）；
    红/无改动则丢弃、branch 不动。返回 {ok, conclusion, output}。绝不碰主工作区/主分支。
    """
    path = _worktrees_dir(repo_root) / wid
    retain = False
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise RuntimeError("隔离工作区已存在，请先核对并显式清理；未覆盖原工作区")
    # 检出 branch（非 detached）——git 操作丢线程 + 全局串行（不冻循环/不竞争共享 .git）
    try:
        add = await _git_op(_git, repo_root, "worktree", "add", str(path), branch, check=False)
        if add.returncode != 0:
            return {"ok": False, "conclusion": "", "output": "worktree add 失败: " + (add.stderr or "").strip()[:200]}
        await _git_op(include_local_files, repo_root, path)
        agent = build_agent(str(path))
        from src.agents.taint import merge_nested_taint
        try:
            with merge_nested_taint():
                conclusion = await agent.run_turn(
                    description, mode="build", emit=lambda _t: None
                )  # 锁外
        except ToolTurnYield:
            raise
        except RecoveryRequired as error:
            retain = True
            error.workspace = str(path)
            return {"ok": False, "conclusion": "", "output": str(error),
                    "failure_kind": "recovery_required", "retained_worktree": str(path)}
        except Exception as e:  # noqa: BLE001 —— 通道故障（LLM 502/超时）：如实报因，branch 不动
            return {"ok": False, "conclusion": "",
                    "output": "LLM 通道故障: " + (str(e) or repr(e))[:300]}
        # 子 agent 没改任何文件：不必烧一轮全量测试，直接如实报"无改动"（与 commit 判定同义提前）
        st = await _git_op(_git, path, "status", "--porcelain", check=False)
        if not (st.stdout or "").strip():
            return {"ok": False, "conclusion": conclusion, "output": "无改动（子 agent 未修改任何文件）"}
        ver = (await await_thread(run_tests, path, test_cmd)) if test_cmd else {"ok": True, "output": ""}
        if not ver["ok"]:                                  # 自测没过：不提交，branch 保持原样
            return {"ok": False, "conclusion": conclusion, "output": ver["output"][-1500:]}
        await _git_op(_git, path, "add", "-A", check=False)
        cm = await _git_op(_git, path, "commit", "-m", message, check=False)
        if cm.returncode != 0:                             # 无改动 / 提交失败
            return {"ok": False, "conclusion": conclusion,
                    "output": "无改动或提交失败: " + (cm.stdout + cm.stderr).strip()[:200]}
        return {"ok": True, "conclusion": conclusion, "output": ""}
    finally:
        if not retain:
            await _git_op(remove_worktree, repo_root, path)


def run_runtime_check(worktree, profile: dict, timeout: int = 180, *,
                      repo_root=None, run_id: str = "") -> dict:
    """在 worktree 里跑一条**运行时验证** profile（"真能跑起来"，不止"测试绿"），返回 {ok, name, cmd, output}。

    三种形态（见 verify_profiles）：
    - **serve + check**：后台起 serve（复用后台命令基础设施——沙箱同源、退出时按进程组 killpg 连根收），
      反复跑 check 探活直到通过或 ready_timeout 秒；无论成败**都停掉 serve**。判定=最后一次 check 是否通过。
      serve 中途自己崩了则带其输出提前判失败。
    - **serve + browser**：可选 check 先探活，然后在 loopback-only Playwright 中加载页面、留截图证据。
      证据写到主工作区而非临时 worktree，所以集成 worktree 清理后仍可诊断。
    - **只有 cmd**：阻塞跑 cmd，退出码判定（自包含冒烟/e2e/build）。
    危险命令（serve/check/cmd 任一）一律先被 is_dangerous 拦下：拒绝执行、判不通过。
    """
    import time
    from src.agents.shell import (is_dangerous, read_background, run_command,
                                  run_command_background, stop_background)
    name = str(profile.get("name") or "runtime")
    serve = str(profile.get("serve") or "").strip()
    check = str(profile.get("check") or "").strip()
    cmd = str(profile.get("cmd") or "").strip()
    browser_config = profile.get("browser") if isinstance(profile.get("browser"), dict) else None

    def _guard(command: str) -> str:
        why = is_dangerous(command)
        return f"拒绝执行高危验证命令: {why}" if why else ""

    def _run_once(command: str, tmo: float) -> tuple[bool, str, dict, str]:
        r = run_command(worktree, command, timeout=tmo, require_isolation=True)
        warning = str(r.get("warning") or "")
        return (bool(r.get("ok")), str(r.get("output") or ""),
                dict(r.get("sandbox") or {}), warning)

    def _with_sandbox_warning(output: str, warning: str, limit: int = 4000) -> str:
        """Keep non-isolated evidence at the tail so output truncation cannot hide it."""
        if not warning:
            return output[-limit:]
        suffix = "\n" + warning
        budget = max(0, limit - len(suffix))
        return output[-budget:] + suffix

    def _serve_tail(bid_local) -> str:
        """Formatted, truncated serve stdout tail suffix (empty when there is none)."""
        tail = (read_background(bid_local, tail=25) or {}).get("output", "")
        return f"\n--- serve 输出尾部 ---\n{tail}" if tail else ""

    if serve:
        # Readiness probe. When a browser probe will run, an explicit `check` is
        # the only pre-flight (browser does the real verification); otherwise
        # fall back to `cmd` as the probe so legacy serve+cmd profiles keep
        # working instead of passing vacuously.
        probe = check if browser_config else (check or cmd)
        probe_label = "check" if check else "cmd"
        for command in (serve, probe):
            if not command:
                continue
            blocked = _guard(command)
            if blocked:
                return {"ok": False, "name": name, "cmd": command, "output": blocked}
        ready_timeout = int(profile.get("ready_timeout") or 30)
        bg = run_command_background(worktree, serve, require_isolation=True)
        if not bg.get("ok"):
            return {"ok": False, "name": name, "cmd": serve,
                    "output": f"起 serve 失败: {bg.get('error', '')}",
                    "sandbox": bg.get("sandbox") or {}}
        bid = bg["id"]
        sandbox_evidence = bg.get("sandbox") or {}
        sandbox_warning = str(bg.get("warning") or "")
        ok, probe_out = not bool(probe), ""
        try:
            if probe:
                deadline = time.monotonic() + ready_timeout
                while time.monotonic() < deadline:
                    st = read_background(bid, tail=40)
                    if st.get("ok") and st.get("status") == "exited":   # serve 先崩了 → 别再探
                        probe_out = (f"serve 进程提前退出（code={st.get('code')}）:\n"
                                     f"{st.get('output', '')}")
                        break
                    remaining = max(0.05, deadline - time.monotonic())
                    ok, probe_out, sandbox_evidence, sandbox_warning = _run_once(
                        probe, max(0.05, min(30.0, remaining)))
                    if ok:
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    time.sleep(min(1.5, remaining))
            if not ok:
                return {"ok": False, "name": name,
                        "cmd": f"serve: {serve} | {probe_label}: {probe}",
                        "output": _with_sandbox_warning(
                            probe_out + _serve_tail(bid), sandbox_warning),
                        "sandbox": sandbox_evidence}

            if browser_config:
                from src.browser.verify import run_browser_probe, safe_evidence_path
                root = Path(repo_root or worktree)
                evidence = safe_evidence_path(root, run_id or f"manual-{time.time_ns()}", name)
                source = _git(worktree, "rev-parse", "HEAD", check=False)
                source_status = _git(worktree, "status", "--porcelain", check=False)
                browser_result = run_browser_probe(
                    browser_config, evidence, timeout_seconds=ready_timeout)
                browser_result["evidence_context"] = {
                    "run_id": run_id, "profile": name,
                    "source_commit": source.stdout.strip() if source.returncode == 0 else "",
                    "source_dirty": bool(source_status.stdout.strip()) if source_status.returncode == 0 else None,
                    "environment": "local-loopback",
                }
                if source.returncode == 0 and (
                    _git(worktree, "rev-parse", "HEAD", check=False).stdout != source.stdout
                    or _git(worktree, "status", "--porcelain", check=False).stdout != source_status.stdout
                ):
                    browser_result["ok"] = False
                    browser_result["output"] = "浏览器验收期间源码状态发生变化，请在固定版本重新验收"
                # Any early serve exit means the browser probed a stale/other
                # process, not this branch's serve — fail regardless of code,
                # matching the check path's "exited → failure" semantics.
                st = read_background(bid, tail=25) or {}
                if st.get("ok") and st.get("status") == "exited":
                    browser_result["ok"] = False
                    browser_result["output"] = (
                        (browser_result.get("output") or "")
                        + f"；serve 进程提前退出（code={st.get('code')}）")
                browser_result["output"] = _with_sandbox_warning(
                    str(browser_result.get("output") or "") + _serve_tail(bid),
                    sandbox_warning)
                return {"name": name, "cmd": f"serve: {serve} | browser: {browser_config['url']}",
                        "sandbox": sandbox_evidence, **browser_result}

            return {"ok": ok, "name": name,
                    "cmd": f"serve: {serve} | {probe_label}: {probe}",
                    "output": _with_sandbox_warning(
                        probe_out + _serve_tail(bid), sandbox_warning),
                    "sandbox": sandbox_evidence}
        finally:
            stop_background(bid)

    target = cmd or check
    blocked = _guard(target)
    if blocked:
        return {"ok": False, "name": name, "cmd": target, "output": blocked}
    ok, out, sandbox_evidence, sandbox_warning = _run_once(target, timeout)
    return {"ok": ok, "name": name, "cmd": target,
            "output": _with_sandbox_warning(out, sandbox_warning),
            "sandbox": sandbox_evidence}


def _fold_runtime_verify(repo_root, worktree, result: dict, run_id: str) -> dict:
    """单测过后，按**目标分支自己**的 `.vortoone/verify.yaml`（从 worktree 读，不是主工作区！）跑
    运行时验证并把结果并进 result。

    - 从 worktree 读配置：这样本次分支新增/改的 verify.yaml 会按分支自己的配置执行（而非主工作区旧配置）。
    - verify.yaml 解析失败 → **不静默跳过**：记一条失败的 runtime 项、整体判红（用户 opt-in 了就得让他修配置）。
    - 有 auto profile → 逐条跑，任一红则整体红；没配 → result 原样返回（行为与不开运行时验证一致）。
    """
    from src.agents.verify_profiles import auto_verify_profiles
    profiles, err = auto_verify_profiles(str(worktree))
    if err:
        result["runtime"] = [{"name": "verify.yaml", "ok": False,
                              "cmd": ".vortoone/verify.yaml",
                              "output": f".vortoone/verify.yaml 解析失败，无法执行运行时验证：{err}"}]
        result["ok"] = False
    elif profiles:
        runtime = [run_runtime_check(worktree, prof, repo_root=repo_root, run_id=run_id)
                   for prof in profiles]
        result["runtime"] = runtime
        if not all(rc.get("ok") for rc in runtime):
            result["ok"] = False
    return result


def _branch_changed_paths(repo_root, base: str, branch: str) -> list[str]:
    """分支相对 base 改了哪些文件（三点 diff）。git 失败返回空表——调用方据此落回全量。"""
    r = _git(repo_root, "diff", "--name-only", f"{base}...{branch}", check=False)
    if r.returncode != 0:
        return []
    return [line.strip() for line in (r.stdout or "").splitlines() if line.strip()]


def verify_branch(repo_root, branch: str, test_cmd: list, wid: str,
                  runtime: bool = False, base: Optional[str] = None) -> dict:
    """在临时 worktree 检出 branch 跑一遍测试做**最终集成验证**，返回 {ok, output, cmd}；清理 worktree。

    （dev_auto 把并行批 + 依赖接力都落到同一分支后，用它对整条分支做一次权威全量复验。）

    runtime=True 且**单测先过**时，再按**目标分支自己**的 `.vortoone/verify.yaml` 里标 auto 的
    profile 跑运行时验证（"真能跑起来"），结果并进 `result["runtime"]`、任一红/配置坏则整体 ok=False。
    单测就红则跳过运行时（省时，反正已判失败）。

    base：给了就按「整条分支相对 base」判档——纯文档改动如实跳过（与逐件落分支同一规矩；
    真机 2026-10-11：只加一个 .md，集成时仍串行跑全量、超时判失败）。算不出改动面一律全量。
    """
    if base:
        paths = _branch_changed_paths(repo_root, base, branch)
        if paths and all(p.lower().endswith(_DOC_ONLY_SUFFIXES) for p in paths):
            return _skipped_verification(", ".join(paths)[:120])
    path = _worktrees_dir(repo_root) / wid
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        remove_worktree(repo_root, path)
    add = _git(repo_root, "worktree", "add", str(path), branch, check=False)
    if add.returncode != 0:
        return {"ok": False, "output": "worktree add 失败: " + (add.stderr or "").strip()[:200], "cmd": ""}
    include_local_files(repo_root, path)
    try:
        result = compare_with_base(repo_root, base, retry_failed(path, run_tests(path, test_cmd)))
        if result.get("ok") and runtime:
            result = _fold_runtime_verify(repo_root, path, result, wid)
        return result
    finally:
        remove_worktree(repo_root, path)
