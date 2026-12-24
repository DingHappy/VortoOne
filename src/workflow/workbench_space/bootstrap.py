"""Worktree 仓库级引导配置（兼容 vorto.yaml / orca.yaml + .worktreeinclude）与外部 IDE 启动器（ADR-043 Phase 8）。

安全约束：
- 仅读取仓库根常规非符号链接的 ``vorto.yaml`` / ``orca.yaml``（上限 64 KB）与 ``.worktreeinclude``。
- ``sharedDirectories`` 严格限制在主仓库根内（禁止 ``..``、绝对路径、``.git``、状态目录与软链逃逸）。
- ``scripts.setup`` / ``scripts.archive`` 绝不未经信任自动执行：必须由所有者对当前脚本文本的精确
  SHA-256 指纹显式授权（脚本内容一旦变化自动失效），且受 ``PolicyGuard`` 与 ``shell_enabled`` 约束。
- 外部 IDE 启动严格限于静态白名单可执行目标，绝不拼装 shell 命令字符串。
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Any, Iterator, Mapping, Optional, Sequence

import yaml

from src.agents.worktree import WORKTREE_INCLUDE, _INCLUDE_MAX_BYTES, _INCLUDE_MAX_FILES, personal_git
from src.sandbox import policy as sandbox_policy
from src.utils.state_dir import STATE_DIRNAMES
from src.workflow.workbench_space.models import WorkbenchConflict, WorkbenchError, WorkbenchSecurityError
from src.workflow.workbench_space.worktree_pool import resolve_git_repo_root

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
    invalid_scripts: bool = False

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
        {"setup": setup_script, "archive": archive_script},
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _validate_relative_dir(raw: str) -> Optional[str]:
    if not isinstance(raw, str):
        return None
    # Preserve leading separators and reject drive letters even on Unix hosts.
    clean = raw.strip().replace("\\", "/").rstrip("/")
    if not clean or clean.startswith("/") or ":" in clean or "\x00" in clean:
        return None
    for part in clean.split("/"):
        if not part or part.endswith((".", " ")) or part.casefold() in {".git", *STATE_DIRNAMES}:
            return None
    return clean


def _plain(info: os.stat_result, kind: int) -> bool:
    return stat.S_IFMT(info.st_mode) == kind and not (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


@contextmanager
def _entry(root: Path, relative: str, *, create_parents: bool = False) -> Iterator[tuple[str, Optional[int]]]:
    """Walk validated components without following links, including links inside the root."""
    path = Path(relative)
    if os.open not in os.supports_dir_fd:
        parent = root
        for part in path.parts[:-1]:
            parent /= part
            if create_parents:
                parent.mkdir(exist_ok=True)
            if not _plain(parent.lstat(), stat.S_IFDIR):
                raise NotADirectoryError(str(parent))
        yield str(parent / path.name), None
        return

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        for part in path.parts[:-1]:
            if create_parents:
                try:
                    os.mkdir(part, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield path.name, fd
    finally:
        os.close(fd)


def _read_file(root: Path, rel: str, limit: int) -> tuple[bytes, int]:
    with _entry(root, rel) as (leaf, parent):
        if not _plain(os.stat(leaf, dir_fd=parent, follow_symlinks=False), stat.S_IFREG):
            raise ValueError("不是普通文件")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(leaf, flags, dir_fd=parent), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not _plain(info, stat.S_IFREG):
                raise ValueError("不是普通文件")
            if info.st_size > limit:
                raise ValueError(f"文件过大（>{limit} 字节）")
            data = stream.read(info.st_size + 1)
            if len(data) != info.st_size:
                raise ValueError("读取期间文件大小发生变化")
            return data, info.st_mode & 0o777


def _selected_includes(top: Path) -> list[str]:
    """Use the same Git ignore rules and limits as local_includes, with isolated personal Git."""
    try:
        rules, _ = _read_file(top, WORKTREE_INCLUDE, _MAX_CONFIG_BYTES)
    except (FileNotFoundError, ValueError):
        return []
    # Git reopens --exclude-from by name. Give it the checked bytes rather than a mutable repo path.
    with tempfile.TemporaryDirectory() as directory:
        snapshot = Path(directory) / WORKTREE_INCLUDE
        snapshot.write_bytes(rules)
        listed = personal_git(
            top, "ls-files", "-z", "--others", "--ignored", f"--exclude-from={snapshot}", binary=True
        )
    names = [name for name in listed.stdout.decode().split("\0") if name and _validate_relative_dir(name) == name]
    if not names:
        return []
    checked = personal_git(
        top, "check-ignore", "-z", "--stdin", stdin="\0".join(names) + "\0", binary=True, check=False
    )
    if checked.returncode != 0:
        return []
    ignored = set(checked.stdout.decode().split("\0"))
    selected: list[str] = []
    size = 0
    for rel in names:
        if rel not in ignored:
            continue
        try:
            with _entry(top, rel) as (leaf, parent):
                info = os.stat(leaf, dir_fd=parent, follow_symlinks=False)
        except OSError:
            continue
        if not _plain(info, stat.S_IFREG):
            continue
        size += info.st_size
        if size > _INCLUDE_MAX_BYTES or len(selected) >= _INCLUDE_MAX_FILES:
            break
        selected.append(rel)
    return selected


def detach_unused_bootstrap_links(top: Path, wt: Path, paths: Sequence[str]) -> None:
    """回收未启动的工作树时，只解除本次创建且仍指向原共享目录的链接。"""
    for rel in paths:
        if _validate_relative_dir(rel) != rel:
            raise WorkbenchConflict("本地引导路径已变化，已保留工作树")
        with _entry(wt, rel) as (leaf, parent):
            info = os.stat(leaf, dir_fd=parent, follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                if os.readlink(leaf, dir_fd=parent) != str(top / rel):
                    raise WorkbenchConflict("共享目录链接已变化，已保留工作树")
                os.unlink(leaf, dir_fd=parent)
            elif _read_file(top, rel, _INCLUDE_MAX_BYTES)[0] != _read_file(wt, rel, _INCLUDE_MAX_BYTES)[0]:
                raise WorkbenchConflict("引导文件已编辑，已保留工作树")


def copy_worktree_includes(repo_root: str | Path, worktree_path: str | Path) -> list[str]:
    """Copy selected files once at checkout and report only newly created paths."""
    top, wt = Path(repo_root), Path(worktree_path)
    if not _plain(top.lstat(), stat.S_IFDIR) or not _plain(wt.lstat(), stat.S_IFDIR):
        raise WorkbenchSecurityError("仓库或工作树目录不能是链接")
    copied: list[str] = []
    remaining = _INCLUDE_MAX_BYTES
    for rel in _selected_includes(top):
        try:
            data, mode = _read_file(top, rel, remaining)
        except (FileNotFoundError, NotADirectoryError, ValueError):
            continue
        try:
            with _entry(wt, rel, create_parents=True) as (leaf, parent):
                fd = os.open(leaf, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode, dir_fd=parent)
        except (FileExistsError, NotADirectoryError):
            continue
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        copied.append(rel)
        remaining -= len(data)
    return copied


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


def inspect_repo_bootstrap(repo_root: str | Path, *, scan_includes: bool = True) -> RepoBootstrapSpec:
    """只读解析仓库根目录的 ``vorto.yaml`` / ``orca.yaml`` 与 ``.worktreeinclude``。"""
    top = resolve_git_repo_root(repo_root)
    config_name: Optional[str] = None
    parsed: Mapping[str, Any] = {}
    warnings: list[str] = []

    invalid_scripts = False
    for candidate in CONFIG_FILENAMES:
        try:
            data, _ = _read_file(top, candidate, _MAX_CONFIG_BYTES)
        except FileNotFoundError:
            continue
        except (ValueError, OSError) as err:
            warnings.append(f"已忽略配置文件 {candidate}：{err}")
            invalid_scripts = True
            config_name = candidate
            break
        config_name = candidate
        try:
            raw_obj = yaml.safe_load(data.decode("utf-8"))
        except (ValueError, yaml.YAMLError, RecursionError):
            warnings.append(f"解析 {candidate} 失败")
            invalid_scripts = True
            break
        if isinstance(raw_obj, Mapping):
            parsed = raw_obj
        elif raw_obj is not None:
            warnings.append(f"{candidate} 顶层必须是 YAML 映射对象")
            invalid_scripts = True
        break

    scripts = parsed.get("scripts", {})
    if not isinstance(scripts, Mapping):
        warnings.append("scripts 必须是 YAML 映射对象")
        invalid_scripts = True
        scripts = {}
    for key in ("setup", "archive"):
        value = scripts.get(key, "")
        if not isinstance(value, str) or "\x00" in value or len(value) > _MAX_SCRIPT_CHARS:
            warnings.append(f"scripts.{key} 必须是不含空字符且不超过 {_MAX_SCRIPT_CHARS} 字符的文本，已禁用脚本")
            invalid_scripts = True
    # The displayed, hashed and executed strings must be identical. Never approve a truncated command.
    setup_script = "" if invalid_scripts else scripts.get("setup", "")
    archive_script = "" if invalid_scripts else scripts.get("archive", "")

    policy_raw = str(parsed.get("setupAgentStartupPolicy") or "manual").strip()
    startup_policy = policy_raw if policy_raw in _STARTUP_POLICIES else "manual"

    wt_section = parsed.get("worktree") if isinstance(parsed.get("worktree"), Mapping) else {}
    raw_shared = wt_section.get("sharedDirectories") if isinstance(wt_section, Mapping) else []
    shared_dirs: list[str] = []
    if isinstance(raw_shared, Sequence) and not isinstance(raw_shared, (str, bytes)):
        for item in raw_shared[:_MAX_SHARED_DIRS]:
            valid = _validate_relative_dir(item)
            if valid is None:
                warnings.append("已跳过不安全的 sharedDirectories 项")
                continue
            if valid not in shared_dirs:
                shared_dirs.append(valid)

    default_tabs = _parse_tabs(parsed.get("defaultTabs"))

    try:
        included = tuple(_selected_includes(top)) if scan_includes else ()
    except (OSError, ValueError, subprocess.SubprocessError):
        warnings.append("未能读取 .worktreeinclude")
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
        invalid_scripts=invalid_scripts,
    )


def apply_safe_worktree_bootstrap(
    repo_root: str | Path,
    worktree_path: str | Path,
    *,
    included_files: Sequence[str] = (),
) -> dict[str, Any]:
    """Only report files actually copied at checkout, independent of subsequent rule changes."""
    spec = inspect_repo_bootstrap(repo_root, scan_includes=False)
    top, wt = Path(spec.repo_root), Path(worktree_path)
    if not wt.is_dir():
        raise WorkbenchError(f"工作树目录不存在：{wt}")
    if not _plain(wt.lstat(), stat.S_IFDIR):
        raise WorkbenchSecurityError("工作树目录不能是链接")

    linked: list[str] = []
    skipped: list[str] = []
    for rel in spec.shared_directories:
        try:
            with _entry(top, rel) as (leaf, parent):
                if not _plain(os.stat(leaf, dir_fd=parent, follow_symlinks=False), stat.S_IFDIR):
                    skipped.append(rel)
                    continue
            with _entry(wt, rel, create_parents=True) as (leaf, parent):
                os.symlink(top / rel, leaf, target_is_directory=True, dir_fd=parent)
            linked.append(rel)
        except OSError:
            skipped.append(rel)

    return {
        "configFile": spec.config_file,
        "linkedSharedDirs": linked,
        "skippedSharedDirs": skipped,
        "includedFiles": list(included_files),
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


# Allow only paths, locale and desktop session variables from the sanitized child environment.
_IDE_ENV = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "TMP", "TEMP", "LANG", "LANGUAGE",
    "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR",
    "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_DATA_DIRS",
    "XDG_CACHE_HOME", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "APPDATA", "LOCALAPPDATA",
    "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "USERPROFILE", "USERNAME", "HOMEDRIVE", "HOMEPATH",
})


def launch_external_ide(ide_id: str, target_dir: str | Path) -> dict[str, Any]:
    """在白名单外部 IDE 中打开指定本地目录（shell=False，严格拒绝未知目标或不存在目录）。"""
    clean_id = str(ide_id or "").strip().lower()
    spec = _IDE_BY_ID.get(clean_id)
    if spec is None:
        raise WorkbenchSecurityError(f"不支持的外部 IDE 目标：{ide_id!r}")
    target = Path(target_dir).expanduser()
    if not target.is_dir():
        raise WorkbenchError(f"目标工作目录不存在：{target}")
    if not _plain(target.lstat(), stat.S_IFDIR):
        raise WorkbenchSecurityError("IDE 目标工作目录不能是链接")
    resolved = target.resolve()
    argv = _resolve_ide_argv(spec, str(resolved))
    if argv is None:
        raise WorkbenchError(f"本机未检测到 {spec.name}，请确认已安装并将其 CLI 加入 PATH")
    if not os.path.isabs(argv[0]):
        raise WorkbenchSecurityError("IDE 启动程序必须使用绝对路径")
    try:
        subprocess.Popen(
            argv,
            cwd=str(resolved),
            env={
                key: value
                for key, value in sandbox_policy.child_env().items()
                if key.upper() in _IDE_ENV or key.startswith("LC_")
            },
            shell=False,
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
