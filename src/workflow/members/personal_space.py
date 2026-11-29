"""成员的个人空间放在哪（ADR-032 第 4 条）。

每个成员一份：``<家的状态目录>/members/spaces/<成员 id>/``。成员的私人助理把这里当作自己的根目录，
记忆、事项、目标、聊天存盘都落在它自己的 ``.vortoone`` 下面，和所有者的、别的成员的互不相通。

- 只按登记处的成员 id 定位，不按名字或目录名猜；不认符号链接。
- 「对其他人不可见」指在产品里：管理这台机器的人能直接读磁盘，界面要如实说明（第一期不加密）。
- 成员被移出空间后这份资料的删除时机另行确认（参照成员自注销的 7 天规则），这里不提供删除。
"""
from __future__ import annotations

from pathlib import Path

from src.utils.state_dir import state_dir
from src.workflow.members.registry import is_member_id


class SpaceUnavailable(ValueError):
    """个人空间的目录不能用（不是成员 id、路径被换成了符号链接）。"""


def space_root(home: str, member_id: str) -> str:
    """这个成员的个人空间根目录；不存在就建好。"""
    if not is_member_id(member_id):
        raise SpaceUnavailable("不是成员 id")
    spaces = state_dir(home) / "members" / "spaces"
    for part in (state_dir(home) / "members", spaces):
        if part.is_symlink():
            raise SpaceUnavailable("个人空间路径无效")
    root = spaces / member_id
    if root.is_symlink():
        raise SpaceUnavailable("个人空间路径无效")
    root.mkdir(parents=True, exist_ok=True)
    if Path(root).resolve().parent != spaces.resolve():
        raise SpaceUnavailable("个人空间路径无效")
    return str(root)
