"""Explicitly shared Codex App Server access over an owner-private Unix socket."""
from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import stat
from collections import deque
from contextlib import contextmanager, suppress
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from websockets import unix_connect
from websockets.exceptions import WebSocketException

from src.utils.async_ops import timeout_scope
from src.agents.codex_app_server import _KEY_BLOCK, CodexAppServerError, _dictionary, _id, _remote_error, _select_binary
from src.utils.state_dir import state_dir

from .codex_external_catalog import native_account_scope
from .codex_session_state import ControlError, _command_data, _stamp

_CONNECTIONS: dict[tuple[str, str], SharedCodexSession] = {}
_TERMINAL = {"completed", "failed", "interrupted", "cancelled"}
_ASSISTANT_PATH = re.compile(r"(?<!\w)/(?:[^/\s\"'`]+/)*[^/\s\"'`]+")


def _socket() -> tuple[Path, int, int, int]:
    path = Path(os.getenv("VORTOONE_CODEX_EXTERNAL_SOCKET", ""))
    if not path.is_absolute() or path.parent.resolve(strict=True) != path.parent:
        raise ValueError("invalid native socket")
    target = path.resolve(strict=True)
    endpoint = target.lstat()
    parents = (path.parent.lstat(), target.parent.lstat())
    if (not stat.S_ISSOCK(endpoint.st_mode) or endpoint.st_mode & 0o077 or endpoint.st_uid != os.getuid()
            or path.lstat().st_uid != os.getuid()
            or any(not stat.S_ISDIR(parent.st_mode) or parent.st_mode & 0o077 or parent.st_uid != os.getuid()
                   for parent in parents)):
        raise ValueError("invalid native socket permissions")
    # Codex 0.172 publishes its socket as a link to a short, private path on macOS.
    return target, endpoint.st_dev, endpoint.st_ino, endpoint.st_ctime_ns


def shared_available() -> bool:
    try:
        _socket()
    except (OSError, ValueError):
        return False
    return True


def _key(root, record) -> tuple[str, str]:
    return str(Path(root).resolve()), record.ref


def _journal_scope(record) -> str:
    return sha256(f"{record.account_scope}\0{record.native_id}".encode()).hexdigest()


@contextmanager
def _journal(root):
    directory = state_dir(root) / "codex-external-shared"
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    entry = directory.lstat()
    path = directory / "operations.sqlite3"
    if (not stat.S_ISDIR(entry.st_mode) or entry.st_mode & 0o077 or entry.st_uid != os.getuid()
            or path.is_symlink()):
        raise ControlError("local_state_unavailable", "无法验证共享操作记录目录")
    db = sqlite3.connect(path, timeout=2)
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS operation (ref TEXT, id TEXT, signature TEXT, receipt TEXT, "
                       "PRIMARY KEY(ref,id))")
            yield db
    finally:
        db.close()


def _previous(root, ref, command_id, signature=None):
    with _journal(root) as db:
        row = db.execute("SELECT signature, receipt FROM operation WHERE ref=? AND id=?", (ref, command_id)).fetchone()
    if row is None:
        return None
    if signature is not None and row[0] != signature:
        raise ControlError("command_conflict", "该操作的内容已变化")
    return json.loads(row[1])


def _reserve(root, ref, command_id, signature, action, *, turn=None):
    pending = {"commandId": command_id, "action": action, "status": "unknown"}
    if turn:
        pending["turnId"] = turn
    with _journal(root) as db:
        write = db.execute("INSERT OR IGNORE INTO operation VALUES (?, ?, ?, ?)",
                           (ref, command_id, signature, json.dumps(pending)))
    return None if write.rowcount else _previous(root, ref, command_id, signature)


def _complete(root, ref, receipt):
    with _journal(root) as db:
        db.execute("UPDATE operation SET receipt=? WHERE ref=? AND id=?",
                   (json.dumps(receipt), ref, receipt["commandId"]))
    return receipt


def _may_have_written(root, ref, turn):
    if turn is None:
        return False
    with _journal(root) as db:
        previous = db.execute("SELECT 1 FROM operation WHERE ref=? AND json_extract(receipt, '$.turnId')=? "
                              "AND json_extract(receipt, '$.status')='unknown' LIMIT 1", (ref, turn)).fetchone()
    return previous is not None


def attached(root, record):
    return _CONNECTIONS.get(_key(root, record))


def has_return_receipt(root, record, command_id):
    operation = _previous(root, _journal_scope(record), command_id)
    return bool(operation and operation["action"] == "return-to-codex")


