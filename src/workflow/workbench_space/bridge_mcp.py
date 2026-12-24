"""个人工具空间临时回环 BridgeMcp（ADR-043 Phase 2 / 铁律 #3：Zero Credential Leakage）。

设计约束：
- 外部 CLI（Claude Code / Codex / OpenCode 等）绝不接触企业登录 Token，也绝不可直接向企业频道发言或写库。
- 仅向指定 ``(owner_subject, desk_id)`` 暴露 3 个最小权限工具：
  1. ``workbench_list_pulled_context``：只读已 Pull 到当前工作桌的企业上下文清单；
  2. ``workbench_get_pulled_context``：只读某条已 Pull 资源的脱敏快照；
  3. ``workbench_append_staging_note``：仅写入本机暂存草稿笔记（不直接推送企业空间）。
- 当以 HTTP 运行时，严格绑定 ``127.0.0.1`` 且校验每次启动随机生成的 Bearer Nonce。
"""

from __future__ import annotations

from dataclasses import dataclass
import hmac
import json
import secrets
from typing import Any, Mapping, Optional

from src.workflow.workbench_space.models import WorkbenchNotFound
from src.workflow.workbench_space.policy_guard import PolicyGuard
from src.workflow.workbench_space.store import WorkbenchStore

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


@dataclass(frozen=True)
class BridgeMcpScope:
    owner_subject: str
    desk_id: str
    nonce: str

    @classmethod
    def create(cls, *, owner_subject: str, desk_id: str) -> "BridgeMcpScope":
        return cls(
            owner_subject=owner_subject,
            desk_id=desk_id,
            nonce=secrets.token_urlsafe(24),
        )

    def verify_bearer(self, authorization_header: Optional[str]) -> bool:
        if not authorization_header:
            return False
        prefix = "Bearer "
        if not authorization_header.startswith(prefix):
            return False
        supplied = authorization_header[len(prefix) :].strip()
        return bool(supplied) and hmac.compare_digest(supplied, self.nonce)


class BridgeMcpHandler:
    """无状态、严格作用域隔离的 JSON-RPC 2.0 MCP 处理器（只读已 Pull 上下文 + 写本机暂存笔记）。"""

    def __init__(
        self,
        store: WorkbenchStore,
        guard: PolicyGuard,
        scope: BridgeMcpScope,
    ) -> None:
        self.store = store
        self.guard = guard
        self.scope = scope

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
                "result": {"tools": list(BRIDGE_TOOLS)},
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
                        "title": lnk.title,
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
                    return self._tool_err(req_id, f"Pulled resource not found in this desk: {target}")
                raw_json = json.dumps(matched.snapshot, ensure_ascii=False)
                safe_snapshot = json.loads(self.guard.redact_for_audit(raw_json))
                return self._tool_ok(
                    req_id,
                    {
                        "id": matched.id,
                        "resource_type": matched.resource_type,
                        "resource_id": matched.resource_id,
                        "title": matched.title,
                        "snapshot": safe_snapshot,
                    },
                )

            if name == "workbench_append_staging_note":
                summary = str(arguments.get("summary") or "").strip()
                if not summary:
                    return self._tool_err(req_id, "summary is required")
                safe_summary = self.guard.redact_for_audit(summary[:4000])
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

            return 200, {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unknown bridge tool: {name!r}"},
            }
        except WorkbenchNotFound as err:
            return self._tool_err(req_id, str(err))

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
    def _tool_err(req_id: Any, message: str) -> tuple[int, dict[str, Any]]:
        return 200, {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": message}],
                "isError": True,
            },
        }
