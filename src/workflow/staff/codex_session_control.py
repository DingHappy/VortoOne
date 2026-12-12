"""Local write arbitration for owner-private, managed Codex sessions."""
from __future__ import annotations

import asyncio
import inspect
import json
import sqlite3
import threading
import time
import uuid
import weakref
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from src.agents.codex_app_server import CodexAppServer, CodexAppServerError
from src.workflow.staff.codex_session_state import (
    _QUEUE_LIMIT,
    _check_control_id,
    _command_data,
    _database,
    _insert,
    _lookup,
    _positive,
    _process_may_be_alive,
    _put,
    _read,
    _receipt,
    _signature,
    _update,
    ControlError as ControlError,
    check_archivable as check_archivable,
    enabled as enabled,
    initialize as initialize,
    is_managed as is_managed,
)
from src.workflow.staff.personal_codex_sessions import PersonalCodexSession

_TERMINAL = {"completed", "failed", "interrupted"}
_UNCERTAIN = {"opening", "sending", "running", "waiting", "stopping", "collecting", "reconciling"}
_REPLAY_LIMIT = 500
_VISIBLE = frozenset({
    "thread/status/changed", "turn/started", "turn/plan/updated", "turn/completed", "turn/diff/updated",
    "item/started", "item/agentMessage/delta", "item/commandExecution/outputDelta", "item/completed",
    "serverRequest/resolved", "serverRequest/denied", "item/plan/delta",
})


@dataclass(frozen=True)
class SessionRunConfig:
    cwd: Path | None = None
    write: bool = False
    model: str = ""
    effort: str = ""
    instructions: str = ""
    verify: Callable | None = None
    before_start: Callable | None = None
    initial_context: str = ""
    collect: Callable | None = None
    prepare: Callable | None = None
    finish: Callable | None = None
    input_context: Callable | None = None
    recover_task: Callable | None = None
    wait_staff_admission_release: bool = False
    timeout: int = 600
    open_native: Callable | None = None
    native_namespace: str = ""
    resolve_model: Callable | None = None


@dataclass
class _Turn:
    command_id: str
    task_id: str
    config: SessionRunConfig
    authorize: Callable[[], None]
    result: asyncio.Future
    turn_id: str = ""
    final_text: str = ""
    watch: asyncio.Task | None = None
    direct: bool = False
    steers: list[str] | None = None


async def _invoke(callback: Callable | None, *args: Any) -> Any:
    if callback is None:
        return None
    result = callback(*args)
    return await result if inspect.isawaitable(result) else result


def _protocol_error(error: CodexAppServerError) -> ControlError:
    code = error.code
    if code in {"turn_finished", "turn_ended", "turn_mismatch", "no_active_turn"}:
        return ControlError("turn_ended", "这一轮已结束，可作为下一条发送")
    if code == "session_busy":
        return ControlError(code, "该 Codex 会话已有执行者")
    if code == "session_lost":
        return ControlError(code, "无法恢复这条 Codex 会话")
    if code == "request_expired":
        return ControlError(code, "此 Codex 请求已经处理或过期")
    if error.uncertain:
        return ControlError(code, "Codex 未确认操作结果，会话已暂停")
    descriptions = {
        "missing": "这台 Mac 尚未安装受支持的 Codex CLI",
        "signed_out": "请在本机 Codex 中检查 ChatGPT 登录",
        "account_changed": "本机 Codex 登录与这条会话的原账号不同，请切回原账号或新建会话",
        "unsupported": "本机 Codex CLI 版本或协议无法通过核对",
        "isolation_failed": "本机 Codex 未通过隔离检查",
        "rate_limited": "Codex 的 ChatGPT 用量已达限制",
        "offline": "本机 Codex 连接已断开",
        "invalid_request": "Codex 操作的参数无效",
    }
    return ControlError(code, descriptions.get(code, "本机 Codex 无法接受此操作"), 503)


def _strip_thread(value: Any, thread_id: str | None = None) -> Any:
    if isinstance(value, dict):
        return {key: _strip_thread(item, thread_id) for key, item in value.items()
                if key not in {"threadId", "thread", "cwd", "requestId"}}
    if isinstance(value, list):
        return [_strip_thread(item, thread_id) for item in value
                if not isinstance(item, dict) or item.get("type") != "userMessage"]
    if isinstance(value, str) and thread_id and thread_id in value:
        return value.replace(thread_id, "[Codex]")
    return value


_CONTROLS: weakref.WeakValueDictionary[Path, SessionControl] = weakref.WeakValueDictionary()
_LIVE: set[SessionControl] = set()
_CONTROLS_LOCK = threading.Lock()


def control(session: PersonalCodexSession) -> SessionControl:
    key = session.directory.resolve()
    with _CONTROLS_LOCK:
        current = _CONTROLS.get(key)
        if current is None:
            current = SessionControl(session)
            _CONTROLS[key] = current
        return current


def summary(session: PersonalCodexSession) -> dict:
    """Project persisted runtime facts for owner-only directory rows."""
    try:
        with _database(session) as db:
            state = _read(db)
        with _CONTROLS_LOCK:
            current = _CONTROLS.get(session.directory.resolve())
        native = current._native if current is not None else None
        status = state["status"]
        owns_process = native is not None and native.alive and native.instance_id == state["instanceId"]
        if status in {"opening", "sending", "collecting", "reconciling"} or (
                not owns_process and (status in _UNCERTAIN or _process_may_be_alive(state["pid"]))):
            status = "reconciling"
        elif not enabled() and status == "idle":
            status = "offline"
        return {"running": status in {"running", "waiting", "stopping"}, "runtimeStatus": status}
    except (ControlError, sqlite3.Error, OSError, KeyError):
        return {"running": False, "runtimeStatus": "reconciling"}


