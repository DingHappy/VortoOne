"""主人终端（手机 App）的写操作：批 / 拒 Codex 动作（ADR-012；随手记、撤销、推进目标与下发任务单已按 ADR-034 删除）。

都是确定性操作，不运行模型。**在常驻助理进程里执行**：手机网关只核对会话与设备签名，然后经本机
专用接口（routers/app_relay.py 的 ``/api/assistant/app-relay/op``）转过来——网关的 systemd 沙箱只能
写设备授权目录，写不了 Codex 动作（2026-11-02 发现：之前这些在网关里直接写，
线上会因只读文件系统失败）。没配转发时（本机开发、测试）网关就地执行同一份代码。

每个操作返回 ``(HTTP 状态码, JSON)``；参数在这里校验，两条路径一致。
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, Tuple

Result = Tuple[int, Dict[str, Any]]

# 批 Codex 动作要批准钥匙（Face ID）；拒绝用日常钥匙。网关按这张表决定验哪把钥匙。
APPROVAL_OPS = {"decide_codex"}


def needs_approval_key(op: str, args: Dict[str, Any]) -> bool:
    return op in APPROVAL_OPS and args.get("approve") is True


def decide_codex(root: str, args: Dict[str, Any]) -> Result:
    """批 / 拒 Codex 动作。批准时签进去的摘要必须是这条动作此刻的样子。"""
    from src.gateway import mobile_signing as signing
    from src.scheduling import codex_watch

    action_id, approve, digest = args.get("action_id"), args.get("approve"), args.get("action_digest")
    if not isinstance(action_id, str) or not re.fullmatch(r"cdx-[0-9a-f]{10}", action_id) or type(approve) is not bool:
        return 400, {"detail": "请求无效"}
    current = next((item for item in codex_watch.load_actions(root) if item.get("id") == action_id), None)
    if current is None:
        return 404, {"detail": "没有这条动作"}
    try:
        if approve and signing.action_digest(current) != digest:
            raise codex_watch.CodexActionError("这条动作已经变了，请刷新后重新核对")
        action = codex_watch.decide_action(root, action_id, approve, origin="app", decision_source="user")
    except codex_watch.CodexActionError as error:
        return 409, {"detail": str(error)[:200]}
    return 200, {"id": action["id"], "status": action["status"],
                 "status_text": codex_watch.ACTION_STATUS_TEXT.get(action["status"], action["status"])}


_SYNC = {"decide_codex": decide_codex}


async def run(root: str, op: str, args: Dict[str, Any]) -> Result:
    """按名字执行一个操作（转发接口与网关就地执行共用）。不认识的操作一律 404。"""
    import asyncio

    if not isinstance(args, dict):
        return 400, {"detail": "请求无效"}
    if op in _SYNC:
        return await asyncio.to_thread(_SYNC[op], root, args)
    return 404, {"detail": "没有这个操作"}


def default_root() -> str:
    return os.getcwd()
