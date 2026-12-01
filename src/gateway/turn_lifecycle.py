"""跨入口（Desktop / IM / 手机）共用的回合前后处理底座（Framework Review 4.2 / 11.2）。

此前 Desktop（``web/routers/realtime.py``）与 IM（``im/bridge.py``）各自实现了一套
对话记录追加、回合摘要生成、记忆候选污点判定、落盘和后台任务保活逻辑。本模块将回合收尾与
辅助边界收口到 ``gateway/`` 单一实现，各入口只提供自己的会话句柄与落盘/输出回调：

- ``append_transcript_entry``：统一构造并裁剪对话记录条目（含单调 ``sequence`` 与 UTC 时间戳）；
- ``is_turn_tainted``：统一判定本轮回复是否读入过外部/不可信内容（保留回复时刻的 ``source_tainted`` 快照，
  不读跨回合变化的 ContextVar）；
- ``propose_turn_memories``：在通用助理范围下将本轮提炼出的「关于你」候选写入待确认清单；
- ``finalize_turn_digest``：统一执行「生成回合摘要 → 弹出 remember 候选 → 写入 reply['digest'] →
  存盘 → 提交记忆候选」五步闭环；
- ``schedule_background_task``：集中持有后台摘要任务的强引用，避免协程中途被垃圾回收。
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Sequence, Set, TypeVar

logger = logging.getLogger(__name__)

DEFAULT_MAX_TRANSCRIPT = 200
_UNTRUSTED_TOOL_PREFIXES = (
    "web_",
    "browser",
    "recall_memory",
    "search_conversations",
    "read_conversation_excerpt",
    "personal_goals",
    "schedule_list",
    "mcp",
)

_BACKGROUND_TASKS: Set["asyncio.Task[Any]"] = set()
T = TypeVar("T")


def schedule_background_task(coro: Awaitable[Any]) -> "asyncio.Task[Any]":
    """启动后台旁路任务并持有强引用直到结束，防止 asyncio 任务被垃圾回收中途取消。"""
    task: asyncio.Task[Any] = asyncio.create_task(coro)  # type: ignore[arg-type]
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return task


def append_transcript_entry(
    transcript: List[Dict[str, Any]],
    role: str,
    text: str,
    *,
    rid: str,
    source: str = "",
    max_items: Optional[int] = DEFAULT_MAX_TRANSCRIPT,
    include_sequence: bool = True,
) -> Dict[str, Any]:
    """往对话记录尾部追加一条规范格式的回合记录并按上限裁剪。"""
    entry: Dict[str, Any] = {
        "role": role,
        "text": str(text or ""),
        "rid": rid,
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if source:
        entry["source"] = source
    if include_sequence:
        from src.gateway.transcript_order import next_transcript_sequence
        entry["sequence"] = next_transcript_sequence(transcript)
    transcript.append(entry)
    if max_items is not None and max_items > 0 and len(transcript) > max_items:
        del transcript[:-max_items]
    return entry


def is_turn_tainted(
    transcript: Sequence[Dict[str, Any]],
    activities: Sequence[Dict[str, Any]],
    rid: str,
    *,
    force_tainted: bool = False,
) -> bool:
    """判定指定回合提炼的记忆候选是否应标为读过外部/不可信内容。

    依据该轮助手回复写盘时记录的 ``source_tainted`` 快照、入口来源标记（外部/IM 通道），
    以及该轮真实消费外部内容的工具调用；绝不读取可能已切到下一轮的 ContextVar。
    """
    if force_tainted:
        return True
    from src.gateway.turn_digest import turn_tool_names

    snapshots = [
        item.get("source_tainted")
        for item in transcript
        if item.get("rid") == rid and item.get("role") == "assistant"
    ]
    round_tainted = not snapshots or any(value is not False for value in snapshots)

    filtered_activities: List[Dict[str, Any]] = []
    for event in activities:
        if event.get("name") == "recall_memory" and (
            "result" not in event or event.get("source_untrusted") is False
        ):
            continue
        raw_args = event.get("args")
        args: Dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}
        if (
            event.get("name") == "recall_memory"
            and args.get("_automatic") is True
            and not str(event.get("result") or "").startswith("<vortocode_untrusted_memory>")
        ):
            continue  # 空结果或被拦截的自动召回未实际注入外部记忆
        filtered_activities.append(event)

    names = turn_tool_names(filtered_activities, rid, limit=50)
    external = any(item.get("rid") == rid and item.get("source") for item in transcript)
    return (
        round_tainted
        or external
        or any(name.startswith(_UNTRUSTED_TOOL_PREFIXES) for name in names)
    )


def propose_turn_memories(
    root: str,
    candidates: Optional[Iterable[str]],
    *,
    source: str = "assistant",
    transcript: Sequence[Dict[str, Any]] = (),
    activities: Sequence[Dict[str, Any]] = (),
    rid: str = "",
    force_tainted: bool = False,
    workspace_scope: Optional[str] = None,
) -> int:
    """常驻助理（通用范围）：把本轮提炼出的「关于你」候选写入待确认清单。

    返回尝试提交的候选条数；非通用范围或写入异常时静默跳过，绝不拖垮主对话。
    """
    items = [c for c in (candidates or ()) if isinstance(c, str) and c.strip()]
    if not items:
        return 0
    from src.gateway.workspace_scope import GENERAL, current_workspace_scope

    scope = workspace_scope if workspace_scope is not None else current_workspace_scope()
    if scope != GENERAL:
        return 0
    from src.memory.assistant_profile import propose_memories

    tainted = is_turn_tainted(transcript, activities, rid, force_tainted=force_tainted)
    try:
        propose_memories(root or os.getcwd(), items, source=source, tainted=tainted)
    except Exception as error:  # noqa: BLE001 —— 记忆候选是旁路
        logger.warning("记忆候选写入失败：%s", error)
        return 0
    return len(items)


async def finalize_turn_digest(
    *,
    root: str,
    client: Any,
    request_text: str,
    reply_entry: Dict[str, Any],
    persist: Callable[[], None],
    source: str = "assistant",
    transcript: Sequence[Dict[str, Any]] = (),
    activities: Sequence[Dict[str, Any]] = (),
    rid: str = "",
    force_tainted: bool = False,
    workspace_scope: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """统一执行回合后摘要生成、记忆候选拆出、存盘与候选提交。

    - 若 ``reply_entry`` 已有 ``digest`` 或全局关闭摘要，直接返回 ``None``；
    - 任何异常均记录日志并吞掉，确保旁路任务绝不影响主对话。
    """
    from src.gateway.turn_digest import digest_enabled, generate_digest, turn_tools

    if reply_entry.get("digest") or not digest_enabled():
        return None

    tools = turn_tools(list(activities), rid) if rid and activities else ()
    try:
        digest = await generate_digest(client, request_text, str(reply_entry.get("text") or ""), tools)
    except Exception as error:  # noqa: BLE001 —— 摘要是旁路，绝不影响会话
        logger.warning("回合摘要任务异常：%s", error)
        return None

    candidates = digest.pop("remember", None)
    reply_entry["digest"] = digest
    persist()
    propose_turn_memories(
        root,
        candidates,
        source=source,
        transcript=transcript,
        activities=activities,
        rid=rid,
        force_tainted=force_tainted,
        workspace_scope=workspace_scope,
    )
    return digest


async def run_managed_turn(
    *,
    execute: Callable[[], Awaitable[T]],
    on_success: Optional[Callable[[T], Awaitable[None] | None]] = None,
    on_cancel: Optional[Callable[[], Awaitable[None] | None]] = None,
    on_error: Optional[Callable[[Exception], Awaitable[None] | None]] = None,
    on_finally: Optional[Callable[[], Awaitable[None] | None]] = None,
) -> T:
    """统一的回合执行信封：规范 success / cancel / error 与收尾持久化顺序。"""
    import inspect

    async def _call(fn: Optional[Callable[..., Any]], *args: Any) -> None:
        if fn is None:
            return
        res = fn(*args)
        if inspect.isawaitable(res):
            await res

    try:
        result = await execute()
        await _call(on_success, result)
        return result
    except asyncio.CancelledError:
        await _call(on_cancel)
        raise
    except Exception as error:  # noqa: BLE001
        await _call(on_error, error)
        raise
    finally:
        await _call(on_finally)