class SharedCodexSession:
    def __init__(self, root, record, endpoint, websocket, authorize):
        self.root, self.record, self.endpoint, self.socket = root, record, endpoint, websocket
        self.scope = _journal_scope(record)
        self.authorize = authorize
        self.instance = uuid4().hex
        self.control_epoch = int(self.instance[:13], 16)
        self.turn = None
        self.blocked = False
        self.pending_approvals: set[int | str] = set()
        self.pending_rpc: dict[str, asyncio.Future] = {}
        self.events_log: deque[dict] = deque(maxlen=300)
        self.sequence = 0
        self.rpc_id = 0
        self.closed = False
        self.ready = False
        self.lock = asyncio.Lock()
        self.reader = asyncio.create_task(self._receive())

    def _check_endpoint(self):
        try:
            if not self.closed and _socket() == self.endpoint:
                return
        except (OSError, ValueError):
            pass
        raise ControlError("shared_offline", "共享服务已断开，请重新检查原端")

    async def _rpc(self, method, params, *, before_send=None):
        self._check_endpoint()
        self.rpc_id += 1
        request_id = f"{self.instance}:{self.rpc_id}"
        reply = asyncio.get_running_loop().create_future()
        self.pending_rpc[request_id] = reply
        try:
            if before_send:
                before_send()
            await self.socket.send(json.dumps({"id": request_id, "method": method, "params": params}))
            async with timeout_scope(10):
                return await reply
        finally:
            self.pending_rpc.pop(request_id, None)

    async def verify_and_subscribe(self):
        info = await self._rpc("initialize", {
            "clientInfo": {"name": "vortoone", "version": "1"},
            "capabilities": {"experimentalApi": True},
        })
        if (info.get("codexHome") != str(self.record.source_home) or info.get("platformOs") != "macos"
                or not re.search(r"/0\.172\.0(?:\s|$)", str(info.get("userAgent", "")))):
            raise ControlError("shared_source_changed", "共享服务版本或原生历史来源不一致")
        await self.socket.send('{"method":"initialized"}')
        if await native_account_scope(self._rpc, self.record.source_home) != self.record.account_scope:
            raise ControlError("shared_source_changed", "共享服务账号与已授权来源不一致")
        thread = self._checked_thread(await self._rpc("thread/read", {"threadId": self.record.native_id}))
        if _dictionary(thread.get("status")).get("type") != "active":
            raise ControlError("turn_ended", "原端当前没有可共享操作的轮次")
        self.blocked = bool(_dictionary(thread.get("status")).get("activeFlags"))
        turn = await self._current_turn()
        if turn is None:
            raise ControlError("turn_ended", "原端当前没有可共享操作的轮次")
        self.turn = turn
        resumed = await self._rpc("thread/resume", {"threadId": self.record.native_id, "excludeTurns": True},
                                  before_send=self.authorize)
        self._checked_thread(resumed)
        if await self._current_turn() != turn or self.turn != turn:
            raise ControlError("turn_ended", "原端轮次已变化，请重新查看")
        self.ready = True

    def _checked_thread(self, payload):
        thread = _dictionary(payload.get("thread"))
        if (thread.get("id") != self.record.native_id or thread.get("cwd") != str(self.record.cwd)
                or self.record.rollout_path is None or thread.get("path") != str(self.record.rollout_path)):
            raise ControlError("shared_source_changed", "共享服务返回的原生线程或项目不一致")
        return thread

    async def _current_turn(self):
        try:
            result = await self._rpc("thread/turns/list", {"threadId": self.record.native_id, "limit": 1,
                                                          "itemsView": "notLoaded"})
            rows = result.get("data")
            turn = _dictionary(rows[0]) if isinstance(rows, list) and rows else {}
        except ControlError as error:
            if error.code != "unsupported":
                raise
            thread = self._checked_thread(await self._rpc("thread/read", {
                "threadId": self.record.native_id, "includeTurns": True,
            }))
            rows = thread.get("turns")
            turn = _dictionary(rows[-1]) if isinstance(rows, list) and rows else {}
        return _id(turn.get("id")) if turn.get("status") == "inProgress" else None

    async def _receive(self):
        try:
            async for message in self.socket:
                payload = _dictionary(json.loads(message))
                if "method" in payload:
                    if self.ready:
                        self.authorize()
                        if payload["method"] in {"account/updated", "account/login/completed"}:
                            raise ControlError("account_changed", "原端帐号已变化")
                    self._notification(payload)
                elif isinstance(payload.get("id"), str) and (reply := self.pending_rpc.get(payload["id"])) and not reply.done():
                    if "error" in payload:
                        reply.set_exception(ControlError(_remote_error(payload["error"], "turn/steer").code,
                                                         "原生执行服务拒绝了操作"))
                    else:
                        reply.set_result(_dictionary(payload.get("result")))
        except (OSError, ValueError, WebSocketException):
            self.events_log.clear()
            with suppress(OSError, WebSocketException, TimeoutError):
                await self.socket.close()
        finally:
            self.closed = True
            for reply in self.pending_rpc.values():
                if not reply.done():
                    reply.set_exception(ConnectionError("native service closed"))

    def _notification(self, payload):
        params = _dictionary(payload.get("params"))
        if params.get("threadId") != self.record.native_id:
            return
        method, request_id = payload["method"], payload.get("id")
        if type(request_id) in {int, str}:
            self.pending_approvals.add(request_id)
            self._event("runtime")
            return
        if method == "serverRequest/resolved":
            request_id = params.get("requestId")
            if type(request_id) in {int, str}:
                self.pending_approvals.discard(request_id)
                self._event("runtime")
            return
        if method == "thread/status/changed":
            self.blocked = bool(_dictionary(params.get("status")).get("activeFlags"))
            self._event("runtime")
            return
        turn = _dictionary(params.get("turn"))
        turn_id = _id(turn.get("id") or params.get("turnId"))
        if method == "turn/started" and turn_id:
            if self.turn != turn_id:
                self.turn = turn_id
                self._event(method, turn_id, {"turn": {"id": turn_id, "status": "inProgress"}})
        elif method == "turn/completed" and turn_id and turn_id == self.turn and turn.get("status") in _TERMINAL:
            self.turn = None
            self.pending_approvals.clear()
            self._event(method, turn_id, {"turn": {"id": turn_id, "status": turn["status"]}})
        elif method == "item/completed" and turn_id and turn_id == self.turn:
            from src.memory.write_policy import redact_secret_like

            item = _dictionary(params.get("item"))
            if item.get("type") == "agentMessage" and _id(item.get("id")) and isinstance(item.get("text"), str):
                safe = _KEY_BLOCK.sub("[REDACTED_PRIVATE_KEY]", item["text"])
                text = redact_secret_like(_ASSISTANT_PATH.sub("[本机路径]", safe))[0]
                self._event(method, turn_id, {"item": {"type": "agentMessage", "id": item["id"], "text": text[:16000]}})

    def _event(self, method, turn_id=None, params=None):
        self.sequence += 1
        self.events_log.append({"seq": self.sequence, "type": method, "turnId": turn_id, "params": params, "at": _stamp()})

    async def runtime(self):
        uncertain = not self.closed and _may_have_written(self.root, self.scope, self.turn)
        status = "offline" if self.closed else (
            "reconciling" if uncertain else "waiting" if self.pending_approvals or self.blocked else
            "running" if self.turn else "idle"
        )
        active = status == "running"
        reason = {"waiting": "请在原端处理请求", "reconciling": "原轮还有未确认的写入，请在原端核对"}
        return {"managed": True, "status": status, "controller": "human", "hold": "manual", "shared": True,
                "controlEpoch": self.control_epoch, "instanceId": self.instance, "turnId": self.turn,
                "currentTurnId": self.turn, "queueVersion": 0, "queue": [], "queuePaused": True,
                "requests": [], "lastSeq": self.sequence, "capabilities": {"steer": active, "interrupt": active},
                "reason": reason.get(status, "共享操作。原端也持有执行控制权")}

    async def events(self, after=0):
        gap = self.closed or after > self.sequence or bool(self.events_log and after < self.events_log[0]["seq"] - 1)
        return {"events": [] if gap else [event for event in self.events_log if event["seq"] > after],
                "lastSeq": self.sequence, "reset": gap}

    async def history(self, cursor=None):
        if cursor is not None and type(cursor) is not int:
            raise ControlError("invalid", "Codex 历史游标无效", 422)
        before = self.sequence + 1 if cursor is None else cursor
        page = [event for event in self.events_log if event["seq"] < before]
        items = page[-40:]
        return {"items": items, "nextCursor": items[0]["seq"] if len(page) > 40 else None,
                "incomplete": bool(self.events_log and self.events_log[0]["seq"] > 1)}

    async def receipt(self, command_id):
        row = _previous(self.root, self.scope, command_id)
        if row is None:
            raise ControlError("unknown_command", "没有这个共享操作", 404)
        return row

    async def command(self, payload, *, authorize, config=None):
        command = _command_data(payload)
        action = command["action"]
        if (action not in {"steer", "interrupt"} or command.get("attachmentIds") or command.get("targetCommandId")):
            raise ControlError("shared_operation_limited", "共享操作只支持对当前轮插话或停止")
        signature = sha256(json.dumps(command, sort_keys=True).encode()).hexdigest()
        async with self.lock:
            authorize()
            command_id, target = command["commandId"], command.get("expectedTurnId")
            if existing := _previous(self.root, self.scope, command_id, signature):
                return existing
            if target is None or self.turn != target or command["expectedControlEpoch"] != self.control_epoch:
                raise ControlError("turn_ended", "原端轮次已变化，请重新确认")
            if _may_have_written(self.root, self.scope, target):
                raise ControlError("reconciling", "原轮还有未确认的写入，请在原端核对")
            thread = self._checked_thread(await self._rpc("thread/read", {"threadId": self.record.native_id}))
            if self.pending_approvals or self.blocked or _dictionary(thread.get("status")).get("activeFlags"):
                raise ControlError("approval_pending", "请先在原端处理等待的请求")
            receipt = {"commandId": command_id, "action": action, "turnId": target}
            params = {"threadId": self.record.native_id}
            if action == "steer":
                params.update(expectedTurnId=target, input=[{**item, "text_elements": []} for item in command["input"]])
            else:
                params["turnId"] = target
            if existing := _reserve(self.root, self.scope, command_id, signature, action, turn=target):
                return existing
            try:
                result = await self._rpc(f"turn/{action}", params, before_send=authorize)
            except ControlError as error:
                return _complete(self.root, self.scope, {**receipt, "status": "failed", "code": error.code})
            except (OSError, TimeoutError, WebSocketException):
                return {**receipt, "status": "unknown"}
            status = "accepted" if action == "interrupt" or result.get("turnId") == target else "unknown"
            return _complete(self.root, self.scope, {**receipt, "status": status})

    async def close(self):
        self.closed = True
        with suppress(OSError, WebSocketException, TimeoutError):
            await self.socket.close()
        if not self.reader.done():
            self.reader.cancel()
        await asyncio.gather(self.reader, return_exceptions=True)