class SessionControl:
    def __init__(self, session: PersonalCodexSession):
        self.session = session
        self._lock = asyncio.Lock()
        self._native: CodexAppServer | None = None
        self._thread: str | None = None
        self._lease = None
        self._turn: _Turn | None = None
        self._staff_completion: str | None = None
        self._requests: dict[str, tuple[str | int, dict]] = {}
        self._generation: str | None = None
        self._configuration: tuple[Path, bool, str, str] | None = None
        self._messages: asyncio.Queue | None = None
        self._reader: asyncio.Task | None = None
        self._idle: asyncio.Task | None = None
        self._external_guard: asyncio.Task | None = None
        self._draining: asyncio.Task | None = None
        self._queue_context: dict[str, tuple[Callable, SessionRunConfig]] = {}
        self._release_context: tuple[Callable, SessionRunConfig] | None = None
        self._takeovers: dict[int, int] = {}

    def epoch(self) -> int:
        with _database(self.session) as db:
            return _read(db)["controlEpoch"]

    def agent_epoch(self, expected: int | None = None) -> int:
        """Admit an owner-authorized Alex task against the current control version."""
        self._require(None)
        with _database(self.session) as db:
            state = _read(db)
        epoch = state["controlEpoch"]
        if expected is not None and (not _positive(expected) or expected != epoch):
            raise ControlError("control_conflict", "会话控制已变化，请刷新后重新确认")
        if not state["allowAgent"] or state["controller"] != "agent":
            raise ControlError("control_conflict", "会话由本人控制，请先确认交还 Alex")
        if state["status"] == "reconciling" or (self._lease is None and (
                state["status"] in _UNCERTAIN or _process_may_be_alive(state["pid"]))):
            raise ControlError("reconciling", "上次执行尚待核对")
        return epoch

    def needs_initial_context(self) -> bool:
        with _database(self.session) as db:
            return not _read(db).get("hasStartedTurn", False)

    def _runtime_state(self) -> dict:
        with _database(self.session) as db:
            state = _read(db)
            if self._lease is None and (state["status"] in _UNCERTAIN or _process_may_be_alive(state["pid"])):
                state.update(status="reconciling", reason="上次执行尚待核对")
            elif not enabled() and state["status"] in {"idle", "offline"}:
                state.update(status="offline", reason="此工作区的 Codex 实时控制未启用")
            queue = []
            for cid in state["queue"]:
                data = _lookup(db, cid)
                if data is None:
                    continue
                entry = json.loads(data["data"])
                allowed = ("commandId", "input", "attachmentIds", "model", "effort", "status", "source")
                queue.append({key: entry[key] for key in allowed if key in entry})
        status = state["status"]
        if self._staff_completion is not None and status == "idle":
            status = "reconciling"
            state["reason"] = "正在结束 Alex 的本轮任务"
        if status in {"opening", "sending", "collecting"}:
            status = "reconciling"
        external = state.get("external", False)
        connected = external and self._external_connected(state)
        if external and not connected and status == "idle":
            status = "offline"
        operations = enabled() and not self.session.archived() and status != "reconciling" and (not external or connected)
        queue_paused = (status == "reconciling" or state["queuePaused"]
                        or (bool(queue) and queue[0]["commandId"] not in self._queue_context))
        pending = state["pendingRelease"]
        return {
            **{key: state[key] for key in ("controller", "hold", "controlEpoch", "instanceId", "turnId",
                                          "queueVersion", "reason", "lastSeq", "lastSyncAt")},
            "status": status, "queuePaused": queue_paused, "pendingRelease": pending is not None,
            "releaseCommandIds": pending["commandIds"] if pending else [],
            "managed": True, "currentTurnId": state["turnId"], "queue": queue,
            **({"externalAttached": connected} if external else {}),
            "requests": [view for _, view in self._requests.values()],
            "capabilities": {
                "send": operations, "queue": operations, "takeover": operations,
                "steer": operations and status == "running", "interrupt": operations and status in {"running", "waiting"},
                "release": operations and state["allowAgent"], "userInput": operations,
            },
        }

    async def runtime(self) -> dict:
        async with self._lock:
            if not is_managed(self.session):
                return {
                    "managed": False, "status": "offline", "turnId": None, "currentTurnId": None,
                    "controlEpoch": 0, "capabilities": {}, "queueVersion": 0, "queue": [],
                    "requests": [], "lastSeq": 0, "reason": "此会话使用原版 Codex",
                }
            return self._runtime_state()

    async def events(self, after: int = 0) -> dict:
        if not _positive(after):
            raise ControlError("invalid", "Codex 事件序号无效", 422)
        with _database(self.session) as db:
            latest = _read(db)["lastSeq"]
            reset = after > latest or latest - after > _REPLAY_LIMIT
            rows = [] if reset else db.execute("SELECT data FROM event WHERE seq > ? AND seq <= ? ORDER BY seq LIMIT ?",
                                               (after, latest, _REPLAY_LIMIT)).fetchall()
            return {"events": [json.loads(row["data"]) for row in rows], "lastSeq": latest, "reset": reset}

    async def history(self, cursor: int | str | None = None) -> dict:
        if isinstance(cursor, str) and cursor.isascii() and cursor.isdigit() and len(cursor) <= 16:
            cursor = int(cursor)
        if cursor is not None and not _positive(cursor):
            raise ControlError("invalid", "Codex 历史游标无效", 422)
        with _database(self.session) as db:
            state = _read(db)
            before = state["lastSeq"] + 1 if cursor is None else cursor
            rows = db.execute("SELECT seq,data FROM event WHERE seq < ? AND visible_history=1 "
                              "ORDER BY seq DESC LIMIT 41", (before,)).fetchall()
            items = {row["seq"]: json.loads(row["data"]) for row in rows[:40]}
            if cursor is None and state["turnId"]:
                active = db.execute("SELECT seq,data FROM event WHERE seq < ? AND visible_history=0 "
                                    "AND json_extract(data, '$.turnId')=? ORDER BY seq DESC LIMIT 60",
                                    (before, state["turnId"])).fetchall()
                items.update({row["seq"]: json.loads(row["data"]) for row in active})
            return {"items": [items[key] for key in sorted(items)],
                    "nextCursor": rows[39]["seq"] if len(rows) > 40 else None,
                    "incomplete": state.get("historyIncomplete", False) or state["status"] == "reconciling" or
                    (self._lease is None and state["status"] in _UNCERTAIN)}

    async def receipt(self, command_id: str) -> dict:
        if not _check_control_id(command_id):
            raise ControlError("invalid", "Codex 操作标识无效", 422)
        with _database(self.session) as db:
            row = _lookup(db, command_id)
            if row is None:
                raise ControlError("unknown_command", "没有这个 Codex 操作", 404)
            data = json.loads(row["data"])
            if self._lease is None and data["status"] in {"sending", "accepted"}:
                state = _read(db)
                if state.get("externalOperation") == command_id:
                    data.update(status="unknown", code="reconciling", state="unknown")
                elif state["status"] in _UNCERTAIN:
                    data.update(status="unknown", code="reconciling")
            return _receipt(data)

    def _require(self, authorize: Callable | None, config: SessionRunConfig | None = None, *,
                 allow_disabled: bool = False) -> None:
        if not enabled() and not allow_disabled:
            raise ControlError("unavailable", "此工作区的 Codex 实时控制未启用", 503)
        if not is_managed(self.session) or self.session.archived():
            raise ControlError("session_archived", "该 Codex 会话当前无法写入")
        if authorize is not None:
            try:
                authorize()
            except ControlError as error:
                if not allow_disabled or error.code != "runtime_disabled":
                    raise
        if config is not None and config.verify is not None:
            config.verify()

    def _reserve(self) -> bool:
        if self._lease is not None:
            return False
        lease = self.session.reserve()
        try:
            lease.__enter__()
        except ValueError as error:
            raise ControlError("session_busy", str(error)) from error
        self._lease = lease
        _LIVE.add(self)
        return True

    def _drop_lease(self) -> None:
        lease, self._lease = self._lease, None
        if lease is not None:
            lease.__exit__(None, None, None)
        _LIVE.discard(self)

    def _fence(self, command: dict, state: dict) -> None:
        if "expectedQueueVersion" in command and state["queueVersion"] != command["expectedQueueVersion"]:
            raise ControlError("queue_conflict", "队列已变化，请刷新后重试")
        if state["status"] == "reconciling":
            raise ControlError("reconciling", "上次执行尚待核对")
        if self._native is None and (state["status"] in _UNCERTAIN or _process_may_be_alive(state["pid"])):
            raise ControlError("reconciling", "上次执行尚待核对")
        if state.get("external") and not self._external_connected(state):
            raise ControlError("external_offline", "请先确认在这里继续原会话")
        if "expectedTurnId" in command and (
                self._turn is None or self._turn.turn_id != command["expectedTurnId"]
                or state["status"] not in {"running", "waiting"}):
            raise ControlError("turn_ended", "这一轮已结束，可作为下一条发送")
        if state["controlEpoch"] != command["expectedControlEpoch"] and command["action"] != "interrupt":
            raise ControlError("control_conflict", "会话控制已变化，请刷新后重试")

    @staticmethod
    def _claim(state: dict, hold: str) -> None:
        if state["controller"] != "human" or (hold == "manual" and state["hold"] != hold):
            state.update(controller="human", hold=hold, controlEpoch=state["controlEpoch"] + 1,
                         pendingRelease=None)

    @staticmethod
    def _switch_back(state: dict) -> None:
        state.update(controller="agent", hold=None, controlEpoch=state["controlEpoch"] + 1,
                     pendingRelease=None)

    async def command(self, payload: dict, *, authorize: Callable, config: SessionRunConfig | None = None) -> dict:
        command = _command_data(payload)
        action, cid = command["action"], command["commandId"]
        config = config or SessionRunConfig()
        verify_config = config if action != "interrupt" else None
        with self._prioritize_takeover(command, authorize):
            async with self._lock:
                self._require(authorize, verify_config)
                with _database(self.session) as db:
                    original = _lookup(db, cid)
                    if original is not None:
                        if original["signature"] != _signature(command):
                            raise ControlError("idempotency_conflict", "这个操作标识已用于不同内容")
                        data = json.loads(original["data"])
                        if self._lease is None and _read(db)["status"] in _UNCERTAIN and data["status"] in {"sending", "accepted"}:
                            data.update(status="unknown", code="reconciling")
                        return _receipt(data)
                transient_lease = self._reserve()
                try:
                    with _database(self.session) as db:
                        state = _read(db)
                        self._fence(command, state)
                    if action in {"send", "steer", "enqueue", "edit"}:
                        native_input = await self._input(command, config)
                        self._require(authorize, config)
                    else:
                        native_input = []
                    if action == "send":
                        if state["status"] not in {"idle", "offline"} or state["queue"] or self._staff_completion:
                            raise ControlError("session_busy", "Codex 正在运行或已有队列，请调整队列")
                        with _database(self.session) as db:
                            state = _read(db)
                            self._claim(state, "turn")
                            state.update(queuePaused=False, queueVersion=state["queueVersion"] + 1)
                            state["queue"].append(cid)
                            receipt = _insert(db, command, "queued")
                            _put(db, state)
                        await self._start(receipt, native_input, config, authorize)
                    elif action in {"steer", "interrupt", "answer"}:
                        await self._current_command(command, state, native_input, config, authorize)
                    else:
                        self._state_command(command, state, authorize, config)
                    self._schedule_queue()
                    with _database(self.session) as db:
                        saved = _lookup(db, cid)
                        return _receipt(json.loads(saved["data"]))
                except sqlite3.Error as error:
                    if self._turn is not None:
                        await self._mark_uncertain("state_unavailable")
                    raise ControlError("state_unavailable", "会话记录当前不可用，实时操作已暂停", 503) from error
                finally:
                    if transient_lease and self._native is None:
                        self._drop_lease()

    @contextmanager
    def _prioritize_takeover(self, command: dict, authorize: Callable) -> Iterator[None]:
        # The request can reach this point while the writer awaits process startup,
        # a checkout, or the transport lock. An admitted takeover fences the old
        # epoch at the actual stdin write, before it can enter Codex's queue.
        if command["action"] != "takeover":
            yield
            return
        self._require(authorize)
        epoch = command["expectedControlEpoch"]
        self._takeovers[epoch] = self._takeovers.get(epoch, 0) + 1
        try:
            yield
        finally:
            self._takeovers[epoch] -= 1
            if not self._takeovers[epoch]:
                del self._takeovers[epoch]

    def _agent_fence(self, expected_epoch: int) -> None:
        if self._takeovers.get(expected_epoch):
            raise ControlError("control_conflict", "本人正在接管此 Codex 会话")
        with _database(self.session) as db:
            state = _read(db)
            if state["controller"] != "agent" or state["controlEpoch"] != expected_epoch:
                raise ControlError("control_conflict", "会话控制已变化，请重新确认任务")

    async def _input(self, command: dict, config: SessionRunConfig) -> list[dict]:
        result = list(command.get("input", []))
        if command.get("attachmentIds"):
            if config.input_context is None:
                raise ControlError("invalid", "这条会话暂不能读取附件", 422)
            text = await _invoke(config.input_context, command["attachmentIds"])
            if text:
                if not isinstance(text, str) or len(text) > 250_000:
                    raise ControlError("invalid", "Codex 附件内容过长", 422)
                result.extend({"type": "text", "text": text[offset:offset + 50_000]}
                              for offset in range(0, len(text), 50_000))
        return result

    def _state_command(self, command: dict, state: dict, authorize: Callable, config: SessionRunConfig) -> None:
        action, cid = command["action"], command["commandId"]
        target = command.get("targetCommandId")
        queue = state["queue"]
        with _database(self.session) as db:
            if target and target not in queue:
                raise ControlError("queue_conflict", "该队列项已处理")
            if action == "takeover":
                if state["controller"] == "agent" and queue:
                    for queued in queue:
                        _update(db, queued, releaseConfirmed=False)
                    state.update(queuePaused=True, queueVersion=state["queueVersion"] + 1)
                if state["pendingRelease"]:
                    state.update(pendingRelease=None, controlEpoch=state["controlEpoch"] + 1)
                    self._release_context = None
                self._claim(state, "manual")
            elif action == "release":
                self._release_context = (authorize, config)
                self._prepare_release(command, state, db)
            elif action == "enqueue":
                if len(queue) >= _QUEUE_LIMIT:
                    raise ControlError("queue_full", "Codex 队列已经满了")
                self._claim(state, "turn")
                queue.append(cid)
                state["queueVersion"] += 1
                self._queue_context[cid] = (authorize, config)
            elif action == "edit":
                changes = {field: command.get(field, default) for field, default in
                           (("input", []), ("attachmentIds", []), ("model", ""), ("effort", ""))}
                _update(db, target, **changes, releaseConfirmed=False)
                state["queueVersion"] += 1
                self._queue_context[target] = (authorize, config)
            elif action == "move":
                if command["position"] >= len(queue):
                    raise ControlError("queue_conflict", "目标队列位置已变化")
                queue.remove(target)
                queue.insert(command["position"], target)
                state["queueVersion"] += 1
            elif action == "remove":
                queue.remove(target)
                state["queueVersion"] += 1
                _update(db, target, status="removed")
                self._queue_context.pop(target, None)
            elif action == "pause":
                state["queuePaused"] = True
                state["queueVersion"] += 1
            elif action == "resumeQueue":
                state["queuePaused"] = False
                state["queueVersion"] += 1
                self._claim(state, "turn")
                for entry in queue:
                    _update(db, entry, releaseConfirmed=False)
                    self._queue_context[entry] = (authorize, config)
            _insert(db, command, "queued" if action == "enqueue" else "completed")
            _put(db, state)

    def _prepare_release(self, command: dict, state: dict, db: sqlite3.Connection) -> None:
        if not state["allowAgent"]:
            raise ControlError("forbidden", "这个私人会话没有授权 Alex", 403)
        if state["controller"] != "human":
            raise ControlError("control_conflict", "会话已由 Alex 操作")
        if self._requests:
            raise ControlError("pending_request", "请先处理当前轮请求")
        selected = command.get("continueCommandIds", [])
        if any(cid not in state["queue"] for cid in selected):
            raise ControlError("queue_conflict", "待交还的队列项已变化")
        state.update(queuePaused=True, queueVersion=state["queueVersion"] + 1,
                     pendingRelease={"commandIds": selected, "controlEpoch": state["controlEpoch"],
                                     "queueVersion": state["queueVersion"] + 1})
        if self._turn is None:
            self._finish_release(state, db)

    def _finish_release(self, state: dict, db: sqlite3.Connection) -> None:
        pending = state["pendingRelease"]
        if pending is None or pending["controlEpoch"] != state["controlEpoch"] or self._requests:
            return
        context, self._release_context = self._release_context, None
        if pending.get("queueVersion") != state["queueVersion"]:
            state.update(pendingRelease=None, reason="待继续的队列项已变化，请重新确认交还")
            return
        if context is None:
            state["pendingRelease"] = None
            return
        try:
            self._require(*context)
        except (ValueError, OSError):
            state.update(pendingRelease=None, reason="交还前的授权或工作范围已变化")
            return
        for cid in pending["commandIds"]:
            if cid in state["queue"]:
                _update(db, cid, releaseConfirmed=True, releaseEpoch=state["controlEpoch"] + 1)
                self._queue_context[cid] = context
        state["queuePaused"] = not pending["commandIds"]
        self._switch_back(state)

    async def _current_command(self, command: dict, state: dict, native_input: list[dict],
                               config: SessionRunConfig, authorize: Callable) -> None:
        active, native, thread = self._turn, self._native, self._thread
        assert active is not None and native is not None and thread is not None
        action, cid = command["action"], command["commandId"]
        target = command.get("targetCommandId")
        raw_request = None
        if action == "steer" and (self._requests or state["status"] != "running"):
            raise ControlError("pending_request", "请先处理当前轮请求")
        if action == "answer":
            request = self._requests.get(command["requestId"])
            if request is None or request[1]["turnId"] != active.turn_id:
                raise ControlError("request_expired", "此 Codex 请求已处理或已过期")
            raw_request, view = request
            questions = {question["id"]: question for question in view["questions"]}
            if set(command["answers"]) != set(questions):
                raise ControlError("invalid", "请回答这条请求中的每个问题", 422)
            for question_id, answers in command["answers"].items():
                question = questions[question_id]
                options = {x["label"] for x in question.get("options") or []}
                if not answers or (options and not question.get("isOther") and any(x not in options for x in answers)):
                    raise ControlError("invalid", "答复超出问题允许的选项", 422)

        with _database(self.session) as db:
            if target:
                if target not in state["queue"]:
                    raise ControlError("queue_conflict", "该队列项已处理")
                row = _lookup(db, target)
                if row is None:
                    raise ControlError("queue_conflict", "该队列项已处理")
                target_data = json.loads(row["data"])
            else:
                target_data = None
        if target_data is not None:
            native_input = await self._input(target_data, config)
        verify_config = config if action != "interrupt" else None
        self._require(authorize, verify_config)
        if action != "interrupt":
            self._require(active.authorize, active.config)

        with _database(self.session) as db:
            self._claim(state, "turn")
            if action == "interrupt":
                state.update(status="stopping", queuePaused=True, queueVersion=state["queueVersion"] + 1,
                             pendingRelease=None)
            if target:
                _update(db, target, status="sending")
                original_position = state["queue"].index(target)
                state["queue"].remove(target)
                state["queueVersion"] += 1
            if raw_request is not None:
                self._requests.pop(command["requestId"], None)
            _insert(db, command, "sending")
            _put(db, state)

        def fence() -> None:
            self._require(authorize, verify_config)
            if action != "interrupt":
                self._require(active.authorize, active.config)
            if self._turn is not active or self._native is not native:
                raise ControlError("turn_ended", "这一轮已结束，可作为下一条发送")

        try:
            if action == "steer":
                received = await native.steer(thread, active.turn_id, native_input, before_write=fence)
                if received != active.turn_id:
                    raise ControlError("turn_mismatch", "Codex 未确认原轮次")
            elif action == "interrupt":
                await native.interrupt(thread, active.turn_id, before_write=fence)
            else:
                await native.answer(raw_request, command["answers"], before_write=fence)
        except asyncio.CancelledError:
            if target is not None:
                with _database(self.session) as db:
                    _update(db, target, status="unknown", code="native_cancelled")
            await self._mark_uncertain("native_cancelled")
            raise
        except (CodexAppServerError, ControlError, ValueError) as error:
            uncertain = (isinstance(error, CodexAppServerError) and error.uncertain
                         or isinstance(error, ControlError) and error.code == "turn_mismatch")
            failure = _protocol_error(error) if isinstance(error, CodexAppServerError) else error
            code, message = _failure(failure)
            with _database(self.session) as db:
                updated = _read(db)
                _update(db, cid, status="unknown" if uncertain else "failed", code=code, message=message)
                if target:
                    if uncertain:
                        _update(db, target, status="unknown", code=code, message=message)
                    else:
                        _update(db, target, status="queued")
                        updated["queue"].insert(original_position, target)
                        updated["queueVersion"] += 1
                if action == "interrupt" and not uncertain:
                    updated["status"] = "waiting" if self._requests else "running"
                updated["queuePaused"] = True
                _put(db, updated)
            if uncertain:
                await self._mark_uncertain(code)
            if code == "turn_ended":
                raise ControlError(code, message)
            return

        with _database(self.session) as db:
            updated = _read(db)
            _update(db, cid, status="accepted", turnId=active.turn_id)
            if target:
                _update(db, target, status="accepted", turnId=active.turn_id)
                self._queue_context.pop(target, None)
            if action == "steer":
                self._remember_input(db, updated, target_data or command, active.turn_id, "steer")
            if action == "answer" and not self._requests:
                updated["status"] = "running"
            _put(db, updated)
        if active.steers is None:
            active.steers = []
        active.steers.extend([cid] if target is None else [cid, target])
        if action == "interrupt":
            self._watch_stop(active)

    def _remember_input(self, db: sqlite3.Connection, state: dict, command: dict, turn_id: str, action: str) -> None:
        parts = command.get("input", [])
        body = _strip_thread("\n".join(item["text"] for item in parts), self._thread)
        if body or command.get("attachmentIds"):
            _put(db, state, {"type": "input", "turnId": turn_id, "params": {
                "text": body, "attachments": len(command.get("attachmentIds", [])), "action": action,
            }}, history=True)

    async def _launch_native(self, cwd: Path, config: SessionRunConfig,
                             on_message: Callable, on_disconnect: Callable) -> CodexAppServer:
        if config.open_native is not None:
            return await config.open_native(cwd, on_message, on_disconnect)
        return await CodexAppServer.launch(cwd, runtime_dir=self.session.directory / "native", write=config.write,
                                           on_message=on_message, on_disconnect=on_disconnect)

    async def _open_native(self, config: SessionRunConfig, authorize: Callable, *, attach: bool = False) -> None:
        cwd = config.cwd if config.cwd is not None else self.session.chat_dir()
        cwd = Path(cwd).resolve(strict=True)
        desired = (cwd, config.write, config.instructions, config.native_namespace)
        if self._native is not None and self._native.alive and desired == self._configuration:
            return
        if config.native_namespace and not attach:
            raise ControlError("external_offline", "请重新确认在原线程继续")
        if self._native is not None:
            await self._close_native(release=False)
        self._reserve()
        native_thread = self.session.thread_id()
        with _database(self.session) as db:
            state = _read(db)
            state.update(status="opening", reason=None)
            _put(db, state)
        generation = uuid.uuid4().hex
        messages: asyncio.Queue = asyncio.Queue(maxsize=2048)

        def on_message(payload: dict | None) -> None:
            if not messages.full():
                messages.put_nowait(payload)
            else:
                while not messages.empty():
                    messages.get_nowait()
                messages.put_nowait(None)

        def on_disconnect() -> None:
            on_message(None)

        native = await self._launch_native(cwd, config, on_message, on_disconnect)
        self._native, self._configuration = native, desired
        self._generation, self._messages = generation, messages
        with _database(self.session) as db:
            state = _read(db)
            state.update(instanceId=native.instance_id, pid=native.pid)
            _put(db, state)

        def fence() -> None:
            self._require(authorize, config)

        self._thread = await native.start_thread(resume_id=native_thread, model=config.model,
                                                 developer_instructions=config.instructions, before_write=fence)
        if native_thread and self._thread != native_thread:
            raise ControlError("session_lost", "Codex 没有恢复原会话")
        self.session.remember(self._thread)
        self._reader = asyncio.create_task(self._consume(generation, messages))

    async def _start(self, command: dict, native_input: list[dict], config: SessionRunConfig,
                     authorize: Callable, *, existing_task: str = "") -> asyncio.Future:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        cid = command["commandId"]
        loop = asyncio.get_running_loop()
        active = _Turn(cid, existing_task, config, authorize, loop.create_future(), direct=not bool(existing_task))
        self._turn = active
        position = None

        def authorize_write() -> None:
            self._require(authorize, config)
            if not active.direct:
                self._agent_fence(command["expectedControlEpoch"])
            elif command.get("releaseConfirmed"):
                self._agent_fence(command["releaseEpoch"])

        try:
            self._require(authorize)
            if config.resolve_model is not None:
                model, effort = await asyncio.to_thread(config.resolve_model, command)
                config = replace(config, model=model, effort=effort)
                self._require(authorize, config)
            await _invoke(config.before_start)
            authorize_write()
            fresh = self.needs_initial_context()
            await self._open_native(config, authorize_write)
            if active.direct:
                active.task_id = await _invoke(config.prepare, command) or ""
            if fresh and config.initial_context:
                native_input = [{"type": "text", "text": config.initial_context}, *native_input]
            with _database(self.session) as db:
                state = _read(db)
                if cid in state["queue"]:
                    position = state["queue"].index(cid)
                    state["queue"].remove(cid)
                    state["queueVersion"] += 1
                _update(db, cid, status="sending", taskId=active.task_id or None)
                state.update(status="sending", reason=None, activeCommandId=cid, terminalTurnId=None)
                _put(db, state)
            native, thread = self._native, self._thread
            assert native is not None and thread is not None

            active.turn_id = await native.start_turn(
                thread, native_input, model=command.get("model") or config.model,
                effort=command.get("effort") or config.effort, before_write=authorize_write,
            )
            with _database(self.session) as db:
                state = _read(db)
                state.update(status="running", turnId=active.turn_id, hasStartedTurn=True)
                _update(db, cid, status="accepted", turnId=active.turn_id)
                self._remember_input(db, state, command, active.turn_id, "start")
                _put(db, state)
            active.watch = asyncio.create_task(self._watch(active))
        except (CodexAppServerError, ControlError, ValueError, OSError) as error:
            failed = _protocol_error(error) if isinstance(error, CodexAppServerError) else error
            code, message = _failure(failed)
            uncertain = isinstance(error, CodexAppServerError) and error.uncertain
            opened = self._native is not None and self._thread is not None and self._native.alive
            slot_busy = active.direct and not active.task_id and code == "slot_busy"
            with _database(self.session) as db:
                state = _read(db)
                if cid in state["queue"] and not slot_busy:
                    state["queue"].remove(cid)
                    state["queueVersion"] += 1
                state.update(status="reconciling" if uncertain else ("idle" if opened else "offline"),
                             queuePaused=True, reason=message, pendingRelease=None)
                if code not in {"control_conflict", "slot_busy"}:
                    state["controlEpoch"] += 1
                receipt_status = "unknown" if uncertain else ("fenced" if code == "control_conflict" else "failed")
                if slot_busy:
                    _update(db, cid, status="queued", code=code, message=message)
                elif code == "control_conflict" and command.get("releaseConfirmed") and position is not None:
                    state["queue"].insert(position, cid)
                    state["queueVersion"] += 1
                    _update(db, cid, status="queued", releaseConfirmed=False)
                else:
                    _update(db, cid, status=receipt_status, code=code, message=message)
                if not uncertain:
                    state["activeCommandId"] = None
                _put(db, state)
            await self._resolve(active, {"status": "unknown" if uncertain else "failed", "code": code,
                                         "message": message, "turnId": active.turn_id or None, "text": ""})
            if uncertain or not opened:
                await self._close_native()
            else:
                self._idle_later()
        except asyncio.CancelledError:
            await self._mark_uncertain("native_cancelled")
            raise
        except sqlite3.Error:
            await self._mark_uncertain("state_unavailable")
        return active.result

    async def run_agent(self, prompt: str, *, expected_epoch: int, authorize: Callable,
                        config: SessionRunConfig, task_id: str) -> dict:
        async with self._lock:
            self._require(authorize)
            transient_lease = self._reserve()
            try:
                with _database(self.session) as db:
                    state = _read(db)
                    command = {"commandId": "task:" + task_id, "action": "send",
                               "expectedControlEpoch": expected_epoch, "input": [{"type": "text", "text": prompt}]}
                    if _lookup(db, command["commandId"]) is not None:
                        raise ControlError("already_started", "该任务已有 Codex 执行记录")
                    self._fence(command, state)
                    if not state["allowAgent"] or state["controller"] != "agent" or state["queue"]:
                        raise ControlError("control_conflict", "Codex 会话由本人控制或有待处理的输入")
                    if state["status"] not in {"idle", "offline"} or self._staff_completion:
                        raise ControlError("session_busy", "Codex 正在运行")
                    _insert(db, command, "queued", source="agent")
                    _put(db, state)
                future = await self._start(command, command["input"], config, authorize, existing_task=task_id)
            except BaseException:
                if transient_lease and self._native is None:
                    self._drop_lease()
                raise
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            async with self._lock:
                if self._turn is not None and self._turn.result is future:
                    await self._stop_for_reason(self._turn, "此任务已取消")
            raise

    async def _consume(self, generation: str, messages: asyncio.Queue) -> None:
        while self._generation == generation:
            payload = await messages.get()
            async with self._lock:
                if self._generation != generation:
                    break
                if payload is None:
                    if self._turn is not None:
                        await self._mark_uncertain("native_disconnected")
                    else:
                        await self._close_native()
                        self._schedule_queue()
                    break
                try:
                    await self._message(payload)
                except (OSError, sqlite3.Error, ValueError):
                    await self._mark_uncertain("event_unavailable")
                    break

    async def _message(self, payload: dict) -> None:
        active = self._turn
        params = payload.get("params")
        method = payload.get("method")
        if not isinstance(params, dict) or not isinstance(method, str):
            return
        if params.get("threadId") != self._thread or not self._thread:
            return
        turn = params.get("turn")
        target = turn.get("id") if isinstance(turn, dict) else params.get("turnId")
        if target is not None and (active is None or not target or target != active.turn_id):
            return
        if method == "item/tool/requestUserInput":
            if active is not None and target == active.turn_id:
                await self._user_request(active, payload, params)
            return
        if method not in _VISIBLE or (method in {"item/started", "item/completed"} and
                                      isinstance(params.get("item"), dict) and
                                      params["item"].get("type") == "userMessage"):
            return
        if target is None and method not in {"thread/status/changed", "serverRequest/resolved", "serverRequest/denied"}:
            return
        event = {"type": method, "params": _strip_thread(params, self._thread)}
        if target:
            event["turnId"] = target
        if method == "item/completed" and active is not None:
            item = params.get("item")
            if isinstance(item, dict) and item.get("type") == "agentMessage" and isinstance(item.get("text"), str):
                active.final_text = event["params"]["item"]["text"]
        if method == "serverRequest/resolved":
            request_id = params.get("requestId")
            self._requests = {key: value for key, value in self._requests.items() if value[0] != request_id}
        if method == "turn/completed":
            if active is not None and isinstance(turn, dict):
                await self._terminal(active, turn, event)
            return
        with _database(self.session) as db:
            state = _read(db)
            if method == "serverRequest/resolved" and not self._requests and state["status"] == "waiting":
                state["status"] = "running"
            item = params.get("item")
            historical = method in {"turn/plan/updated", "turn/diff/updated", "serverRequest/denied"} or (
                method == "item/completed" and isinstance(item, dict) and item.get("type") != "userMessage")
            _put(db, state, event, history=historical)

    async def _user_request(self, active: _Turn, payload: dict, params: dict) -> None:
        rpc, questions = payload.get("id"), params.get("questions")
        if type(rpc) not in {int, str} or not isinstance(questions, list) or not questions:
            return
        if any(rpc == rid for rid, _ in self._requests.values()):
            return
        try:
            self._require(active.authorize, active.config)
        except (ValueError, OSError):
            await self._stop_for_reason(active, "发起人权限已变化")
            return
        request_id = uuid.uuid4().hex
        view = {"requestId": request_id, "turnId": active.turn_id, "itemId": params.get("itemId"),
                "kind": "userInput", "questions": _strip_thread(questions, self._thread)}
        self._requests[request_id] = rpc, view
        with _database(self.session) as db:
            state = _read(db)
            state["status"] = "waiting"
            _put(db, state)

    async def _terminal(self, active: _Turn, turn: dict, event: dict) -> None:
        status = turn.get("status")
        if status not in _TERMINAL:
            await self._mark_uncertain("invalid_terminal")
            return
        if not active.final_text:
            items = event["params"].get("turn", {}).get("items") or []
            for item in items:
                if isinstance(item, dict) and item.get("type") == "agentMessage" and isinstance(item.get("text"), str):
                    active.final_text = item["text"]
        self._requests.clear()
        with _database(self.session) as db:
            state = _read(db)
            state.update(status="collecting", terminalTurnId=active.turn_id)
            error_info = event["params"]["turn"].get("error")
            if status == "failed" and isinstance(error_info, dict):
                error_info["message"] = str(_protocol_error(CodexAppServerError(error_info.get("code", "native_failed"))))
            _put(db, state, event, history=True)
        result = {"turnId": active.turn_id, "status": status, "text": active.final_text, "nativeStatus": status,
                  "taskId": active.task_id or None}
        if status == "failed" and isinstance(error_info, dict):
            result.update(error_info)
        try:
            self._require(active.authorize, active.config, allow_disabled=True)
        except (ValueError, OSError) as error:
            code, message = _failure(error)
            result.update(status="failed", code=code, message=message, verified=False)
        try:
            collected = await _invoke(active.config.collect, result)
            if isinstance(collected, dict):
                result["delivery"] = collected
        except (ValueError, OSError) as error:
            code, message = _failure(error)
            result.update(status="failed", code=code, message=message)

        with _database(self.session) as db:
            state = _read(db)
            success = result["status"] == "completed"
            state.update(status="idle", turnId=None, activeCommandId=None, terminalTurnId=None,
                         reason=result.get("message"))
            _update(db, active.command_id, status="completed" if success else "failed",
                    turnId=active.turn_id, code=result.get("code"), message=result.get("message"),
                    terminalStatus=result["status"])
            for sid in active.steers or []:
                _update(db, sid, status="completed", terminalStatus=status)
            if not success:
                state.update(queuePaused=True, pendingRelease=None, controlEpoch=state["controlEpoch"] + 1)
                self._release_context = None
            elif state["pendingRelease"] is not None:
                self._finish_release(state, db)
            elif state["hold"] == "turn" and not state["queue"] and not state["queuePaused"] and state["allowAgent"]:
                self._switch_back(state)
            _put(db, state)
        if not active.direct and active.config.wait_staff_admission_release:
            self._staff_completion = active.task_id
        await self._resolve(active, result)
        self._schedule_queue()
        self._idle_later()

    async def _resolve(self, active: _Turn, result: dict) -> None:
        if active.watch is not None and active.watch is not asyncio.current_task():
            active.watch.cancel()
        if self._turn is active:
            self._turn = None
        result.setdefault("taskId", active.task_id or None)
        try:
            if active.direct and active.task_id:
                try:
                    await _invoke(active.config.finish, active.task_id, result)
                except (OSError, ValueError):
                    with _database(self.session) as db:
                        state = _read(db)
                        state.update(status="reconciling", queuePaused=True, reason="未能核对任务执行记录")
                        _put(db, state)
        finally:
            if not active.result.done():
                active.result.set_result(result)

    async def staff_released(self, task_id: str) -> None:
        """Wake the queue after the original worker has relinquished its host slots."""
        async with self._lock:
            if self._staff_completion != task_id:
                return
            self._staff_completion = None
            with _database(self.session) as db:
                state = _read(db)
                _put(db, state)
            self._schedule_queue()

    def _schedule_queue(self) -> None:
        if self._staff_completion is None and (self._draining is None or self._draining.done()):
            self._draining = asyncio.create_task(self._drain_queue())

    async def _drain_queue(self) -> None:
        async with self._lock:
            if self._turn is not None or self._staff_completion or not enabled():
                return
            with _database(self.session) as db:
                state = _read(db)
                if (state["status"] not in {"idle", "offline"} or state["queuePaused"] or not state["queue"]
                        or state.get("external") and not self._external_connected(state)):
                    return
                command = None
                for cid in state["queue"]:
                    row = _lookup(db, cid)
                    entry = json.loads(row["data"]) if row else None
                    if entry and entry["status"] == "queued" and (state["controller"] == "human" or
                                                                  entry.get("releaseConfirmed")):
                        command = entry
                        break
                if command is None:
                    return
            cid = command["commandId"]
            if cid not in self._queue_context:
                # Requests from a previous service instance need the owner's explicit revalidation.
                return
            authorize, config = self._queue_context.pop(cid)
            try:
                self._require(authorize)
                self._reserve()
                native_input = await self._input(command, config)
                await self._start(command, native_input, config, authorize)
            except (ValueError, OSError):
                with _database(self.session) as db:
                    state = _read(db)
                    state.update(queuePaused=True, reason="下一个输入需要重新确认")
                    _put(db, state)
                if self._native is None:
                    self._drop_lease()

    async def _watch(self, active: _Turn) -> None:
        deadline = asyncio.get_running_loop().time() + max(1, active.config.timeout)
        while self._turn is active:
            await asyncio.sleep(1)
            async with self._lock:
                if self._turn is not active:
                    return
                try:
                    self._require(active.authorize, active.config, allow_disabled=True)
                except (ValueError, OSError):
                    await self._stop_for_reason(active, "发起授权或工作范围已变化")
                    return
                if asyncio.get_running_loop().time() >= deadline:
                    await self._stop_for_reason(active, "本轮执行已超时")
                    return

    def _watch_stop(self, active: _Turn) -> None:
        if active.watch is not None and active.watch is not asyncio.current_task():
            active.watch.cancel()
        active.watch = asyncio.create_task(self._stop_deadline(active))

    async def _stop_deadline(self, active: _Turn) -> None:
        await asyncio.sleep(10)
        async with self._lock:
            if self._turn is active:
                await self._mark_uncertain("interrupt_timeout")

    async def _stop_for_reason(self, active: _Turn, reason: str) -> None:
        native, thread = self._native, self._thread
        if native is None or thread is None or not active.turn_id:
            await self._mark_uncertain("native_disconnected")
            return
        with _database(self.session) as db:
            state = _read(db)
            if state["status"] == "stopping":
                return
            state.update(status="stopping", queuePaused=True, queueVersion=state["queueVersion"] + 1,
                         pendingRelease=None, reason=reason)
            _put(db, state)
        try:
            await native.interrupt(thread, active.turn_id)
        except CodexAppServerError as error:
            if error.code != "turn_ended":
                await self._mark_uncertain("interrupt_unconfirmed")
                return
        self._watch_stop(active)

    async def _mark_uncertain(self, code: str) -> None:
        active = self._turn
        self._requests.clear()
        reason = "Codex 的最后一项操作待核对，会话已暂停"
        try:
            with _database(self.session) as db:
                state = _read(db)
                if state["status"] != "reconciling":
                    state["controlEpoch"] += 1
                state.update(status="reconciling", queuePaused=True, pendingRelease=None, reason=reason)
                if active is not None:
                    receipt = _lookup(db, active.command_id)
                    if receipt is not None:
                        proof = {"turnId": active.turn_id} if active.turn_id else {}
                        _update(db, active.command_id, status="unknown", code=code, **proof)
                        state.update(activeCommandId=active.command_id, **proof)
                        if proof:
                            state["hasStartedTurn"] = True
                    for sid in active.steers or []:
                        _update(db, sid, status="unknown", code=code)
                _put(db, state)
        except (OSError, sqlite3.Error):
            reason = "会话记录当前不可用，实时操作已暂停"
        try:
            if active is not None:
                await self._resolve(active, {"status": "unknown", "code": code, "message": reason,
                                             "turnId": active.turn_id or None, "text": active.final_text})
        finally:
            await self._close_native()

    async def _close_native(self, *, release: bool = True) -> None:
        native = self._native
        reader, self._reader = self._reader, None
        guard, self._external_guard = self._external_guard, None
        self._thread = self._configuration = self._generation = self._messages = None
        if reader is not None and reader is not asyncio.current_task():
            reader.cancel()
        if guard is not None and guard is not asyncio.current_task():
            guard.cancel()
        if native is not None:
            await native.close()
            self._native = None
        try:
            if native is not None:
                with _database(self.session) as db:
                    state = _read(db)
                    if state["instanceId"] == native.instance_id:
                        state["pid"] = None
                        if (state.get("externalAttached") and not state.get("externalOperation")
                                and state["status"] in {"idle", "offline"}):
                            state.update(externalAttached=False, status="offline", queuePaused=True,
                                         controlEpoch=state["controlEpoch"] + 1)
                        _put(db, state)
        except (OSError, sqlite3.Error):
            # The private process has already exited. Leave its old PID as
            # evidence for the next writer rather than inventing a terminal.
            pass
        finally:
            if release:
                self._drop_lease()

    def _idle_later(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
        self._idle = asyncio.create_task(self._idle_close())

    async def _idle_close(self) -> None:
        await asyncio.sleep(60)
        async with self._lock:
            if (self._turn is None and not self._staff_completion and not self._requests
                    and not (self._configuration and self._configuration[3])):
                await self._close_native()

    async def reconcile(self, *, authorize: Callable, config: SessionRunConfig) -> bool:
        """Recover only a known native turn using the previous private namespace."""
        async with self._lock:
            if self._turn is not None or self._native is not None or not enabled():
                return False
            try:
                self._require(authorize, config)
                reserved = self._reserve()
            except (ValueError, OSError):
                return False
            if not reserved:
                return False
            try:
                return await self._reconcile_under_lease(authorize, config)
            finally:
                self._drop_lease()

    async def _reconcile_under_lease(self, authorize: Callable, config: SessionRunConfig) -> bool:
        with _database(self.session) as db:
            state = _read(db)
            if state["status"] not in _UNCERTAIN or _process_may_be_alive(state["pid"]):
                return False
            turn_id, cid = state["turnId"], state.get("activeCommandId")
            row = _lookup(db, cid) if cid else None
            command = json.loads(row["data"]) if row else None
            if not (turn_id and command and command.get("turnId") == turn_id and
                    command["status"] in {"accepted", "unknown"}):
                if command and command["status"] == "sending":
                    if state["status"] != "reconciling":
                        state["controlEpoch"] += 1
                    state.update(status="reconciling", queuePaused=True, pendingRelease=None,
                                 reason="Codex 未确认原始轮次标识，会话保持暂停")
                    _update(db, cid, status="unknown", code="reconciling")
                    _put(db, state)
                return False
            now = time.time()
            if 0 <= now - state.get("lastReconcileAt", 0) < 20:
                return False
            if state["status"] != "reconciling":
                state["controlEpoch"] += 1
            state.update(lastReconcileAt=now, queuePaused=True, pendingRelease=None, status="reconciling")
            _put(db, state)
        thread = self.session.thread_id()
        if not thread:
            return False
        try:
            cwd = config.cwd if config.cwd is not None else self.session.chat_dir()
            native = await self._launch_native(cwd, config, lambda _: None, lambda: None)
            try:
                self._require(authorize, config)
                turn = await native.read_turn(thread, turn_id)
            finally:
                await native.close()
            if not turn or turn.get("id") != turn_id or turn.get("status") not in _TERMINAL:
                self._reconcile_reason("还没有核实到原始轮次的终态，会话保持暂停")
                return False
            self._require(authorize, config)
            public = _strip_thread(turn, thread)
            with _database(self.session) as db:
                state = _read(db)
                if state.get("terminalTurnId") != turn_id:
                    existing = {row[0] for row in db.execute(
                        "SELECT json_extract(data,'$.params.item.id') FROM event WHERE visible_history=1 "
                        "AND json_extract(data,'$.turnId')=? AND json_extract(data,'$.type')='item/completed'",
                        (turn_id,),
                    )}
                    for item in public.pop("items", []):
                        if item["id"] not in existing:
                            _put(db, state, {"type": "item/completed", "turnId": turn_id,
                                             "params": {"item": item}, "reconciled": True}, history=True)
                    if turn.get("incomplete"):
                        state["historyIncomplete"] = True
                    state["terminalTurnId"] = turn_id
                    _put(db, state, {"type": "turn/completed", "turnId": turn_id,
                                     "params": {"turn": public}, "reconciled": True}, history=True)
            task_id = command.get("taskId")
            recovered = {"turnId": turn_id, "taskId": task_id,
                         "status": "failed", "nativeStatus": turn["status"], "reconciled": True}
            if config.collect:
                recovered["delivery"] = await _invoke(config.collect, recovered)
            if task_id:
                if config.recover_task is None:
                    self._reconcile_reason("已核实原始轮次终态，原任务记录待核对")
                    return False
                await _invoke(config.recover_task, task_id, recovered)
        except CodexAppServerError as error:
            self._reconcile_reason(str(_protocol_error(error)))
            return False
        except (ValueError, OSError):
            self._reconcile_reason("原始轮次的授权、文件或任务记录待核对")
            return False
        with _database(self.session) as db:
            state = _read(db)
            state.update(status="idle", queuePaused=True, turnId=None, activeCommandId=None, terminalTurnId=None,
                         pid=None, reason="已核实原轮次终态，后续队列保持暂停")
            _update(db, cid, status="completed" if turn["status"] == "completed" else "failed",
                    turnId=turn_id, code=None, terminalStatus=turn["status"],
                    message="已核实原轮次的 Codex 终态")
            _put(db, state)
        return True

    def _reconcile_reason(self, message: str) -> None:
        with _database(self.session) as db:
            state = _read(db)
            if state["reason"] != message:
                state["reason"] = message
                _put(db, state)

    def _external_connected(self, state: dict) -> bool:
        return bool(state.get("externalAttached") and self._native is not None and self._native.alive
                    and self._native.instance_id == state["instanceId"] and self._thread)

    async def _guard_external(self, generation: str | None, authorize: Callable, config: SessionRunConfig) -> None:
        while True:
            await asyncio.sleep(1)
            async with self._lock:
                if self._generation != generation:
                    return
                if self._turn is not None:
                    continue  # The existing turn watcher checks authorization while running.
                try:
                    self._require(authorize, config)
                except (ValueError, OSError):
                    await self._close_native()
                    return

    def external_bound(self) -> bool:
        with _database(self.session) as db:
            state = _read(db)
            return bool(state.get("external") and (state.get("externalAttached") or state.get("externalOperation")
                        or state["status"] in _UNCERTAIN or _process_may_be_alive(state["pid"])))

    async def external_operation(self, action: str, command_id: str, *, source_version: str = "",
                                 authorize: Callable, config: SessionRunConfig, before_attach: Callable | None = None) -> dict:
        """Attach to or close the original writer without sending any conversational input."""
        if action not in {"continue", "return-to-codex"} or not _check_control_id(command_id):
            raise ControlError("invalid", "Codex 交接操作无效", 422)
        attaching = action == "continue"
        command = {"action": action, "commandId": command_id, "sourceVersion": source_version}
        async with self._lock:
            self._require(authorize, config if attaching else None, allow_disabled=not attaching)
            leased = self._reserve()
            try:
                with _database(self.session) as db:
                    state = _read(db)
                    if not state.get("external"):
                        raise ControlError("invalid", "该会话没有原端交接范围", 422)
                    original = _lookup(db, command_id)
                    if original:
                        if original["signature"] != _signature(command):
                            raise ControlError("idempotency_conflict", "这个操作标识已用于不同内容")
                        data = json.loads(original["data"])
                        if data["status"] == "sending":
                            data.update(status="unknown", code="reconciling", state="unknown")
                        return {**_receipt(data), "state": data.get("state", "unknown")}
                    if attaching and before_attach is not None:
                        before_attach()
                    if self._turn is not None or self._requests or (self._native is None and _process_may_be_alive(state["pid"])):
                        raise ControlError("session_busy", "请先结束执行并处理当前请求")
                    if state["status"] in _UNCERTAIN or state.get("externalOperation"):
                        raise ControlError("reconciling", "上一项原线程交接尚待核对")
                    _insert(db, command, "sending")
                    state.update(externalOperation=command_id, queuePaused=True)
                    _put(db, state)
                try:
                    if attaching:
                        await self._open_native(config, authorize, attach=True)
                        self._require(authorize, config)
                    else:
                        await self._close_native(release=False)
                    result = self._external_finish(command_id, attached=attaching)
                    if attaching:
                        if self._external_guard is not None:
                            self._external_guard.cancel()
                        self._external_guard = asyncio.create_task(self._guard_external(self._generation, authorize, config))
                    return result
                except (CodexAppServerError, ControlError, OSError, ValueError) as error:
                    failed = _protocol_error(error) if isinstance(error, CodexAppServerError) else error
                    code, message = _failure(failed)
                    uncertain = (isinstance(error, CodexAppServerError) and error.uncertain) or not attaching
                    await self._close_native(release=False)
                    return self._external_finish(command_id, attached=False, code=code, message=message,
                                                 uncertain=uncertain)
                except asyncio.CancelledError:
                    await self._close_native(release=False)
                    self._external_finish(command_id, attached=False, code="native_cancelled",
                                          message="原端交接已中断，需核对状态", uncertain=True)
                    raise
            finally:
                if self._native is None and (leased or self._lease is not None):
                    self._drop_lease()

    def _external_finish(self, command_id: str, *, attached: bool, code: str | None = None,
                         message: str | None = None, uncertain: bool = False) -> dict:
        status = "unknown" if uncertain else "failed" if code else "completed"
        connection = "unknown" if uncertain else "failed" if code else "attached" if attached else "released"
        with _database(self.session) as db:
            state = _read(db)
            state.update(externalAttached=attached, externalOperation=None,
                         status="reconciling" if uncertain else "idle" if attached else "offline",
                         hold="manual", controlEpoch=state["controlEpoch"] + 1, reason=message)
            data = _update(db, command_id, status=status, state=connection, code=code, message=message,
                           controlEpoch=state["controlEpoch"])
            _put(db, state)
        return {**_receipt(data), "state": connection}

    async def archive_ready(self, archive: Callable | None = None) -> Any:
        async with self._lock:
            with _database(self.session) as db:
                state = _read(db)
                if (state["queue"] or state["status"] not in {"idle", "offline"} or self._turn is not None
                        or self._staff_completion
                        or self._native is None and _process_may_be_alive(state["pid"])):
                    raise ControlError("session_busy", "请先核对此会话的执行和队列")
            if self._idle is not None:
                self._idle.cancel()
                self._idle = None
            await self._close_native()
            return await _invoke(archive)

    async def with_settled_turn(self, authorize: Callable, operation: Callable) -> Any:
        """Freeze the private delivery long enough to submit the selected result."""
        async with self._lock:
            self._require(authorize)
            reserved = self._reserve()
            try:
                with _database(self.session) as db:
                    state = _read(db)
                    if (state["status"] not in {"idle", "offline"} or self._turn is not None
                            or self._staff_completion or (self._native is None and _process_may_be_alive(state["pid"]))):
                        raise ControlError("session_busy", "请等待当前轮结果和项目交付保存完成")
                return await _invoke(operation)
            finally:
                if reserved:
                    self._drop_lease()

    async def interrupt_task(self, task_id: str) -> bool:
        async with self._lock:
            active = self._turn
            if active is None or active.task_id != task_id:
                return False
            await self._stop_for_reason(active, "此任务已取消")
            return True

    async def shutdown(self) -> None:
        async with self._lock:
            if self._idle is not None:
                self._idle.cancel()
            if self._draining is not None:
                self._draining.cancel()
            if self._turn is not None:
                await self._mark_uncertain("service_shutdown")
            else:
                await self._close_native()


def _failure(error: BaseException) -> tuple[str, str]:
    if isinstance(error, ControlError):
        return error.code, str(error)
    return "unavailable", "未能核对本机 Codex 的执行条件，会话已暂停"


async def shutdown() -> None:
    await asyncio.gather(*(runtime.shutdown() for runtime in tuple(_LIVE)))
