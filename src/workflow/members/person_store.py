"""统一的按人存储与移出清理层（Framework Review 11.1）。

所有按成员隔离落盘的私人状态共用这里的路径规则、符号链接防逃逸检查、私密原子写入（0700 目录 /
0600 文件 + fsync + replace）以及统一清理入口，避免每个功能各自维护一套目录拼装与清理逻辑：

- ``<状态目录>/members/spaces/<成员 id>/``：成员私人助理个人空间（含其 ``.vortoone/phone_push.json``）
- ``<状态目录>/members/inbox/<成员 id>.json``：成员通知收件箱
- ``<状态目录>/members/inbox/<人>.mentions.json``：「@我」与私聊收件箱状态（支持 ``"owner"`` 与成员 id）
- ``<状态目录>/members/devices/<成员 id>/``：成员手机配对与推送令牌登记

只定位、读写和清理磁盘状态；成员在册判定与权限控制继续由 ``MemberRegistry`` 与内核负责。
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Iterable, Tuple

from src.utils.state_dir import ensure_state_gitignore, state_dir
from src.workflow.members.registry import is_member_id

OWNER_PERSON = "owner"


class PersonStoreError(ValueError):
    """按人存储的路径无效（非法 id、符号链接逃逸）或记录文件损坏。"""


def require_member_id(member_id: str) -> str:
    if not isinstance(member_id, str) or not is_member_id(member_id):
        raise PersonStoreError("不是有效的成员 id")
    return member_id


def require_person_key(person: str) -> str:
    """允许 ``"owner"`` 或合法成员 id（用于「@我」状态等主客共用文件布局）。"""
    if person == OWNER_PERSON:
        return OWNER_PERSON
    return require_member_id(person)


def members_root(root: str) -> Path:
    return state_dir(root) / "members"


def inbox_root(root: str) -> Path:
    return members_root(root) / "inbox"


def spaces_root(root: str) -> Path:
    return members_root(root) / "spaces"


def devices_root(root: str) -> Path:
    return members_root(root) / "devices"


def member_inbox_file(root: str, member_id: str) -> Path:
    return inbox_root(root) / f"{require_member_id(member_id)}.json"


def person_mentions_file(root: str, person: str) -> Path:
    return inbox_root(root) / f"{require_person_key(person)}.mentions.json"


def member_space_dir(root: str, member_id: str) -> Path:
    return spaces_root(root) / require_member_id(member_id)


def member_devices_dir(root: str, member_id: str) -> Path:
    return devices_root(root) / require_member_id(member_id)


def check_no_symlinks(paths: Iterable[Path], *, message: str = "按人存储路径无效") -> None:
    for item in paths:
        if item.is_symlink():
            raise PersonStoreError(message)


def ensure_private_dir(
    root: str,
    target: Path,
    *,
    ancestors: Tuple[Path, ...] = (),
    mode: int = 0o700,
    message: str = "按人存储路径无效",
) -> Path:
    """拒绝任意祖先或目标为符号链接，确保目标目录存在并限制在预期父目录内。"""
    check_no_symlinks((*ancestors, target), message=message)
    ensure_state_gitignore(root)
    for directory in (*ancestors, target):
        if directory.is_symlink():
            raise PersonStoreError(message)
        if not directory.exists():
            directory.mkdir(mode=mode, parents=True, exist_ok=True)
            if os.name != "nt":
                try:
                    os.chmod(directory, mode)
                except OSError:
                    pass
    if ancestors:
        parent = ancestors[-1]
        if target.resolve().parent != parent.resolve():
            raise PersonStoreError(message)
    return target


def read_private_json(
    path: Path,
    *,
    default: Any,
    ancestors: Tuple[Path, ...] = (),
    invalid_path_message: str = "存储路径无效",
    damaged_message: str = "存储记录损坏",
) -> Any:
    """安全读取按人 JSON 文件；拒绝路径链上任何符号链接，文件缺失返回 ``default``。"""
    check_no_symlinks((*ancestors, path), message=invalid_path_message)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default
    except (OSError, UnicodeError) as error:
        raise PersonStoreError(damaged_message) from error
    try:
        return json.loads(raw)
    except ValueError as error:
        raise PersonStoreError(damaged_message) from error


def write_private_json(
    root: str,
    path: Path,
    data: Any,
    *,
    prefix: str = ".person-",
    ancestors: Tuple[Path, ...] = (),
    ensure_ascii: bool = False,
    invalid_path_message: str = "存储路径无效",
) -> None:
    """原子私密写入按人 JSON（0700 目录 / 0600 文件 + fsync + replace），拒绝符号链接。"""
    check_no_symlinks((*ancestors, path), message=invalid_path_message)
    ensure_state_gitignore(root)
    parent = path.parent
    check_no_symlinks((parent,), message=invalid_path_message)
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt":
        for directory in (*ancestors, parent):
            if directory.exists() and not directory.is_symlink():
                try:
                    os.chmod(directory, 0o700)
                except OSError:
                    pass
    fd, name = tempfile.mkstemp(prefix=prefix, dir=parent)
    temporary = Path(name)
    try:
        if os.name != "nt":
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                pass
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(data, output, ensure_ascii=ensure_ascii)
            output.flush()
            os.fsync(output.fileno())
        if path.is_symlink():
            raise PersonStoreError(invalid_path_message)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def safe_unlink(path: Path) -> bool:
    """删除单个文件或符号链接本身（绝不跟随链接删除目标）。返回是否删到了东西。"""
    if path.is_symlink():
        path.unlink()
        return True
    if path.exists():
        path.unlink()
        return True
    return False


def safe_rmtree(directory: Path) -> bool:
    """安全删除目录或符号链接本身（不跟随符号链接）。返回是否删到了东西。"""
    if directory.is_symlink():
        directory.unlink()
        return True
    if not directory.exists():
        return False
    if os.name != "nt" and not shutil.rmtree.avoids_symlink_attacks:
        raise OSError("这台机器上删目录不能保证不跟随符号链接")
    shutil.rmtree(directory)
    return True


def _member_artifact_paths(root: str, member_id: str, *, include_devices: bool = True) -> Tuple[Tuple[Path, ...], Tuple[Path, ...]]:
    require_member_id(member_id)
    dirs: Tuple[Path, ...] = (
        (member_space_dir(root, member_id), member_devices_dir(root, member_id))
        if include_devices
        else (member_space_dir(root, member_id),)
    )
    files: Tuple[Path, ...] = (
        member_inbox_file(root, member_id),
        person_mentions_file(root, member_id),
    )
    return dirs, files


def has_member_artifacts(root: str, member_id: str, *, include_devices: bool = True) -> bool:
    """这个成员在磁盘上是否还留有任何按人存储文件或目录（不跟随符号链接）。"""
    dirs, files = _member_artifact_paths(root, member_id, include_devices=include_devices)
    return any(item.is_symlink() or item.exists() for item in (*dirs, *files))


def purge_member_artifacts(root: str, member_id: str, *, include_devices: bool = True) -> bool:
    """统一清理该成员的全部按人落盘数据（个人空间、收件箱、@我状态及手机登记）。返回是否删到了东西。"""
    dirs, files = _member_artifact_paths(root, member_id, include_devices=include_devices)
    removed = False
    for directory in dirs:
        if safe_rmtree(directory):
            removed = True
    for file_path in files:
        if safe_unlink(file_path):
            removed = True
    return removed


__all__ = [
    "OWNER_PERSON",
    "PersonStoreError",
    "check_no_symlinks",
    "devices_root",
    "ensure_private_dir",
    "has_member_artifacts",
    "inbox_root",
    "member_devices_dir",
    "member_inbox_file",
    "member_space_dir",
    "members_root",
    "person_mentions_file",
    "purge_member_artifacts",
    "read_private_json",
    "require_member_id",
    "require_person_key",
    "safe_rmtree",
    "safe_unlink",
    "spaces_root",
    "write_private_json",
]
