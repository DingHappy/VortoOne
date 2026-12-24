"""个人工具空间临时回环 BridgeMcp（ADR-043 Phase 2 / 铁律 #3：Zero Credential Leakage）。

设计约束：
- 外部 CLI（Claude Code / Codex / OpenCode 等）绝不接触企业登录 Token，也绝不可直接向企业频道发言或写库。
- 普通桥向指定 ``(owner_subject, desk_id)`` 暴露 3 个工具：
  1. ``workbench_list_pulled_context``：只读已 Pull 到当前工作桌的企业上下文清单；
  2. ``workbench_get_pulled_context``：只读某条已 Pull 资源的脱敏快照；
  3. ``workbench_append_staging_note``：仅写入本机暂存草稿笔记（不直接推送企业空间）。
- 协调员使用与来源会话绑定的独立桥，每次请求复核同桌授权后才开放编排工具。
- 当以 HTTP 运行时，严格绑定 ``127.0.0.1`` 且校验每次启动随机生成的 Bearer Nonce。
"""

from __future__ import annotations

import asyncio
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import secrets
import threading
from typing import Any, Callable, Coroutine, Mapping, Optional

from src.workflow.workbench_space.models import WorkbenchConflict, WorkbenchError, WorkbenchNotFound
from src.workflow.workbench_space.policy_guard import PolicyGuard
from src.workflow.workbench_space.store import WorkbenchStore

BRIDGE_SERVER_NAME = "vortoone-bridge"
MCP_PROTOCOL_VERSION = "2024-11-05"

BRIDGE_TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "workbench_list_pulled_context",
        "description": "List enterprise Work items and Wiki docs already pulled into this personal desk (read-only).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "workbench_get_pulled_context",
        "description": "Read the sanitized snapshot of one pulled enterprise resource by link_id or resource_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "resource_id": {"type": "string", "description": "Pulled link ID or enterprise resource ID."},
            },
            "required": ["resource_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "workbench_append_staging_note",
        "description": "Record a local staging note inside this desk for human review (never pushes to Enterprise).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "description": "Concise progress or verification note."},
            },
            "required": ["summary"],
            "additionalProperties": False,
        },
    },
)

ORCHESTRATION_BRIDGE_TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "workbench_list_sessions",
        "description": "List sibling agent sessions inside this same personal desk (status, tool, branch, open annotations).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "workbench_read_session_summary",
        "description": "Read the sanitized progress summary of one sibling session inside this desk (read-only).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "Target sibling session ID inside this desk."},
            },
            "required": ["session_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "workbench_fanout_worker",
        "description": "Spawn one policy-checked worker agent session in its own isolated Git worktree inside this desk.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "request_id": {
                    "type": "string",
                    "pattern": "^[A-Za-z0-9_-]{1,96}$",
                    "description": "Unique per task. On timeout or pending, retry with this ID and identical inputs.",
                },
                "tool_id": {"type": "string", "maxLength": 64, "description": "Target engine ID."},
                "title": {"type": "string", "maxLength": 120, "description": "Short worker task title."},
                "prompt": {"type": "string", "maxLength": 8000, "description": "Worker instruction."},
            },
            "required": ["request_id", "tool_id", "prompt"],
            "additionalProperties": False,
        },
    },
)

FanoutWorkerCallback = Callable[[str, str, str, str], Coroutine[Any, Any, dict[str, Any]]]
_FANOUT_WAIT_SECONDS = 30.0


class FanoutPending(WorkbenchConflict):
    """The request is still in progress. The caller can poll with the same request ID."""


@dataclass(frozen=True)
class BridgeMcpScope:
    owner_subject: str
    desk_id: str
    nonce: str
    source_session_id: Optional[str] = None

    @classmethod
    def create(
        cls, *, owner_subject: str, desk_id: str, source_session_id: Optional[str] = None
    ) -> "BridgeMcpScope":
        return cls(
            owner_subject=owner_subject,
            desk_id=desk_id,
            nonce=secrets.token_urlsafe(24),
            source_session_id=source_session_id,
        )

    def coordinator_is_current(self, store: WorkbenchStore) -> bool:
        """Worktree, member and desk ownership must still match the bearer granted at creation."""
        if not self.source_session_id:
            return False
        try:
            desk = store.get_desk(self.owner_subject, self.desk_id)
            source = store.get_session(self.owner_subject, self.source_session_id)
            if (
                desk.execution_host != "local_sidecar"
                or desk.kind != "code"
                or not desk.repo_root
                or source.desk_id != desk.id
                or source.tool_kind != "agent_cli"
                or not store.is_coordinator(self.owner_subject, source.id)
            ):
                return False
            store.worktree_local_paths(self.owner_subject, source, desk.repo_root)
            return True
        except (WorkbenchNotFound, WorkbenchError, OSError):
            return False

    def verify_bearer(self, authorization_header: Optional[str]) -> bool:
        if not authorization_header:
            return False
        prefix = "Bearer "
        if not authorization_header.startswith(prefix):
            return False
        supplied = authorization_header[len(prefix) :].strip()
        return bool(supplied) and supplied.isascii() and hmac.compare_digest(supplied, self.nonce)


