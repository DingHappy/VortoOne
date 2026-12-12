"""做到一半的改动（检查点），供下一位接着做（ADR-038 第 4 节第 6 条：上下文归团队，不归 harness）。

开发 agent 在一次性项目副本里改代码，额度用完时副本会被清掉。清掉之前把副本里相对起点的改动存成
一个 diff，按频道、项目和原始工作请求隔离。下一次接手同一项工作的开发 agent
（同一个席位等到额度恢复，或者同角色换上来的另一个席位）在新副本上先把它放回去，再接着改。
交付成功（改动落到交付分支上）后清掉。

只存 diff 文本，不存副本本身；路径由键的摘要决定，键里的内容不进文件名。属于安全核心之外的工具层，
不导入 workflow / web。
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

MAX_BYTES = 4 * 1024 * 1024        # 超过的不存：太大的半成品恢复起来也多半对不上


def topic_key(channel_id: str, thread: str) -> str:
    """Legacy key. An old unscoped diff cannot safely be assigned to a new request."""
    return f"topic:{channel_id}:{thread}"


def work_key(channel_id: str, project: str, request: str, base: str = "", *, spec: str = "") -> str:
    """Shared across seat changes for this request, never across projects or different base versions."""
    return "work:" + "\0".join((channel_id, project, request, base, spec))


def _path(root: str, key: str) -> Path:
    from src.utils.state_dir import state_dir
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
    return state_dir(root) / "checkpoints" / f"{digest}.diff"


def save(root: str, key: str, diff: str) -> bool:
    """存下改动；没有改动就清掉旧的。返回是否存了。"""
    path = _path(root, key)
    data = (diff or "").encode("utf-8")
    if not data.strip() or len(data) > MAX_BYTES:
        path.unlink(missing_ok=True)
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    os.replace(tmp, path)
    return True


def load(root: str, key: str) -> str:
    path = _path(root, key)
    if path.is_symlink() or not path.is_file():
        return ""
    return path.read_text(encoding="utf-8")


def clear(root: str, key: str) -> None:
    _path(root, key).unlink(missing_ok=True)