async def attach(root, record, *, command_id, expected_version, authorize):
    authorize()
    scope = _journal_scope(record)
    previous = _previous(root, scope, command_id, f"attach:{expected_version}")
    if previous:
        return previous
    if expected_version != record.source_version:
        raise ControlError("source_changed", "原生会话已变化，请重新查看")
    if attached(root, record):
        raise ControlError("already_shared", "该会话已连接共享操作")
    connection = None
    try:
        endpoint = _socket()
        # Match the exclusively resumed path's local-login guarantee before creating a persistent subscription.
        await asyncio.to_thread(_select_binary, record.source_home)
        authorize()
        if previous := _reserve(root, scope, command_id, f"attach:{expected_version}", "share"):
            return previous
        websocket = await unix_connect(endpoint[0], max_size=2 * 1024 * 1024, compression=None, open_timeout=5,
                                       close_timeout=2)
        connection = SharedCodexSession(root, record, endpoint, websocket, authorize)
        await connection.verify_and_subscribe()
        authorize()
        _CONNECTIONS[_key(root, record)] = connection
    except BaseException as error:
        if connection is not None:
            await asyncio.shield(connection.close())
        if isinstance(error, ControlError):
            _complete(root, scope, {"commandId": command_id, "action": "share", "status": "failed",
                                         "code": error.code, "message": str(error)})
            raise
        if isinstance(error, CodexAppServerError):
            raise ControlError(error.code, "无法验证共享服务使用的本机 Codex 登录") from None
        if isinstance(error, (OSError, ValueError, WebSocketException, TimeoutError)):
            raise ControlError("shared_offline", "私有共享服务当前不可用，请检查原端") from None
        raise
    return _complete(root, scope, {"commandId": command_id, "action": "share", "status": "completed",
                                       "state": "shared"})


async def detach(root, record, *, command_id, authorize):
    authorize()
    scope = _journal_scope(record)
    if previous := _previous(root, scope, command_id, "detach"):
        return previous
    if previous := _reserve(root, scope, command_id, "detach", "return-to-codex"):
        return previous
    connection = _CONNECTIONS.pop(_key(root, record), None)
    if connection is not None:
        async with connection.lock:
            await connection.close()
    return _complete(root, scope, {"commandId": command_id, "action": "return-to-codex",
                                       "status": "completed", "state": "detached"})


async def disconnect(root=None):
    scope = str(Path(root).resolve()) if root is not None else None
    keys = [key for key in _CONNECTIONS if scope is None or scope == key[0]]
    for key in keys:
        if connection := _CONNECTIONS.pop(key, None):
            async with connection.lock:
                await connection.close()
