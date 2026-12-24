"""Worktree 仓库级引导配置（兼容 vorto.yaml / orca.yaml + .worktreeinclude）与外部 IDE 启动器（ADR-043 Phase 8）。

安全约束：
- 仅读取仓库根常规非符号链接的 ``vorto.yaml`` / ``orca.yaml``（上限 64 KB）与 ``.worktreeinclude``。
- ``sharedDirectories`` 严格限制在主仓库根内（禁止 ``..``、绝对路径、``.git``、状态目录与软链逃逸）。
- ``scripts.setup`` / ``scripts.archive`` 绝不未经信任自动执行：必须由所有者对当前脚本文本的精确
  SHA-256 指纹显式授权（脚本内容一旦变化自动失效），且受 ``PolicyGuard`` 与 ``shell_enabled`` 约束。
- 外部 IDE 启动严格限于静态白名单可执行目标，绝不拼装 shell 命令字符串。
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any, Mapping, Optional, Sequence

import yaml

from src.agents.worktree import local_includes
from src.utils.state_dir import STATE_DIRNAMES
from src.workflow.workbench_space.models import WorkbenchError, WorkbenchSecurityError
from src.workflow.workbench_space.worktree_pool import resolve_git_repo_root, resolve_within_worktree

CONFIG_FILENAMES: tuple[str, ...] = ("vorto.yaml", "orca.yaml")
_MAX_CONFIG_BYTES = 64 * 1024
_MAX_SCRIPT_CHARS = 8000
_MAX_SHARED_DIRS = 20
_MAX_DEFAULT_TABS = 10
_STARTUP_POLICIES = frozenset({"wait-for-setup", "parallel", "manual"})


@dataclass(frozen=True)
class RepoBootstrapSpec:
    repo_root: str
    config_file: Optional[str]
    setup_script: str
    archive_script: str
    script_hash: str
    startup_policy: str
    shared_directories: tuple[str, ...]
    included_files: tuple[str, ...]
    default_tabs: tuple[dict[str, str], ...]
    warnings: tuple[str, ...] = ()

    def to_dict(self, *, trusted: bool = False, trusted_by: str = "", trusted_at: Optional[float] = None) -> dict[str, Any]:
        return {
            "repoRoot": self.repo_root,
            "configFile": self.config_file,
            "hasConfig": bool(self.config_file or self.included_files),
            "setupScript": self.setup_script,
            "archiveScript": self.archive_script,
            "hasSetupScript": bool(self.setup_script.strip()),
            "hasArchiveScript": bool(self.archive_script.strip()),
            "scriptHash": self.script_hash,
            "startupPolicy": self.startup_policy,
            "sharedDirectories": list(self.shared_directories),
            "includedFiles": list(self.included_files),
            "defaultTabs": [dict(t) for t in self.default_tabs],
            "warnings": list(self.warnings),
            "trusted": trusted,
            "trustedBy": trusted_by,
            "trustedAt": trusted_at,
        }


def compute_script_hash(setup_script: str, archive_script: str) -> str:
    if not setup_script.strip() and not archive_script.strip():
        return ""
    payload = json.dumps(
        {"setup": setup_script.strip(), "archive": archive_script.strip()},
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _validate_relative_dir(raw: str) -> Optional[str]:
    clean = str(raw or "").strip().replace("\\", "/").strip("/")
    if not clean or "\x00" in clean or clean.startswith("/"):
        return None
    parts = Path(clean).parts
    if not parts or any(p in ("..", ".", "") for p in parts):
        return None
    if parts[0] == ".git" or parts[0] in STATE_DIRNAMES:
        return None
    return clean


def _parse_tabs(raw: Any) -> tuple[dict[str, str], ...]:
    if not isinstance(raw, list):
        return ()
    tabs: list[dict[str, str]] = []
    for entry in raw[:_MAX_DEFAULT_TABS]:
        if isinstance(entry, Mapping):
            title = str(entry.get("title") or "").strip()[:64]
            if not title:
                continue
            tab: dict[str, str] = {"title": title}
            if entry.get("toolId"):
                tab["toolId"] = str(entry["toolId"]).strip()[:48]
            if entry.get("command"):
                tab["command"] = str(entry["command"]).strip()[:240]
            tabs.append(tab)
    return tuple(tabs)


def inspect_repo_bootstrap(repo_root: str | Path) -> RepoBootstrapSpec:
    """只读解析仓库根目录的 ``vorto.yaml`` / ``orca.yaml`` 与 ``.worktreeinclude``。"""
    top = resolve_git_repo_root(repo_root)
    config_name: Optional[str] = None
    parsed: Mapping[str, Any] = {}
    warnings: list[str] = []

    for candidate in CONFIG_FILENAMES:
        path = top / candidate
        if not path.exists():
            continue
        if path.is_symlink() or not path.is_file():
            warnings.append(f"已忽略非普通配置文件：{candidate}")
            continue
        size = path.stat().st_size
        if size > _MAX_CONFIG_BYTES:
            warnings.append(f"配置文件过大（>{_MAX_CONFIG_BYTES} 字节），已忽略：{candidate}")
            continue
        try:
            raw_obj = yaml.safe_load(path.read_text(encoding="utf-8"))
        except Exception as err:
            warnings.append(f"解析 {candidate} 失败：{str(err)[:160]}")
            config_name = candidate
            break
        config_name = candidate
        if isinstance(raw_obj, Mapping):
            parsed = raw_obj
        elif raw_obj is not None:
            warnings.append(f"{candidate} 顶层必须是 YAML 映射对象")
        break

    scripts = parsed.get("scripts") if isinstance(parsed.get("scripts"), Mapping) else {}
    setup_raw = scripts.get("setup") if isinstance(scripts, Mapping) else ""
    archive_raw = scripts.get("archive") if isinstance(scripts, Mapping) else ""
    setup_script = str(setup_raw or "").strip()[:_MAX_SCRIPT_CHARS] if isinstance(setup_raw, str) else ""
    archive_script = str(archive_raw or "").strip()[:_MAX_SCRIPT_CHARS] if isinstance(archive_raw, str) else ""

    policy_raw = str(parsed.get("setupAgentStartupPolicy") or "manual").strip()
    startup_policy = policy_raw if policy_raw in _STARTUP_POLICIES else "manual"

    wt_section = parsed.get("worktree") if isinstance(parsed.get("worktree"), Mapping) else {}
    raw_shared = wt_section.get("sharedDirectories") if isinstance(wt_section, Mapping) else []
    shared_dirs: list[str] = []
    if isinstance(raw_shared, Sequence) and not isinstance(raw_shared, (str, bytes)):
        for item in raw_shared[:_MAX_SHARED_DIRS]:
            valid = _validate_relative_dir(str(item))
            if valid is None:
                warnings.append(f"已跳过不安全的 sharedDirectories 项：{item!r}")
                continue
            if valid not in shared_dirs:
                shared_dirs.append(valid)

    default_tabs = _parse_tabs(parsed.get("defaultTabs"))

    try:
        included = tuple(local_includes(top))
    except Exception:
        included = ()

    return RepoBootstrapSpec(
        repo_root=str(top),
        config_file=config_name,
        setup_script=setup_script,
        archive_script=archive_script,
        script_hash=compute_script_hash(setup_script, archive_script),
        startup_policy=startup_policy,
        shared_directories=tuple(shared_dirs),
        included_files=included,
        default_tabs=default_tabs,
        warnings=tuple(warnings),
    )


def apply_safe_worktree_bootstrap(
    repo_root: str | Path,
    worktree_path: str | Path,
) -> dict[str, Any]:
    """应用无需执行命令的安全引导项：按 ``vorto.yaml`` / ``orca.yaml`` 软链共享目录。

    注：``.worktreeinclude`` 拷贝已由 ``create_managed_worktree`` 内部的 ``include_local_files`` 完成。
    """
    spec = inspect_repo_bootstrap(repo_root)
    top = Path(spec.repo_root).resolve()
    wt = Path(worktree_path).resolve()
    if not wt.is_dir():
        raise WorkbenchError(f"工作树目录不存在：{wt}")

    linked: list[str] = []
    skipped: list[str] = []
    for rel in spec.shared_directories:
        source = (top / rel).resolve()
        try:
            source.relative_to(top)
        except ValueError:
            skipped.append(rel)
            continue
        if not source.is_dir() or source.is_symlink():
            skipped.append(rel)
            continue
        try:
            target = resolve_within_worktree(wt, rel)
        except (WorkbenchError, WorkbenchSecurityError):
            skipped.append(rel)
            continue
        if target.exists() or target.is_symlink():
            skipped.append(rel)
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(source, target, target_is_directory=True)
            linked.append(rel)
        except OSError:
            skipped.append(rel)

    return {
        "configFile": spec.config_file,
        "linkedSharedDirs": linked,
        "skippedSharedDirs": skipped,
        "includedFiles": list(spec.included_files),
        "hasSetupScript": bool(spec.setup_script.strip()),
        "scriptHash": spec.script_hash,
    }


# ── 外部 IDE 安全启动器（静态白名单，shell=False） ────────────────────────


@dataclass(frozen=True)
class ExternalIdeSpec:
    ide_id: str
    name: str
    binaries: tuple[str, ...]
    macos_app: Optional[str] = None


EXTERNAL_IDE_SPECS: tuple[ExternalIdeSpec, ...] = (
    ExternalIdeSpec("antigravity", "Antigravity", ("agy", "antigravity"), macos_app="Antigravity"),
    ExternalIdeSpec("cursor", "Cursor", ("cursor",), macos_app="Cursor"),
    ExternalIdeSpec("vscode", "VS Code", ("code",), macos_app="Visual Studio Code"),
    ExternalIdeSpec("windsurf", "Windsurf", ("windsurf",), macos_app="Windsurf"),
    ExternalIdeSpec("zed", "Zed", ("zed",), macos_app="Zed"),
    ExternalIdeSpec("finder", "File Manager", ("open", "xdg-open", "explorer")),
)

_IDE_BY_ID: dict[str, ExternalIdeSpec] = {spec.ide_id: spec for spec in EXTERNAL_IDE_SPECS}


def _resolve_ide_argv(spec: ExternalIdeSpec, target_dir: str) -> Optional[list[str]]:
    if spec.ide_id == "finder":
        if sys.platform == "darwin":
            exe = shutil.which("open")
            return [exe, target_dir] if exe else None
        if sys.platform == "win32":
            exe = shutil.which("explorer")
            return [exe, target_dir] if exe else None
        exe = shutil.which("xdg-open")
        return [exe, target_dir] if exe else None

    for candidate in spec.binaries:
        found = shutil.which(candidate)
        if found:
            return [found, target_dir]

    if sys.platform == "darwin" and spec.macos_app:
        app_path = Path("/Applications") / f"{spec.macos_app}.app"
        user_app = Path.home() / "Applications" / f"{spec.macos_app}.app"
        open_bin = shutil.which("open")
        if open_bin and (app_path.is_dir() or user_app.is_dir()):
            chosen = app_path if app_path.is_dir() else user_app
            return [open_bin, "-a", str(chosen), target_dir]
    return None


def list_external_ides() -> list[dict[str, Any]]:
    """探测本机已安装的外部 IDE / 文件管理器白名单。"""
    results: list[dict[str, Any]] = []
    for spec in EXTERNAL_IDE_SPECS:
        argv = _resolve_ide_argv(spec, ".")
        results.append(
            {
                "id": spec.ide_id,
                "name": spec.name,
                "available": argv is not None,
            }
        )
    return results


def launch_external_ide(ide_id: str, target_dir: str | Path) -> dict[str, Any]:
    """在白名单外部 IDE 中打开指定本地目录（shell=False，严格拒绝未知目标或不存在目录）。"""
    clean_id = str(ide_id or "").strip().lower()
    spec = _IDE_BY_ID.get(clean_id)
    if spec is None:
        raise WorkbenchSecurityError(f"不支持的外部 IDE 目标：{ide_id!r}")
    resolved = Path(target_dir).expanduser().resolve()
    if not resolved.is_dir():
        raise WorkbenchError(f"目标工作目录不存在：{resolved}")
    argv = _resolve_ide_argv(spec, str(resolved))
    if argv is None:
        raise WorkbenchError(f"本机未检测到 {spec.name}，请确认已安装并将其 CLI 加入 PATH")
    try:
        subprocess.Popen(
            argv,
            cwd=str(resolved),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=(sys.platform != "win32"),
            close_fds=True,
        )
    except OSError as err:
        raise WorkbenchError(f"无法启动 {spec.name}：{str(err)[:200]}") from err
    return {
        "launched": True,
        "ideId": spec.ide_id,
        "name": spec.name,
        "path": str(resolved),
    }
