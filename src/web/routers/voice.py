"""小智（家里的语音音箱）接常驻助理：一个最小的 MCP 端点（streamable HTTP，只回 JSON）。

只给一个工具，为「对着音箱说一句」设计，回答要短、能直接念出来：

- ``today_brief``：现在有什么要我处理的。与早晚报、Desktop 决策中心同源（attention_items），不调模型。

查任务单（``dispatch_status``）和记任务提议（``propose_task``）随派活台账按 ADR-034 第 3 批删除（2026-12-05）。

边界（都不是随手定的）：
- **专用令牌** ``VORTOONE_VOICE_MCP_TOKEN``，不收主 API 令牌，主 API 令牌也进不来——音箱那台机器
  拿到的只是这个只读工具，不是整套 API（审批、终端、文件都不在里面）。不设令牌 = 端点不存在（404）。
- 只在常驻助理（通用范围）上开放。
"""
from __future__ import annotations

import os
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

router = APIRouter()

PATH = "/api/voice/mcp"
TOKEN_ENV = "VORTOONE_VOICE_MCP_TOKEN"
PROTOCOL_VERSION = "2025-03-26"

_TOOLS: List[Dict[str, Any]] = [
    {"name": "today_brief",
     "description": "查主人现在有什么要处理的事。用户问「今天有什么事」「有什么要我处理的」时用。",
     "inputSchema": {"type": "object", "properties": {}}},
]


def _authorized(request: Request) -> bool:
    from src.gateway.workspace_scope import GENERAL, current_workspace_scope
    from src.web.auth import ct_eq
    token = os.getenv(TOKEN_ENV, "").strip()
    if not token or current_workspace_scope() != GENERAL:
        return False
    header = request.headers.get("authorization", "")
    return header.startswith("Bearer ") and ct_eq(header[7:].strip(), token)


def _guard(request: Request) -> None:
    # 没开 / 不是常驻助理 / 令牌不对，一律 404：不告诉外人这里有个端点
    if not _authorized(request):
        raise HTTPException(404, "Not Found")


def today_brief(root: str, now: datetime) -> str:
    from src.scheduling.assistant_watch import report_material
    _turns, waiting = report_material(root, now)
    if not waiting:
        return "现在没有需要你处理的事。"
    return (f"有 {len(waiting)} 件等你处理：" + "；".join(str(item.get("title")) for item in waiting[:3])
            + ("，还有更多在手机上看" if len(waiting) > 3 else "") + "。")


async def _call_tool(name: str, args: Dict[str, Any]) -> tuple[str, bool]:
    root = os.getcwd()
    now = datetime.now().astimezone()
    if name == "today_brief":
        return today_brief(root, now), False
    return f"没有这个工具：{name}", True


async def _handle(message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """处理一条 JSON-RPC 消息；通知（没有 id）返回 None。"""
    method = message.get("method")
    msg_id = message.get("id")
    if msg_id is None:
        return None
    params = message.get("params") or {}
    if method == "initialize":
        result: Any = {"protocolVersion": PROTOCOL_VERSION,
                       "capabilities": {"tools": {"listChanged": False}},
                       "serverInfo": {"name": "vortocode-assistant", "version": "1"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": _TOOLS}
    elif method == "tools/call":
        try:
            text, is_error = await _call_tool(str(params.get("name") or ""), dict(params.get("arguments") or {}))
        except Exception as error:  # noqa: BLE001 —— 工具出错要念出来，不能让音箱卡住
            text, is_error = f"出错了：{type(error).__name__}", True
        result = {"content": [{"type": "text", "text": text}], "isError": is_error}
    else:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"不支持的方法：{method}"}}
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


@router.post(PATH)
async def voice_mcp(request: Request):
    _guard(request)
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32700, "message": "不是合法的 JSON"}}, status_code=400)
    if isinstance(body, list):
        replies = [reply for reply in [await _handle(item) for item in body if isinstance(item, dict)] if reply]
        return JSONResponse(replies) if replies else Response(status_code=202)
    if not isinstance(body, dict):
        return JSONResponse({"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32600, "message": "请求格式不对"}}, status_code=400)
    reply = await _handle(body)
    return JSONResponse(reply) if reply else Response(status_code=202)


@router.get(PATH)
async def voice_mcp_stream(request: Request):
    """不提供服务端推送流：按 MCP 规范回 405，客户端只用 POST。"""
    _guard(request)
    return Response(status_code=405, headers={"Allow": "POST"})