class BridgeMcpHandler:
    """JSON-RPC 2.0 MCP 处理器。协调员的来源只由服务端确定。"""

    def __init__(
        self,
        store: WorkbenchStore,
        guard: PolicyGuard,
        scope: BridgeMcpScope,
        *,
        refresh_policy: Optional[Callable[[], None]] = None,
        fanout_runner: Optional[FanoutWorkerCallback] = None,
    ) -> None:
        self.store = store
        self.guard = guard
        self.scope = scope
        self._refresh_policy = refresh_policy
        self._fanout_runner = fanout_runner
        self.dispatch_loop = asyncio.get_running_loop() if fanout_runner is not None else None

    def _exposed_tools(self) -> list[dict[str, Any]]:
        if not self.scope.source_session_id:
            return list(BRIDGE_TOOLS)
        tools = list(BRIDGE_TOOLS)
        for item in ORCHESTRATION_BRIDGE_TOOLS:
            if item["name"] == "workbench_fanout_worker" and self._fanout_runner is None:
                continue
            tools.append(item)
        return tools

    def handle_jsonrpc(
        self,
        request: Mapping[str, Any],
        *,
        authorization: Optional[str] = None,
    ) -> tuple[int, dict[str, Any]]:
        if not self.scope.verify_bearer(authorization):
            return 401, {
                "jsonrpc": "2.0",
                "id": request.get("id"),
                "error": {"code": -32001, "message": "Unauthorized bridge nonce"},
            }

        req_id = request.get("id")
        if self._refresh_policy is not None:
            self._refresh_policy()
        if not self.guard.check_mcp_server(BRIDGE_SERVER_NAME).allowed or (
            self.scope.source_session_id and not self.scope.coordinator_is_current(self.store)
        ):
            return 403, {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32003, "message": "Bridge disabled by policy"},
            }
        method = request.get("method")
        params = request.get("params") or {}
        if not isinstance(params, Mapping):
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "params must be an object"},
            }

        if method == "initialize":
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "vortoone-workbench-bridge", "version": "2.0"},
                },
            }

        if method == "tools/list":
            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": self._exposed_tools()},
            }

        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments") or {}
            if not isinstance(name, str) or not isinstance(arguments, Mapping):
                return 200, {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": "Invalid tools/call arguments"},
                }
            return self._call_tool(req_id, name, arguments)

        return 200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method!r}"},
        }

    def _call_tool(
        self, req_id: Any, name: str, arguments: Mapping[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        try:
            if name == "workbench_list_pulled_context":
                links = self.store.list_enterprise_links(self.scope.owner_subject, self.scope.desk_id)
                items = [
                    {
                        "id": lnk.id,
                        "org_id": lnk.org_id,
                        "resource_type": lnk.resource_type,
                        "resource_id": lnk.resource_id,
                        "title": self.guard.redact_for_audit(lnk.title),
                        "pulled_at": lnk.pulled_at,
                    }
                    for lnk in links
                ]
                return self._tool_ok(req_id, {"items": items})

            if name == "workbench_get_pulled_context":
                target = str(arguments.get("resource_id") or "").strip()
                if not target:
                    return self._tool_err(req_id, "resource_id is required")
                links = self.store.list_enterprise_links(self.scope.owner_subject, self.scope.desk_id)
                matched = next(
                    (lnk for lnk in links if lnk.id == target or lnk.resource_id == target),
                    None,
                )
                if matched is None:
                    return self._tool_err(req_id, "Pulled resource not found in this desk")
                safe_snapshot = self._redact_snapshot(matched.snapshot)
                return self._tool_ok(
                    req_id,
                    {
                        "id": matched.id,
                        "resource_type": matched.resource_type,
                        "resource_id": matched.resource_id,
                        "title": self.guard.redact_for_audit(matched.title),
                        "snapshot": safe_snapshot,
                    },
                )

            if name == "workbench_append_staging_note":
                summary = str(arguments.get("summary") or "").strip()
                if not summary:
                    return self._tool_err(req_id, "summary is required")
                safe_summary = self.guard.redact_for_audit(summary)[:4000]
                bundle = self.store.create_staging_bundle(
                    owner_subject=self.scope.owner_subject,
                    desk_id=self.scope.desk_id,
                    summary=safe_summary,
                    selected_items=("bridge_mcp_note",),
                )
                return self._tool_ok(
                    req_id,
                    {"bundle_id": bundle.id, "push_state": bundle.push_state, "summary": bundle.summary},
                )

            if name == "workbench_list_sessions" and self.scope.source_session_id:
                sessions = self.store.list_sessions(self.scope.owner_subject, self.scope.desk_id)
                out = []
                for sess in sessions:
                    anns = self.store.list_annotations(self.scope.owner_subject, sess.id)
                    out.append(
                        {
                            "session_id": sess.id,
                            "tool_id": sess.tool_id,
                            "tool_kind": sess.tool_kind,
                            "title": self.guard.redact_for_audit(sess.title),
                            "branch": self.guard.redact_for_audit(sess.worktree_branch or ""),
                            "execution_state": sess.execution_state,
                            "open_annotations": sum(1 for a in anns if a.status == "open"),
                            "updated_at": sess.updated_at,
                        }
                    )
                return self._tool_ok(req_id, {"sessions": out})

            if name == "workbench_read_session_summary" and self.scope.source_session_id:
                target_sid = str(arguments.get("session_id") or "").strip()
                if not target_sid:
                    return self._tool_err(req_id, "session_id is required")
                sess = self.store.get_session(self.scope.owner_subject, target_sid)
                if sess.desk_id != self.scope.desk_id:
                    return self._tool_err(req_id, "Cannot access sessions outside this desk")
                recent = self.store.list_recent_events(self.scope.owner_subject, sess.id, limit=12)
                excerpts: list[dict[str, Any]] = []
                for ev in recent:
                    if ev.event_type in ("user_prompt", "assistant_text", "quota", "system", "tool_result"):
                        raw_txt = str(
                            ev.payload.get("error")
                            or ev.payload.get("message")
                            or ev.payload.get("text")
                            or ev.payload.get("summary")
                            or ""
                        ).strip()
                        if raw_txt:
                            excerpts.append(
                                {
                                    "seq": ev.seq,
                                    "type": ev.event_type,
                                    "text": self.guard.redact_for_audit(raw_txt)[:400],
                                }
                            )
                return self._tool_ok(
                    req_id,
                    {
                        "session_id": sess.id,
                        "tool_id": sess.tool_id,
                        "title": self.guard.redact_for_audit(sess.title),
                        "branch": self.guard.redact_for_audit(sess.worktree_branch or ""),
                        "execution_state": sess.execution_state,
                        "recent_excerpts": excerpts[-6:],
                    },
                )

            if name == "workbench_fanout_worker" and self.scope.source_session_id and self._fanout_runner:
                return self._fanout(req_id, arguments)

            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": "Unknown bridge tool"},
            }
        except (WorkbenchNotFound, WorkbenchError) as err:
            return self._tool_err(req_id, self.guard.redact_for_audit(str(err)))

    def _redact_snapshot(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.guard.redact_for_audit(value)
        if isinstance(value, dict):
            return {self.guard.redact_for_audit(k): self._redact_snapshot(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._redact_snapshot(item) for item in value]
        return value

    def _fanout(self, req_id: Any, args: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        if args.keys() - {"request_id", "tool_id", "title", "prompt"} or not all(
            isinstance(value, str) for value in args.values()
        ):
            return self._tool_err(req_id, "Invalid worker arguments")
        key = args.get("request_id", "")
        tool, title, prompt = (args.get(k, "").strip() for k in ("tool_id", "title", "prompt"))
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", key):
            return self._tool_err(req_id, "A unique request_id is required")
        if not 1 <= len(tool) <= 64 or not 1 <= len(prompt) <= 8000 or len(title) > 120:
            return self._tool_err(req_id, "Invalid worker tool, prompt or title")
        loop = self.dispatch_loop
        if not self._fanout_runner or not loop or not loop.is_running():
            return self._tool_err(req_id, "Worker dispatch is unavailable")
        # The loopback HTTP server runs this synchronous handler on a separate thread.
        job = self._fanout_runner(tool, title, prompt, key)
        try:
            future = asyncio.run_coroutine_threadsafe(job, loop)
        except RuntimeError:
            job.close()
            return self._tool_err(req_id, "Worker dispatch is unavailable")
        try:
            response = future.result(timeout=_FANOUT_WAIT_SECONDS)
        except (FutureTimeout, FanoutPending):
            # A slow checkout can outlive this HTTP request. Never report that it failed or resubmit
            # with a new ID. The service owns deduplication and the durable result for this request.
            return self._tool_ok(req_id, {
                "requestId": key, "state": "pending",
                "detail": "Retry with the same request_id and identical arguments to check progress.",
            })
        if response["failed"]:
            failure = response["failed"][0]
            return self._tool_err(req_id, self.guard.redact_for_audit(failure["detail"]), {
                "requestId": key, "state": "failed", "retryable": failure["retryable"],
                "sessionId": failure.get("sessionId"),
            })
        worker = response["spawned"][0]
        # A retry can find a completed receipt after the worker has been deleted.
        data = {name: worker[name] for name in ("sessionId", "turnId", "state")}
        if "session" in worker:
            data.update(
                toolId=worker["toolId"],
                title=self.guard.redact_for_audit(worker["title"]),
                branch=self.guard.redact_for_audit(worker["branch"] or ""),
            )
        return self._tool_ok(req_id, {"requestId": key, **data})

    @staticmethod
    def _tool_ok(req_id: Any, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return 200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                "structuredContent": data,
                "isError": False,
            },
        }

    @staticmethod
    def _tool_err(req_id: Any, message: str, data: Optional[dict[str, Any]] = None) -> tuple[int, dict[str, Any]]:
        return 200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": message}],
                **({"structuredContent": data} if data else {}),
                "isError": True,
            },
        }


_MAX_BRIDGE_BODY_BYTES = 65_536


class BridgeMcpLoopbackServer:
    """仅监听 ``127.0.0.1:<随机端口>`` 的临时回环 MCP HTTP 服务器（铁律 #3：零企业凭证泄漏）。

    每次启动生成独立 Bearer Nonce，协调员与同桌其他会话不会共享授权。
    """

    def __init__(self, handler: BridgeMcpHandler) -> None:
        self.handler = handler
        self.scope = handler.scope
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._port: int = 0

    @property
    def port(self) -> int:
        return self._port

    @property
    def url(self) -> str:
        if self._port <= 0:
            raise RuntimeError("BridgeMcpLoopbackServer 尚未启动")
        return f"http://127.0.0.1:{self._port}/mcp"

    @property
    def token(self) -> str:
        return self.scope.nonce

    @property
    def running(self) -> bool:
        return self._httpd is not None and self._thread is not None and self._thread.is_alive()

    def env_vars(self) -> dict[str, str]:
        """返回注入给本机外部 CLI 的最小隔离环境变量（绝不含企业主 Token）。"""
        return {
            "VORTOONE_BRIDGE_MCP_URL": self.url,
            "VORTOONE_BRIDGE_MCP_TOKEN": self.token,
            "VORTOONE_BRIDGE_DESK_ID": self.scope.desk_id,
        }

    def start(self) -> "BridgeMcpLoopbackServer":
        if self.running:
            return self
        bridge_handler = self.handler

        class _ReqHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, status: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:  # noqa: N802
                if self.path.split("?", 1)[0] != "/mcp":
                    self._send_json(404, {"error": "Not found"})
                    return
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    self._send_json(400, {"error": "Invalid Content-Length"})
                    return
                if length <= 0 or length > _MAX_BRIDGE_BODY_BYTES:
                    self._send_json(
                        413 if length > _MAX_BRIDGE_BODY_BYTES else 400,
                        {"error": "Payload size out of bounds"},
                    )
                    return
                raw = self.rfile.read(length)
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except Exception:
                    self._send_json(400, {"error": "Invalid JSON body"})
                    return
                if not isinstance(payload, Mapping):
                    self._send_json(400, {"error": "JSON-RPC payload must be an object"})
                    return
                status, response_body = bridge_handler.handle_jsonrpc(
                    payload,
                    authorization=self.headers.get("Authorization"),
                )
                self._send_json(status, response_body)

            def do_GET(self) -> None:  # noqa: N802
                self._send_json(405, {"error": "Method not allowed; POST /mcp"})

        class _LoopbackServer(ThreadingHTTPServer):
            allow_reuse_address = False
            daemon_threads = True

        httpd = _LoopbackServer(("127.0.0.1", 0), _ReqHandler)
        self._httpd = httpd
        self._port = int(httpd.server_address[1])
        thread = threading.Thread(
            target=httpd.serve_forever,
            kwargs={"poll_interval": 0.1},
            name=f"vorto-bridge-mcp-{self.scope.desk_id[:12]}",
            daemon=True,
        )
        self._thread = thread
        thread.start()
        return self

    def close(self) -> None:
        httpd = self._httpd
        thread = self._thread
        self._httpd = None
        self._thread = None
        self._port = 0
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
