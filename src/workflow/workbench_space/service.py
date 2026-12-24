"""个人工具聚合空间（My Workbench）领域编排服务（ADR-043 Phase 1 PR-2）。

职责边界：
- 协调 SQLite 存储、受管 Worktree 池、独立 Git Diff 引擎、PolicyGuard 与统一 ToolAdapter。
- 维护内存态活动 PTY 句柄、在途回合任务与按工作桌订阅的实时事件广播队列（供 `/ws/workbench` 消费）。
- 不导入 `src.web`，遵循 `tests/unit/test_layering.py` 与 `tests/unit/test_workflow_boundary.py`。
"""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
import csv
import hashlib
import io
import json
import logging
import os
import re
from pathlib import Path
import time
from typing import Any, AsyncIterator, Callable, Mapping, Optional, Sequence
import uuid

from src.agents.backends.execution import ExecutionState
from src.agents.backends.pty_runner import PtyProcess
from src.agents.backends.tool_adapters import (
    AcpAgentAdapter,
    AdapterRegistry,
    BuiltinTurnRunner,
    PtyTerminalAdapter,
    ToolPromptContext,
    build_custom_adapter,
    default_tool_registry,
)
from src.workflow.workbench_space.bootstrap import (
    apply_safe_worktree_bootstrap,
    detach_unused_bootstrap_links,
    inspect_repo_bootstrap,
    launch_external_ide,
    list_external_ides,
)
from src.workflow.workbench_space.bridge_mcp import (
    BRIDGE_SERVER_NAME,
    BridgeMcpHandler,
    BridgeMcpLoopbackServer,
    BridgeMcpScope,
    FanoutPending,
)
from src.workflow.workbench_space.builtin import BuiltinChat
from src.workflow.workbench_space.diff_engine import (
    collect_worktree_diff,
    format_annotations_prompt,
    reconcile_annotations,
)
from src.workflow.workbench_space.enterprise_bridge import (
    list_enterprise_work,
    pull_enterprise_work,
    push_staging_bundle_to_work,
)
from src.workflow.workbench_space.gitops import (
    commit_worktree_changes,
    create_worktree_pr,
    inspect_worktree_git,
    push_worktree_branch,
)
from src.workflow.workbench_space.models import (
    ACTIVE_SESSION_STATES,
    AnnotationSide,
    AnnotationStatus,
    AuditLogRecord,
    DeskKind,
    DeskRecord,
    DeskStatus,
    DiffAnnotationRecord,
    EnterpriseLinkRecord,
    ExecutionHost,
    PolicyCheckResult,
    PolicyEnvelope,
    SessionExecutionState,
    StagingBundleRecord,
    ToolKind,
    ToolSessionRecord,
    ViewMode,
    WorkbenchConflict,
    WorkbenchError,
    WorkbenchNotFound,
    WorkbenchSecurityError,
)
from src.workflow.workbench_space.policy_guard import (
    PolicyGuard,
    local_default_policy,
    parse_policy_envelope,
)
from src.workflow.workbench_space.store import (
    DEFAULT_PTY_TAIL_BYTES,
    WorkbenchStore,
)
from src.workflow.workbench_space.worktree_files import (
    list_worktree_files,
    read_worktree_file,
    write_worktree_file,
)
from src.workflow.workbench_space.worktree_pool import (
    check_worktree_removal,
    create_managed_worktree,
    list_managed_worktrees,
    locked_managed_worktree,
    remove_managed_worktree,
    resolve_git_repo_root,
    worktree_status,
)


class WorkbenchService:
    """个人工具聚合空间单实例领域服务。"""

    def __init__(
        self,
        root: str | Path,
        *,
        registry: Optional[AdapterRegistry] = None,
        policy: Optional[PolicyEnvelope] = None,
        builtin_runner: Optional[BuiltinTurnRunner] = None,
    ) -> None:
        self.root = str(Path(root).resolve())
        self.store = WorkbenchStore(self.root)
        # 进程启动时将遗留活动态保守置为 unknown，绝不自动重放副作用
        self.store.mark_interrupted_sessions_unknown()
        self._policy_override = policy
        self.guard = PolicyGuard(policy or local_default_policy())
        self._refresh_policy()
        self.registry = registry if registry is not None else default_tool_registry(
            builtin_runner=builtin_runner or BuiltinChat(self.store, lambda: self.guard)
        )
        if registry is None:
            for item in self.store.list_custom_tools():
                self._register_custom_tool_record(item)
        self._ptys: dict[str, PtyProcess] = {}
        self._turn_tasks: dict[str, asyncio.Task[None]] = {}
        self._closing = False
        self._dispatches: set[asyncio.Event] = set()
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}
        self._bridge_servers: dict[str, BridgeMcpLoopbackServer] = {}

    def _recent_context(self, owner_subject: str, source: ToolSessionRecord) -> list[str]:
        messages = self.store.recent_messages(owner_subject, source.id)
        context = []
        for ev in messages:
            text = self.guard.redact_for_audit(str(ev.payload.get("text") or "").strip())
            if text:
                role = "User" if ev.event_type == "user_prompt" else source.tool_id
                context.append(f"{role}: {text[:280]}")
        return context

    def _build_handover_preamble(
        self,
        owner_subject: str,
        session: ToolSessionRecord,
    ) -> str:
        """若当前会话刚从其他引擎交接过来且尚未建立原生续聊 ID，自动拼装脱敏交接上下文。"""
        if session.tool_kind != "agent_cli" or session.native_session_id:
            return ""
        prior_events = self.store.list_events(owner_subject, session.id, after_seq=0, limit=30)
        handover_ev = next(
            (
                ev
                for ev in prior_events
                if ev.event_type == "system" and ev.payload.get("kind") == "handover"
            ),
            None,
        )
        if handover_ev is None:
            return ""
        # 仅首条用户指令自动注入交接前缀（若之前已发过 user_prompt 则不再重复注入）
        if any(ev.event_type == "user_prompt" for ev in prior_events):
            return ""
        p = handover_ev.payload
        lines = [
            "[Cross-Engine Handover Context]",
            f"- Handed over from: {p.get('fromToolId') or 'previous engine'}",
        ]
        if p.get("branch"):
            lines.append(f"- Shared Git branch: {p['branch']}")
        if p.get("diffSummary"):
            lines.append(f"- Current worktree diff: {p['diffSummary']}")
        if p.get("note"):
            lines.append(f"- User handover note: {self.guard.redact_for_audit(str(p['note']))}")
        recent = p.get("recentContext")
        if isinstance(recent, list) and recent:
            lines.append("- Recent progress from previous engine:")
            for item in recent[-4:]:
                if isinstance(item, str) and item.strip():
                    lines.append(f"  * {item.strip()}")
        lines.append("[End Handover Context]\n")
        return "\n".join(lines)

    # ── 实时事件总线（供 /ws/workbench 订阅） ──────────────────────────────

    @asynccontextmanager
    async def subscribe(self, desk_id: str) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        bucket = self._subscribers.setdefault(desk_id, set())
        bucket.add(queue)
        try:
            yield queue
        finally:
            bucket.discard(queue)
            if not bucket:
                self._subscribers.pop(desk_id, None)

    def _broadcast(self, desk_id: str, frame: dict[str, Any]) -> None:
        bucket = self._subscribers.get(desk_id)
        if not bucket:
            return
        for queue in list(bucket):
            try:
                queue.put_nowait(frame)
            except asyncio.QueueFull:
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                try:
                    queue.put_nowait(frame)
                except asyncio.QueueFull:
                    pass

    # ── 策略与工具探测 ─────────────────────────────────────────────────────

    def set_policy(self, policy: PolicyEnvelope) -> None:
        self._policy_override = policy
        self.guard.policy = policy

    def _refresh_policy(self) -> None:
        if self._policy_override is None:
            saved = self.store.get_policy()
            if saved is not None:
                # 复用守卫，已开启的工作桌桥也能看到策略变更。损坏的策略必须拒绝。
                self.guard.policy = parse_policy_envelope(saved)

    def _require_tool(self, tool_id: str, tool_kind: ToolKind, desk: DeskRecord) -> None:
        self._refresh_policy()
        check = self._check_tool_launch(
            tool_id=tool_id, tool_kind=tool_kind, execution_host=desk.execution_host
        )
        if not check.allowed:
            raise WorkbenchSecurityError(check.reason)

    def get_policy(self) -> dict[str, Any]:
        self._refresh_policy()
        return self.guard.policy.to_dict()

    def update_policy(
        self,
        raw_policy: dict[str, Any],
        *,
        updated_by: str,
        org_id: str = "",
    ) -> dict[str, Any]:
        validated = parse_policy_envelope(raw_policy)
        saved = self.store.save_policy(validated.to_dict(), org_id=org_id, updated_by=updated_by)
        applied = parse_policy_envelope(saved)
        self._policy_override = None
        self.guard.policy = applied
        self.store.append_audit(
            owner_subject=updated_by,
            org_id=org_id or applied.org_id or "local",
            action="policy_updated",
            resource_ref=f"policy:v{applied.revision}",
            metadata={
                "revision": applied.revision,
                "model_mode": applied.model_mode,
                "sandbox_required": applied.sandbox_required,
                "enforce_taint_tracking": applied.enforce_taint_tracking,
            },
        )
        return applied.to_dict()

    def list_audit(
        self, *, org_id: Optional[str] = None, limit: int = 50
    ) -> list[AuditLogRecord]:
        return self.store.list_audit(org_id=org_id, limit=min(limit, 200))

    async def admin_usage_overview(
        self,
        *,
        org_id: Optional[str] = None,
        days: int = 30,
        owner_id: str = "",
    ) -> dict[str, Any]:
        """企业管理员个人工具台用量与额度治理汇总（仅聚合元数据，绝不读取员工源码/Prompt）。"""
        self._refresh_policy()
        overview = self.store.admin_usage_overview(org_id=org_id, days=days)

        # 用成员登记处与账号表补全人类可读姓名与邮箱（只读、失败安全）
        member_by_email: dict[str, dict[str, str]] = {}
        member_by_account: dict[str, dict[str, str]] = {}
        member_by_id: dict[str, dict[str, str]] = {}
        try:
            from src.workflow.members.accounts import MemberAccounts
            from src.workflow.members.registry import MemberRegistry

            snap = MemberRegistry(self.root).snapshot()
            for mid, rec in (snap.get("members") or {}).items():
                if not isinstance(rec, dict):
                    continue
                email = str(rec.get("email") or "").strip().lower()
                acc_id = str(rec.get("account") or "").strip()
                info = {
                    "memberId": str(mid),
                    "name": str(rec.get("name") or email or mid),
                    "email": email,
                }
                member_by_id[str(mid)] = info
                if email:
                    member_by_email[email] = info
                if acc_id:
                    member_by_account[acc_id] = info

            accounts_store = MemberAccounts(self.root)
            for acc_row in accounts_store.list_external_identities():
                aid = str(acc_row.get("accountId") or "").strip()
                if aid and aid not in member_by_account:
                    member_by_account[aid] = {
                        "memberId": str(acc_row.get("memberId") or ""),
                        "name": str(acc_row.get("name") or acc_row.get("email") or aid),
                        "email": str(acc_row.get("email") or "").strip().lower(),
                    }
        except Exception:
            pass

        enriched_subjects: list[dict[str, Any]] = []
        for row in overview["bySubject"]:
            sub = str(row["ownerSubject"])
            matched: Optional[dict[str, str]] = None
            is_owner = False
            if sub.startswith("account:"):
                aid = sub[len("account:") :].strip()
                matched = member_by_account.get(aid)
            elif sub.startswith("member:"):
                raw_email = sub[len("member:") :].strip().lower()
                matched = member_by_email.get(raw_email) or {
                    "memberId": "",
                    "name": raw_email,
                    "email": raw_email,
                }
            elif sub in member_by_id:
                matched = member_by_id[sub]
            elif owner_id and sub == owner_id:
                is_owner = True
            else:
                is_owner = True

            if matched is not None:
                display_name = matched["name"]
                email = matched["email"]
                member_id = matched["memberId"]
            elif is_owner:
                display_name = "Workspace Owner"
                email = ""
                member_id = ""
            else:
                display_name = sub
                email = ""
                member_id = ""
            enriched_subjects.append(
                {
                    **row,
                    "displayName": display_name,
                    "email": email,
                    "memberId": member_id,
                    "isOwner": is_owner,
                }
            )

        quotas = await self.get_quotas()
        overview["bySubject"] = enriched_subjects
        overview["policy"] = {
            "revision": self.guard.policy.revision,
            "modelMode": self.guard.policy.model_mode,
            "enforceTaintTracking": self.guard.policy.enforce_taint_tracking,
            "sandboxRequired": self.guard.policy.sandbox_required,
            "reportMetadataOnly": self.guard.policy.report_metadata_only,
        }
        overview["quotas"] = quotas
        return overview

    def export_audit(
        self,
        *,
        org_id: Optional[str] = None,
        fmt: str = "jsonl",
        limit: int = 500,
    ) -> tuple[str, str]:
        """导出元数据审计记录（JSONL 或 CSV，含 CSV 公式注入中和）。"""
        rows = self.store.list_audit(org_id=org_id, limit=min(max(int(limit), 1), 1000))
        if fmt == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(
                ["id", "created_at", "org_id", "owner_subject", "action", "desk_id", "resource_ref", "metadata"]
            )
            for item in rows:
                cells = [
                    item.id,
                    f"{item.created_at:.3f}",
                    item.org_id,
                    item.owner_subject,
                    item.action,
                    item.desk_id or "",
                    item.resource_ref or "",
                    json.dumps(item.metadata, ensure_ascii=False, separators=(",", ":")),
                ]
                safe_cells = [
                    ("'" + c) if c and c[0] in ("=", "+", "-", "@", "\t", "\r") else c
                    for c in cells
                ]
                writer.writerow(safe_cells)
            return "text/csv; charset=utf-8", buf.getvalue()
        if fmt == "jsonl":
            lines = [json.dumps(item.to_dict(), ensure_ascii=False) for item in rows]
            return "application/x-ndjson; charset=utf-8", ("\n".join(lines) + ("\n" if lines else ""))
        raise WorkbenchError(f"不支持的审计导出格式：{fmt!r}（仅支持 jsonl 或 csv）")

    def list_enterprise_work(
        self,
        owner_subject: str,
        *,
        org_id: str = "local",
        include_done: bool = False,
        limit: int = 40,
        can_see: Optional[Callable[[dict[str, Any]], bool]] = None,
    ) -> list[dict[str, Any]]:
        return list_enterprise_work(
            self.root,
            self.store,
            owner_subject=owner_subject,
            org_id=org_id,
            include_done=include_done,
            limit=limit,
            can_see=can_see,
        )

    def pull_enterprise_work(
        self,
        *,
        owner_subject: str,
        org_id: str,
        work_id: str,
        working_dir: Optional[str] = None,
        repo_root: Optional[str] = None,
        base_branch: Optional[str] = None,
        execution_host: ExecutionHost = "local_sidecar",
        can_see: Optional[Callable[[dict[str, Any]], bool]] = None,
    ) -> dict[str, Any]:
        resolved_dir = str(Path(working_dir).expanduser().resolve()) if working_dir else self.root
        resolved_repo = repo_root
        if resolved_repo is None and execution_host != "server_hosted":
            try:
                found_repo = resolve_git_repo_root(resolved_dir)
                resolved_repo = str(found_repo) if found_repo is not None else None
            except WorkbenchError:
                resolved_repo = None
        self._refresh_policy()
        desk, link, ctx_path, reused = pull_enterprise_work(
            self.root,
            self.store,
            self.guard,
            owner_subject=owner_subject,
            org_id=org_id,
            work_id=work_id,
            working_dir=resolved_dir,
            repo_root=resolved_repo,
            base_branch=base_branch,
            execution_host=execution_host,
            can_see=can_see,
        )
        desk_dict = desk.to_dict()
        desk_dict["sessions"] = [
            s.to_dict() for s in self.store.list_sessions(owner_subject, desk.id)
        ]
        return {
            "desk": desk_dict,
            "link": link.to_dict(),
            "contextPath": str(ctx_path),
            "reused": reused,
        }

    def list_desk_links(self, owner_subject: str, desk_id: str) -> list[EnterpriseLinkRecord]:
        return self.store.list_enterprise_links(owner_subject, desk_id)

    def list_staging_bundles(self, owner_subject: str, desk_id: str) -> list[StagingBundleRecord]:
        return self.store.list_staging_bundles(owner_subject, desk_id)

    def push_staging_bundle(
        self,
        *,
        owner_subject: str,
        actor_id: str,
        desk_id: str,
        bundle_id: str,
        target_work_id: Optional[str] = None,
        move_to_review: bool = True,
        allow_failed_evidence: bool = False,
        can_see: Optional[Callable[[dict[str, Any]], bool]] = None,
        can_edit: bool = True,
    ) -> dict[str, Any]:
        self._refresh_policy()
        return push_staging_bundle_to_work(
            self.root,
            self.store,
            self.guard,
            owner_subject=owner_subject,
            actor_id=actor_id,
            desk_id=desk_id,
            bundle_id=bundle_id,
            target_work_id=target_work_id,
            move_to_review=move_to_review,
            allow_failed_evidence=allow_failed_evidence,
            can_see=can_see,
            can_edit=can_edit,
        )

    def create_bridge_mcp(
        self, owner_subject: str, desk_id: str
    ) -> tuple[BridgeMcpScope, BridgeMcpHandler]:
        self.store.get_desk(owner_subject, desk_id)
        scope = BridgeMcpScope.create(owner_subject=owner_subject, desk_id=desk_id)
        return scope, BridgeMcpHandler(self.store, self.guard, scope, refresh_policy=self._refresh_policy)

    def ensure_desk_bridge_server(
        self, owner_subject: str, desk: DeskRecord, *, source_session_id: Optional[str] = None
    ) -> Optional[BridgeMcpLoopbackServer]:
        """普通工具共用工作桌桥，获授权的协调员持有独立的会话桥和凭据。"""
        desk = self.store.get_desk(owner_subject, desk.id)
        if desk.execution_host != "local_sidecar":
            return None
        self._refresh_policy()
        if not self.guard.check_mcp_server(BRIDGE_SERVER_NAME).allowed:
            return None

        coordinator = None
        if source_session_id is not None:
            source = self.store.get_session(owner_subject, source_session_id)
            if source.desk_id != desk.id:
                raise WorkbenchSecurityError("桥接来源与工作桌不匹配")
            if self.store.is_coordinator(owner_subject, source.id):
                coordinator = source.id

        try:
            loop = asyncio.get_running_loop() if coordinator else None
        except RuntimeError:
            loop = None
        key = coordinator or desk.id
        existing = self._bridge_servers.get(key)
        if existing is not None:
            if (
                existing.running and existing.scope.owner_subject == owner_subject
                and existing.scope.desk_id == desk.id and existing.scope.source_session_id == coordinator
                and existing.handler.dispatch_loop is loop
            ):
                return existing
            existing.close()
            self._bridge_servers.pop(key, None)

        scope = BridgeMcpScope.create(
            owner_subject=owner_subject, desk_id=desk.id, source_session_id=coordinator
        )
        if coordinator and not scope.coordinator_is_current(self.store):
            raise WorkbenchSecurityError("协调员会话或隔离工作树已失效")

        async def dispatch(tool_id: str, title: str, prompt: str, request_id: str) -> dict[str, Any]:
            return await self.fanout_desk_workers(
                owner_subject=owner_subject,
                desk_id=desk.id,
                source_session_id=coordinator,
                request_id=request_id,
                tasks=[{"toolId": tool_id, "title": title, "prompt": prompt, "createWorktree": True}],
            )

        handler = BridgeMcpHandler(
            self.store, self.guard, scope,
            refresh_policy=self._refresh_policy,
            fanout_runner=dispatch if coordinator and loop is not None else None,
        )
        server = BridgeMcpLoopbackServer(handler).start()
        self._bridge_servers[key] = server
        return server

    async def _close_bridges(
        self, *, desk_id: Optional[str] = None, source_session_id: Optional[str] = None,
    ) -> None:
        closing = [
            self._bridge_servers.pop(key)
            for key, server in list(self._bridge_servers.items())
            if (desk_id is None or server.scope.desk_id == desk_id)
            and (source_session_id is None or server.scope.source_session_id == source_session_id)
        ]
        await asyncio.gather(*(asyncio.to_thread(server.close) for server in closing))

    def _bridge_env_for_session(
        self, owner_subject: str, desk: DeskRecord, session: ToolSessionRecord
    ) -> dict[str, str]:
        if desk.execution_host != "local_sidecar" or session.tool_kind not in ("agent_cli", "terminal"):
            return {}
        srv = self.ensure_desk_bridge_server(owner_subject, desk, source_session_id=session.id)
        return srv.env_vars() if srv is not None else {}

    def _register_custom_tool_record(self, rec: dict[str, Any]) -> None:
        proto = rec["protocol"]
        if proto not in ("acp", "stream_json", "cli_text"):
            return
        self.registry.register(
            build_custom_adapter(
                tool_id=rec["toolId"],
                name=rec["name"],
                vendor=rec["vendor"],
                protocol=proto,
                binary_name=rec["binaryName"],
                extra_args=tuple(rec.get("extraArgs") or ()),
                prompt_flag=str(rec.get("promptFlag") or ""),
                summary=str(rec.get("summary") or ""),
                install_url=str(rec.get("installUrl") or ""),
                auth_command=str(rec.get("authCommand") or ""),
            )
        )

    def list_custom_tools(self) -> list[dict[str, Any]]:
        return self.store.list_custom_tools()

    def register_custom_tool(
        self,
        *,
        owner_subject: str,
        tool_id: str,
        name: str,
        vendor: str = "Custom",
        protocol: str = "acp",
        binary_name: str,
        extra_args: Sequence[str] = (),
        prompt_flag: str = "-p",
        summary: str = "",
        install_url: str = "",
        auth_command: str = "",
    ) -> dict[str, Any]:
        rec = self.store.upsert_custom_tool(
            tool_id=tool_id,
            name=name,
            vendor=vendor,
            protocol=protocol,
            binary_name=binary_name,
            extra_args=extra_args,
            prompt_flag=prompt_flag,
            summary=summary,
            install_url=install_url,
            auth_command=auth_command,
        )
        self._register_custom_tool_record(rec)
        self.store.append_audit(
            owner_subject=owner_subject,
            org_id="",
            action="custom_tool_registered",
            resource_ref=f"tool:{rec['toolId']}",
            metadata={"protocol": rec["protocol"], "binary": rec["binaryName"]},
        )
        return rec

    def delete_custom_tool(self, *, owner_subject: str, tool_id: str) -> None:
        self.store.delete_custom_tool(tool_id)
        self.registry.unregister(tool_id)
        self.store.append_audit(
            owner_subject=owner_subject,
            org_id="",
            action="custom_tool_removed",
            resource_ref=f"tool:{tool_id}",
            metadata={},
        )

    def _custom_tool_ids(self) -> set[str]:
        return {str(item["toolId"]) for item in self.store.list_custom_tools()}

    def _check_tool_launch(
        self,
        *,
        tool_id: str,
        tool_kind: ToolKind,
        execution_host: ExecutionHost,
        custom_ids: Optional[set[str]] = None,
    ) -> PolicyCheckResult:
        is_custom = (
            tool_id in custom_ids
            if custom_ids is not None
            else tool_id in self._custom_tool_ids()
        )
        return self.guard.check_tool_launch(
            tool_id=tool_id,
            tool_kind=tool_kind,
            execution_host=execution_host,
            is_custom_registered=is_custom,
        )

    def list_tools(
        self, *, execution_host: ExecutionHost = "local_sidecar"
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        self._refresh_policy()
        custom_ids = self._custom_tool_ids()
        for probe in self.registry.probe_all():
            check = self._check_tool_launch(
                tool_id=probe.tool_id,
                tool_kind=probe.tool_kind,
                execution_host=execution_host,
                custom_ids=custom_ids,
            )
            item = probe.to_dict()
            item["policyAllowed"] = check.allowed
            item["policyReason"] = check.reason
            item["isCustom"] = probe.tool_id in custom_ids
            out.append(item)
        return out

    async def get_quotas(self) -> dict[str, Any]:
        from src.agents.harness_quotas import collect_owner_harness_quotas

        try:
            return await collect_owner_harness_quotas(self.root, refresh=False)
        except Exception as err:
            return {"items": [], "alerts": [], "error": str(err)[:200]}

    # ── Desks ──────────────────────────────────────────────────────────────

    def list_desks(
        self, owner_subject: str, *, status: Optional[DeskStatus] = None
    ) -> list[dict[str, Any]]:
        desks = self.store.list_desks(owner_subject, status=status)
        results: list[dict[str, Any]] = []
        for desk in desks:
            sessions = self.store.list_sessions(owner_subject, desk.id)
            row = desk.to_dict()
            row["sessions"] = [
                {
                    **s.to_dict(),
                    "ptyActive": bool(s.id in self._ptys and self._ptys[s.id].running),
                }
                for s in sessions
            ]
            results.append(row)
        return results

    def create_desk(
        self,
        *,
        owner_subject: str,
        title: str,
        kind: DeskKind,
        working_dir: Optional[str] = None,
        repo_root: Optional[str] = None,
        base_branch: Optional[str] = None,
        execution_host: ExecutionHost = "local_sidecar",
        org_id: Optional[str] = None,
        linked_work_id: Optional[str] = None,
    ) -> DeskRecord:
        resolved_repo: Optional[str] = None
        resolved_dir: str
        effective_kind: DeskKind = kind
        effective_branch = base_branch
        if execution_host == "server_hosted":
            owner_bucket = hashlib.sha256(owner_subject.encode("utf-8")).hexdigest()[:16]
            hosted_dir = self.store.base_dir / "hosted" / owner_bucket / f"desk_{uuid.uuid4().hex[:12]}"
            hosted_dir.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(hosted_dir, 0o700)
            except OSError:
                pass
            effective_kind = "general"
            resolved_repo = None
            effective_branch = None
            resolved_dir = str(hosted_dir)
        elif kind == "code":
            source = repo_root or working_dir
            if not source:
                raise WorkbenchError("代码型工作桌必须指定 Git 仓库路径")
            top = resolve_git_repo_root(source)
            resolved_repo = str(top)
            resolved_dir = str(Path(working_dir).expanduser().resolve()) if working_dir else resolved_repo
        else:
            if working_dir:
                wd = Path(working_dir).expanduser().resolve()
                if not wd.is_dir():
                    raise WorkbenchError(f"工作目录不存在：{wd}")
                resolved_dir = str(wd)
            else:
                scratch = self.store.base_dir / "desks" / f"scratch_{uuid.uuid4().hex[:12]}"
                scratch.mkdir(parents=True, exist_ok=True)
                resolved_dir = str(scratch)
        self._refresh_policy()
        desk = self.store.create_desk(
            owner_subject=owner_subject,
            title=title,
            kind=effective_kind,
            working_dir=resolved_dir,
            execution_host=execution_host,
            repo_root=resolved_repo,
            base_branch=effective_branch,
            org_id=org_id,
            linked_work_id=linked_work_id,
            policy_revision=self.guard.policy.revision,
        )
        if execution_host == "server_hosted":
            self.store.append_audit(
                owner_subject=owner_subject,
                org_id=org_id or "local",
                action="hosted_desk_created",
                desk_id=desk.id,
                metadata={"execution_host": "server_hosted", "policy_revision": self.guard.policy.revision},
            )
        return desk

    def update_desk(
        self,
        owner_subject: str,
        desk_id: str,
        *,
        title: Optional[str] = None,
        status: Optional[DeskStatus] = None,
    ) -> DeskRecord:
        return self.store.update_desk(owner_subject, desk_id, title=title, status=status)

    async def delete_desk(
        self,
        owner_subject: str,
        desk_id: str,
        *,
        cleanup_worktrees: bool = True,
        discard_changes: bool = False,
        force: bool = False,
    ) -> None:
        desk = self.store.get_desk(owner_subject, desk_id)
        sessions = self.store.list_sessions(owner_subject, desk_id)
        for session in sessions:
            if force:
                await self._stop_live_handles(session.id)
            elif session.id in self._ptys and self._ptys[session.id].running:
                raise WorkbenchConflict("工作桌内仍有活动终端会话，请先停止再删除")
            elif session.id in self._turn_tasks and not self._turn_tasks[session.id].done():
                raise WorkbenchConflict("工作桌内仍有执行中会话，请先停止再删除")
            elif session.execution_state in ACTIVE_SESSION_STATES:
                raise WorkbenchConflict("工作桌仍有运行中或等待确认的会话，请先停止再删除")

        if cleanup_worktrees and desk.repo_root:
            paths = {item.worktree_path for item in sessions if item.worktree_path}
            # 全部检查通过再清理，避免第二张脏工作树导致第一张先被删。
            for path in paths:
                await asyncio.to_thread(
                    check_worktree_removal, desk.repo_root, path, discard_changes=discard_changes
                )
            for path in paths:
                await asyncio.to_thread(
                    remove_managed_worktree, desk.repo_root, path, discard_changes=discard_changes
                )
        self.store.delete_desk(owner_subject, desk_id, force=force)
        await self._close_bridges(desk_id=desk_id)

    async def list_desk_worktrees(self, owner_subject: str, desk_id: str) -> list[dict[str, Any]]:
        """仅列出本空间、本主体关联或已解绑的受管工作树。"""
        desk = self.store.get_desk(owner_subject, desk_id)
        if desk.execution_host == "server_hosted" or not desk.repo_root:
            return []
        released = self.store.released_worktrees(owner_subject, desk.repo_root)
        # 收集当前主体全部工作桌中正在引用这些 worktree 的会话，避免跨工作桌误判为孤立
        by_path: dict[str, list[dict[str, str]]] = {}
        for d in self.store.list_desks(owner_subject):
            for s in self.store.list_sessions(owner_subject, d.id):
                if s.worktree_path:
                    key = s.worktree_path
                    by_path.setdefault(key, []).append(
                        {"sessionId": s.id, "deskId": d.id, "title": s.title, "toolId": s.tool_id}
                    )
        raw = await asyncio.to_thread(
            list_managed_worktrees, desk.repo_root, paths=set(by_path) | set(released)
        )
        enriched: list[dict[str, Any]] = []
        for item in raw:
            norm = item["worktree_path"]
            attached = by_path.get(norm, [])
            if not attached and (item.get("unreadable") or released.get(norm) != item["branch"]):
                continue
            enriched.append(
                {
                    **item,
                    "attachedSessions": attached,
                    "orphaned": len(attached) == 0,
                }
            )
        return enriched

    async def prune_orphan_worktrees(
        self,
        owner_subject: str,
        desk_id: str,
        *,
        delete_branches: bool = False,
        force: bool = False,
    ) -> dict[str, list[str]]:
        """安全清理当前代码工作桌仓库中无任何会话引用的孤立受管 Worktree（默认跳过含未提交改动的脏工作树）。"""
        desk = self.store.get_desk(owner_subject, desk_id)
        if desk.execution_host == "server_hosted" or not desk.repo_root:
            return {"removed": [], "skippedDirty": []}
        items = await self.list_desk_worktrees(owner_subject, desk_id)
        removed: list[str] = []
        skipped_dirty: list[str] = []
        for item in items:
            if not item.get("orphaned"):
                continue
            wid = str(item.get("worktree_id") or "")
            if item.get("dirty") and not force:
                skipped_dirty.append(wid)
                continue
            try:
                await asyncio.to_thread(
                    remove_managed_worktree,
                    desk.repo_root,
                    item["worktree_path"],
                    delete_branch=delete_branches,
                    branch_name=item.get("branch") or None,
                    discard_changes=force,
                    lease=self.store.claim_released_worktree(
                        owner_subject, desk.repo_root, item["worktree_path"], item["branch"]
                    ),
                )
                removed.append(wid)
            except (WorkbenchConflict, WorkbenchError, WorkbenchSecurityError):
                skipped_dirty.append(wid)
        return {"removed": removed, "skippedDirty": skipped_dirty}
    # ── Tool Sessions ──────────────────────────────────────────────────────

    async def create_session(
        self,
        *,
        owner_subject: str,
        desk_id: str,
        tool_id: str,
        title: Optional[str] = None,
        create_worktree: bool = True,
        coordinator: bool = False,
        fanout_id: Optional[str] = None,
        start_pty: bool = False,
        cols: int = 120,
        rows: int = 36,
    ) -> ToolSessionRecord:
        desk = self.store.get_desk(owner_subject, desk_id)
        adapter = self.registry.get(tool_id)
        if adapter is None:
            raise WorkbenchError(f"未注册的工具：{tool_id}")

        self._require_tool(adapter.tool_id, adapter.tool_kind, desk)

        if coordinator and (
            desk.kind != "code" or not desk.repo_root or desk.execution_host != "local_sidecar"
            or adapter.tool_kind != "agent_cli" or not create_worktree or fanout_id
        ):
            raise WorkbenchSecurityError("仅本机代码桌的独立助手会话可获授权协调同桌任务")
        wt_path: Optional[str] = None
        wt_branch: Optional[str] = None
        base_commit: Optional[str] = None
        bootstrap_report: Optional[dict[str, Any]] = None
        local_paths: list[str] = []
        session: Optional[ToolSessionRecord] = None
        try:
            if desk.kind == "code" and desk.repo_root and create_worktree and adapter.tool_kind != "interactive":
                managed = await asyncio.to_thread(
                    create_managed_worktree,
                    desk.repo_root,
                    session_hint=adapter.tool_id,
                    base_ref=desk.base_branch or "HEAD",
                )
                wt_path = managed.worktree_path
                wt_branch = managed.branch_name
                base_commit = managed.base_commit
                local_paths.extend(managed.included_files)
                if desk.execution_host == "local_sidecar":
                    bootstrap_report = await asyncio.to_thread(
                        apply_safe_worktree_bootstrap, desk.repo_root, wt_path, included_files=managed.included_files
                    )
                    local_paths.extend(bootstrap_report["linkedSharedDirs"])

            default_view: ViewMode = (
                "browser"
                if adapter.tool_kind == "interactive"
                else ("terminal" if adapter.tool_kind == "terminal" else "structured")
            )
            session = self.store.create_session(
                owner_subject=owner_subject,
                desk_id=desk.id,
                tool_id=adapter.tool_id,
                tool_kind=adapter.tool_kind,
                title=(title or adapter.name).strip() or adapter.name,
                worktree_path=wt_path,
                created_worktree=wt_path is not None,
                local_paths=local_paths,
                coordinator=coordinator,
                fanout_id=fanout_id,
                worktree_branch=wt_branch,
                base_commit=base_commit,
                view_mode=default_view,
            )
            if bootstrap_report and (
                bootstrap_report.get("linkedSharedDirs") or bootstrap_report.get("includedFiles")
            ):
                self.store.append_event(
                    owner_subject=owner_subject,
                    session_id=session.id,
                    event_type="system",
                    payload={
                        "kind": "bootstrap",
                        "configFile": bootstrap_report.get("configFile") or ".worktreeinclude",
                        "linkedSharedDirs": bootstrap_report.get("linkedSharedDirs") or [],
                        "includedFiles": bootstrap_report.get("includedFiles") or [],
                        "hasSetupScript": bool(bootstrap_report.get("hasSetupScript")),
                    },
                )
        except Exception:
            # 会话入库或引导失败时，不能留下占用名额的半成品，或强制删除已有改动。
            try:
                if session is not None:
                    await self._release_unsent(desk, session)
                elif wt_path and wt_branch and desk.repo_root:
                    await asyncio.to_thread(
                        remove_managed_worktree, desk.repo_root, wt_path, delete_branch=True, branch_name=wt_branch,
                    )
            except (WorkbenchError, OSError):
                logging.getLogger(__name__).warning("新建工作树无法安全回收，已保留目录")
            raise
        if start_pty:
            await self._ensure_pty(owner_subject, session, cols=cols, rows=rows)
            session = self.store.get_session(owner_subject, session.id)
        return session

    def get_session_detail(
        self,
        owner_subject: str,
        session_id: str,
        *,
        after_seq: int = 0,
        limit: int = 200,
    ) -> dict[str, Any]:
        session = self.store.get_session(owner_subject, session_id)
        events = self.store.list_events(owner_subject, session_id, after_seq=after_seq, limit=limit)
        annotations = self.store.list_annotations(owner_subject, session_id)
        return {
            "session": {
                **session.to_dict(),
                "ptyActive": bool(session.id in self._ptys and self._ptys[session.id].running),
            },
            "events": [ev.to_dict() for ev in events],
            "annotations": [ann.to_dict() for ann in annotations],
        }

    def read_pty_tail(
        self,
        owner_subject: str,
        session_id: str,
        *,
        max_bytes: int = DEFAULT_PTY_TAIL_BYTES,
    ) -> bytes:
        self.store.get_session(owner_subject, session_id)
        return self.store.read_pty_tail(session_id, max_bytes=max_bytes)

    async def _ensure_pty(
        self,
        owner_subject: str,
        session: ToolSessionRecord,
        *,
        cols: int = 120,
        rows: int = 36,
    ) -> PtyProcess:
        desk = self.store.get_desk(owner_subject, session.desk_id)
        adapter = self.registry.get(session.tool_id)
        if adapter is None:
            raise WorkbenchError(f"未注册的工具：{session.tool_id}")
        self._require_tool(adapter.tool_id, adapter.tool_kind, desk)
        existing = self._ptys.get(session.id)
        if existing is not None:
            if not existing.running:
                raise WorkbenchConflict("上一终端仍在退出，请稍后重试")
            if self.guard.policy.sandbox_required and not existing.isolated:
                raise WorkbenchSecurityError("当前终端不符合新的隔离策略，请重新创建")
            return existing
        cwd = session.worktree_path or desk.working_dir

        async def _on_chunk(chunk: bytes) -> None:
            self.store.append_pty_log(session.id, chunk)
            self._broadcast(
                session.desk_id,
                {
                    "event": "pty.output",
                    "sessionId": session.id,
                    "dataB64": base64.b64encode(chunk).decode("ascii"),
                },
            )

        bridge_env = self._bridge_env_for_session(owner_subject, desk, session)
        proc = await adapter.spawn_interactive_pty(
            cwd=cwd,
            cols=cols,
            rows=rows,
            require_isolation=self.guard.policy.sandbox_required,
            extra_env=bridge_env,
            on_output=_on_chunk,
        )
        self._ptys[session.id] = proc
        self.store.update_session(owner_subject, session.id, execution_state="running")
        self._broadcast(
            session.desk_id,
            {"event": "session.state", "sessionId": session.id, "state": "running"},
        )

        async def _watch_exit() -> None:
            code = await proc.wait()
            if self._ptys.get(session.id) is not proc:
                return
            self._ptys.pop(session.id, None)
            new_state: SessionExecutionState = "finished" if code == 0 else "failed"
            try:
                self.store.update_session(
                    owner_subject,
                    session.id,
                    execution_state=new_state,
                    last_exit_code=code,
                )
            except Exception:
                pass
            self._broadcast(
                session.desk_id,
                {
                    "event": "session.state",
                    "sessionId": session.id,
                    "state": new_state,
                    "exitCode": code,
                },
            )

        asyncio.get_running_loop().create_task(_watch_exit())
        return proc

    async def write_pty(self, owner_subject: str, session_id: str, data: bytes) -> None:
        session = self.store.get_session(owner_subject, session_id)
        proc = await self._ensure_pty(owner_subject, session)
        await proc.write(data)

    def resize_pty(self, owner_subject: str, session_id: str, cols: int, rows: int) -> None:
        self.store.get_session(owner_subject, session_id)
        proc = self._ptys.get(session_id)
        if proc is not None and proc.running:
            proc.resize(cols, rows)

    async def send_prompt(
        self,
        *,
        owner_subject: str,
        session_id: str,
        text: str = "",
        annotation_ids: Sequence[str] = (),
        tainted: bool = False,
        wait: bool = True,
    ) -> dict[str, Any]:
        session = self.store.get_session(owner_subject, session_id)
        desk = self.store.get_desk(owner_subject, session.desk_id)
        adapter = self.registry.get(session.tool_id)
        if adapter is None:
            raise WorkbenchError(f"未注册的工具：{session.tool_id}")
        if session_id in self._turn_tasks and not self._turn_tasks[session_id].done():
            raise WorkbenchConflict("该会话当前有正在执行的回合，请先等待或停止")

        self._require_tool(adapter.tool_id, adapter.tool_kind, desk)

        selected_annotations: list[DiffAnnotationRecord] = []
        if annotation_ids:
            if adapter.tool_kind != "agent_cli":
                raise WorkbenchSecurityError("只允许向结构化助手发送批注")
            all_anns = {a.id: a for a in self.store.list_annotations(owner_subject, session_id)}
            missing = [aid for aid in annotation_ids if aid not in all_anns]
            if missing:
                raise WorkbenchError(f"找不到指定批注：{missing}")
            selected_annotations = [all_anns[aid] for aid in annotation_ids]

        final_prompt = (
            format_annotations_prompt(selected_annotations, extra_instruction=text)
            if selected_annotations
            else text.strip()
        )
        if not final_prompt:
            raise WorkbenchError("发送的指令不能为空")

        # 终端直接执行指令，绝不能将历史文字当作命令的一部分。
        handover_preamble = (
            self._build_handover_preamble(owner_subject, session) if adapter.tool_kind == "agent_cli" else ""
        )
        history_context = ""
        if isinstance(adapter, AcpAgentAdapter):
            history_context = "\n".join(self._recent_context(owner_subject, session))
            tainted = tainted or self.store.session_has_taint(owner_subject, session_id)
        model_prompt = f"{handover_preamble}\n{final_prompt}" if handover_preamble else final_prompt

        turn_id = f"turn_{uuid.uuid4().hex[:16]}"
        if selected_annotations:
            self.store.mark_annotations_status(
                owner_subject,
                session_id,
                [a.id for a in selected_annotations],
                status="sent",
                sent_turn_id=turn_id,
            )

        prompt_ev = self.store.append_event(
            owner_subject=owner_subject,
            session_id=session_id,
            turn_id=turn_id,
            event_type="user_prompt",
            payload={
                "text": final_prompt,
                "annotationIds": [a.id for a in selected_annotations],
            },
            tainted=tainted,
        )
        self.store.update_session(owner_subject, session_id, execution_state="running")
        self._broadcast(
            desk.id,
            {
                "event": "session.event",
                "turnId": turn_id,
                "sessionId": session_id,
                "seq": prompt_ev.seq,
                "eventType": prompt_ev.event_type,
                "payload": prompt_ev.payload,
            },
        )
        self._broadcast(
            desk.id,
            {"event": "session.state", "turnId": turn_id, "sessionId": session_id, "state": "running"},
        )

        cwd = session.worktree_path or desk.working_dir

        async def _on_chunk(chunk: bytes) -> None:
            self.store.append_pty_log(session_id, chunk)
            self._broadcast(
                desk.id,
                {
                    "event": "pty.output",
                    "sessionId": session_id,
                    "dataB64": base64.b64encode(chunk).decode("ascii"),
                },
            )

        async def _on_engine_event(raw_ev: dict[str, Any]) -> None:
            ev_type = str(raw_ev.get("event_type") or "system")
            payload = raw_ev.get("payload")
            if not isinstance(payload, dict):
                return
            stored_ev = self.store.append_event(
                owner_subject=owner_subject,
                session_id=session_id,
                turn_id=turn_id,
                event_type=ev_type,
                payload=payload,
                tainted=tainted,
            )
            self._broadcast(
                desk.id,
                {
                    "event": "session.event",
                    "turnId": turn_id,
                    "sessionId": session_id,
                    "seq": stored_ev.seq,
                    "eventType": stored_ev.event_type,
                    "payload": stored_ev.payload,
                },
            )
            if ev_type == "tool_result" and (
                payload.get("mutatesFiles")
                or str(payload.get("tool") or "").lower() in ("edit", "write", "bash", "shell", "file_change")
            ):
                self._notify_diff(session)

        def _approve_action(kind: str) -> bool:
            # ACP 的自动应答没有人工确认界面，命中确认门一律拒绝。
            self._refresh_policy()
            check = self.guard.check_action(kind, tainted=tainted, pre_authorized=True)
            return check.allowed and not check.requires_confirm

        async def _execute_turn() -> dict[str, Any]:
            try:
                self._require_tool(adapter.tool_id, adapter.tool_kind, desk)
                bridge_env = {} if adapter.tool_id == "builtin" else self._bridge_env_for_session(
                    owner_subject, desk, session
                )
                outcome = await adapter.run_prompt_turn(
                    ToolPromptContext(
                        session_id=session_id,
                        cwd=cwd,
                        prompt=model_prompt,
                        owner_subject=owner_subject,
                        native_session_id=session.native_session_id,
                        require_isolation=self.guard.policy.sandbox_required,
                        extra_env=bridge_env,
                        allow_mcp=self.guard.check_mcp_server(BRIDGE_SERVER_NAME).allowed,
                        approve_action=_approve_action,
                        history_context=history_context,
                        on_event=_on_engine_event,
                    ),
                    on_output=_on_chunk,
                )
            except asyncio.CancelledError:
                self.store.update_session(owner_subject, session_id, execution_state="cancelled")
                self._broadcast(
                    desk.id,
                    {"event": "session.state", "turnId": turn_id, "sessionId": session_id, "state": "cancelled"},
                )
                raise
            except Exception as err:
                err_ev = self.store.append_event(
                    owner_subject=owner_subject,
                    session_id=session_id,
                    turn_id=turn_id,
                    event_type="system",
                    payload={"error": str(err)[:500]},
                )
                self.store.update_session(owner_subject, session_id, execution_state="failed")
                self._broadcast(
                    desk.id,
                    {
                        "event": "session.event",
                        "turnId": turn_id,
                        "sessionId": session_id,
                        "seq": err_ev.seq,
                        "eventType": err_ev.event_type,
                        "payload": err_ev.payload,
                    },
                )
                self._broadcast(
                    desk.id,
                    {"event": "session.state", "turnId": turn_id, "sessionId": session_id, "state": "failed"},
                )
                return {"turnId": turn_id, "state": "failed", "error": str(err)[:500]}

            next_state: SessionExecutionState
            if outcome.rate_limited:
                next_state = "quota_limited"
            elif outcome.state == ExecutionState.FINISHED:
                next_state = "finished"
            elif outcome.state == ExecutionState.CANCELLED:
                next_state = "cancelled"
            else:
                next_state = "failed"

            reply_ev = self.store.append_event(
                owner_subject=owner_subject,
                session_id=session_id,
                turn_id=turn_id,
                event_type="quota" if outcome.rate_limited else "assistant_text",
                payload={
                    "text": outcome.text,
                    "message": outcome.error or outcome.text,
                    "error": outcome.error,
                    "exitCode": outcome.exit_code,
                    "rateLimited": outcome.rate_limited,
                },
                tainted=tainted,
            )
            usage_dict = {
                "input_tokens": outcome.usage.input_tokens,
                "output_tokens": outcome.usage.output_tokens,
                "cost_usd": outcome.usage.cost_usd,
            }
            ref_dict = {
                "backend_id": outcome.ref.backend_id,
                "instance_id": outcome.ref.instance_id,
                "run_id": outcome.ref.run_id,
                "session_id": outcome.ref.session_id,
                "turn_id": turn_id,
            }
            updated = self.store.update_session(
                owner_subject,
                session_id,
                native_session_id=outcome.native_session_id,
                execution_state=next_state,
                execution_ref=ref_dict,
                usage=usage_dict,
                last_exit_code=outcome.exit_code,
            )
            self._broadcast(
                desk.id,
                {
                    "event": "session.event",
                    "turnId": turn_id,
                    "sessionId": session_id,
                    "seq": reply_ev.seq,
                    "eventType": reply_ev.event_type,
                    "payload": reply_ev.payload,
                },
            )
            self._broadcast(
                desk.id,
                {
                    "event": "session.state",
                    "turnId": turn_id,
                    "sessionId": session_id,
                    "state": next_state,
                    "exitCode": outcome.exit_code,
                    "usage": usage_dict,
                },
            )
            if updated.worktree_path:
                try:
                    snap = await asyncio.to_thread(
                        collect_worktree_diff,
                        updated.worktree_path,
                        base_commit=updated.base_commit,
                    )
                    self._broadcast(
                        desk.id,
                        {
                            "event": "diff.dirty",
                            "deskId": desk.id,
                            "sessionId": session_id,
                            "changedFiles": len(snap.files),
                            "additions": snap.total_additions,
                            "deletions": snap.total_deletions,
                        },
                    )
                except Exception:
                    pass
            return {
                "turnId": turn_id,
                "state": next_state,
                "text": outcome.text,
                "error": outcome.error,
                "exitCode": outcome.exit_code,
                "rateLimited": outcome.rate_limited,
                "session": updated.to_dict(),
            }

        task: asyncio.Task[Any] = asyncio.get_running_loop().create_task(_execute_turn())
        self._turn_tasks[session_id] = task
        task.add_done_callback(
            lambda t: self._turn_tasks.pop(session_id, None) if self._turn_tasks.get(session_id) is t else None
        )
        if not wait:
            return {"turnId": turn_id, "state": "running", "sessionId": session_id}
        return await task

    async def handover_session(
        self,
        *,
        owner_subject: str,
        session_id: str,
        target_tool_id: str,
        title: Optional[str] = None,
        note: str = "",
    ) -> ToolSessionRecord:
        """额度耗尽或人工换引擎：在同一工作树与分支上创建新工具会话并写入交接摘要。"""
        source = self.store.get_session(owner_subject, session_id)
        desk = self.store.get_desk(owner_subject, source.desk_id)
        target_adapter = self.registry.get(target_tool_id)
        if target_adapter is None:
            raise WorkbenchError(f"目标工具未注册：{target_tool_id}")
        if target_adapter.tool_kind != "agent_cli":
            raise WorkbenchSecurityError("交接目标必须是结构化助手，不能向终端传递历史对话")
        self._require_tool(target_adapter.tool_id, target_adapter.tool_kind, desk)

        # 避免双写入者争抢同一 worktree：交接前停止原会话活动句柄
        await self._stop_live_handles(source.id)

        diff_summary = ""
        if source.worktree_path:
            try:
                snap = await asyncio.to_thread(
                    collect_worktree_diff, source.worktree_path, base_commit=source.base_commit
                )
                diff_summary = f"已改动 {len(snap.files)} 个文件（+{snap.total_additions}/-{snap.total_deletions}）"
            except Exception:
                diff_summary = ""

        # 提取原会话最近 4 条用户/助手摘录（经 DLP 脱敏），让接手引擎无缝衔接上下文
        recent_context = self._recent_context(owner_subject, source)

        next_title = (title or f"{target_adapter.name}（接手 {source.title}）").strip()
        new_session = self.store.create_session(
            owner_subject=owner_subject,
            desk_id=desk.id,
            tool_id=target_adapter.tool_id,
            tool_kind=target_adapter.tool_kind,
            title=next_title,
            worktree_path=source.worktree_path,
            worktree_branch=source.worktree_branch,
            base_commit=source.base_commit,
            view_mode="structured",
            source_session_id=source.id,
        )
        self.store.append_event(
            owner_subject=owner_subject,
            session_id=new_session.id,
            event_type="system",
            tainted=self.store.session_has_taint(owner_subject, source.id),
            payload={
                "kind": "handover",
                "fromSessionId": source.id,
                "fromToolId": source.tool_id,
                "branch": source.worktree_branch,
                "diffSummary": diff_summary,
                "note": self.guard.redact_for_audit(note.strip()),
                "recentContext": recent_context,
            },
        )
        return new_session

    async def _stop_live_handles(self, session_id: str, *, interrupt_only: bool = False) -> None:
        proc = self._ptys.get(session_id)
        if proc is not None:
            if interrupt_only:
                proc.interrupt()
            else:
                await proc.terminate()
                self._ptys.pop(session_id, None)
        task = self._turn_tasks.get(session_id)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
            self._turn_tasks.pop(session_id, None)

    async def stop_session(
        self, owner_subject: str, session_id: str, *, interrupt_only: bool = False
    ) -> ToolSessionRecord:
        session = self.store.get_session(owner_subject, session_id)
        await self._stop_live_handles(session_id, interrupt_only=interrupt_only)
        next_state: SessionExecutionState = "idle" if interrupt_only else "cancelled"
        updated = self.store.update_session(owner_subject, session_id, execution_state=next_state)
        self._broadcast(
            session.desk_id,
            {"event": "session.state", "sessionId": session_id, "state": next_state},
        )
        return updated

    async def delete_session(
        self,
        owner_subject: str,
        session_id: str,
        *,
        cleanup_worktree: bool = False,
        discard_changes: bool = False,
        delete_branch: bool = False,
        force: bool = False,
    ) -> None:
        session = self.store.get_session(owner_subject, session_id)
        desk = self.store.get_desk(owner_subject, session.desk_id)
        if force:
            await self._stop_live_handles(session_id)
        elif session.execution_state in ACTIVE_SESSION_STATES:
            raise WorkbenchConflict("会话仍在运行或等待确认，请先停止再删除")
        if cleanup_worktree and desk.repo_root and session.worktree_path:
            # 若同一工作桌还有其他会话（例如交接后）共用该 worktree，则保留目录不误删
            remaining = self.store.list_sessions(owner_subject, desk.id)
            still_used = any(s.id != session_id and s.worktree_path == session.worktree_path for s in remaining)
            if not still_used:
                await asyncio.to_thread(
                    remove_managed_worktree,
                    desk.repo_root,
                    session.worktree_path,
                    delete_branch=delete_branch,
                    branch_name=session.worktree_branch,
                    discard_changes=discard_changes,
                )
        self.store.delete_session(owner_subject, session_id, force=force)
        await self._close_bridges(source_session_id=session_id)

    # ── Diff & Annotations ─────────────────────────────────────────────────

    async def get_session_diff(self, owner_subject: str, session_id: str) -> dict[str, Any]:
        session = self.store.get_session(owner_subject, session_id)
        desk = self.store.get_desk(owner_subject, session.desk_id)
        target_dir = session.worktree_path or desk.repo_root
        if not target_dir:
            raise WorkbenchError("当前会话未绑定 Git 仓库或工作树，没有代码 Diff")

        snapshot = await asyncio.to_thread(
            collect_worktree_diff, target_dir, base_commit=session.base_commit
        )
        existing = self.store.list_annotations(owner_subject, session_id)
        outdated_ids = reconcile_annotations(snapshot, existing)
        if outdated_ids:
            self.store.mark_annotations_status(
                owner_subject, session_id, outdated_ids, status="outdated"
            )
        return {
            "diff": snapshot.to_dict(),
            "outdatedAnnotationIds": outdated_ids,
        }

    def list_annotations(
        self, owner_subject: str, session_id: str, *, status: Optional[AnnotationStatus] = None
    ) -> list[DiffAnnotationRecord]:
        return self.store.list_annotations(owner_subject, session_id, status=status)

    def create_annotation(
        self,
        *,
        owner_subject: str,
        session_id: str,
        file_path: str,
        side: AnnotationSide,
        start_line: int,
        end_line: int,
        line_snippet: str,
        comment: str,
    ) -> DiffAnnotationRecord:
        return self.store.create_annotation(
            owner_subject=owner_subject,
            session_id=session_id,
            file_path=file_path,
            side=side,
            start_line=start_line,
            end_line=end_line,
            line_snippet=line_snippet,
            comment=comment,
        )

    def update_annotation(
        self,
        owner_subject: str,
        annotation_id: str,
        *,
        comment: Optional[str] = None,
        status: Optional[AnnotationStatus] = None,
    ) -> DiffAnnotationRecord:
        return self.store.update_annotation(
            owner_subject, annotation_id, comment=comment, status=status
        )

    def delete_annotation(self, owner_subject: str, annotation_id: str) -> None:
        self.store.delete_annotation(owner_subject, annotation_id)

    # ── Staging Bundle（可验证成果暂存包） ──────────────────────────────────

    async def create_staging_bundle(
        self,
        *,
        owner_subject: str,
        desk_id: str,
        source_session_id: Optional[str] = None,
        summary: str = "",
        verify_command: Optional[str] = None,
        selected_items: Sequence[str] = (),
    ) -> StagingBundleRecord:
        desk = self.store.get_desk(owner_subject, desk_id)
        session: Optional[ToolSessionRecord] = None
        if source_session_id:
            session = self.store.get_session(owner_subject, source_session_id)
            if session.desk_id != desk.id:
                raise WorkbenchError("来源会话不属于当前工作桌")

        target_dir = (session.worktree_path if session else None) or desk.repo_root
        branch_name = session.worktree_branch if session else None
        head_commit: Optional[str] = None
        diff_stat: Optional[dict[str, Any]] = None

        if target_dir:
            status = await asyncio.to_thread(worktree_status, target_dir)
            branch_name = branch_name or status["branch"]
            head_commit = status["head_commit"]
            snap = await asyncio.to_thread(
                collect_worktree_diff,
                target_dir,
                base_commit=session.base_commit if session else None,
            )
            diff_stat = {
                "files": len(snap.files),
                "additions": snap.total_additions,
                "deletions": snap.total_deletions,
                "paths": [f.path for f in snap.files[:50]],
                "truncated": snap.truncated,
            }

        evidence: list[dict[str, Any]] = []
        if verify_command and verify_command.strip():
            self._require_tool("terminal", "terminal", desk)
            runner = PtyTerminalAdapter()
            outcome = await runner.run_prompt_turn(
                ToolPromptContext(
                    session_id=source_session_id or desk.id,
                    cwd=target_dir or desk.working_dir,
                    prompt=verify_command.strip(),
                    require_isolation=self.guard.policy.sandbox_required,
                )
            )
            evidence.append(
                {
                    "evidence_id": f"ev_{uuid.uuid4().hex[:12]}",
                    "kind": "command",
                    "command": self.guard.redact_for_audit(verify_command.strip()),
                    "verdict": "passed" if outcome.exit_code == 0 else "failed",
                    "exit_code": outcome.exit_code,
                    "summary": self.guard.redact_for_audit(outcome.text[-1000:]),
                    "observed_at": time.time(),
                    "verified_revision": head_commit or "",
                }
            )

        return self.store.create_staging_bundle(
            owner_subject=owner_subject,
            desk_id=desk.id,
            source_session_id=source_session_id,
            summary=summary,
            branch_name=branch_name,
            head_commit=head_commit,
            diff_stat=diff_stat,
            evidence=evidence,
            selected_items=selected_items,
        )

    # ── Phase 8: Worktree 引导（vorto.yaml / orca.yaml）、外部 IDE、GitOps 与 Fleet 看板 ──

    def list_external_ides(self) -> list[dict[str, Any]]:
        return list_external_ides()

    async def get_desk_bootstrap(self, owner_subject: str, desk_id: str) -> dict[str, Any]:
        desk = self.store.get_desk(owner_subject, desk_id)
        if desk.execution_host == "server_hosted" or not desk.repo_root:
            return {
                "repoRoot": "",
                "configFile": None,
                "hasConfig": False,
                "setupScript": "",
                "archiveScript": "",
                "hasSetupScript": False,
                "hasArchiveScript": False,
                "scriptHash": "",
                "startupPolicy": "manual",
                "sharedDirectories": [],
                "includedFiles": [],
                "defaultTabs": [],
                "warnings": [],
                "trusted": False,
                "trustedBy": "",
                "trustedAt": None,
            }
        spec = await asyncio.to_thread(inspect_repo_bootstrap, desk.repo_root)
        trust = self.store.get_repo_bootstrap_trust(spec.repo_root)
        is_trusted = bool(
            spec.script_hash
            and trust is not None
            and trust.get("scriptHash") == spec.script_hash
        )
        return spec.to_dict(
            trusted=is_trusted,
            trusted_by=str(trust.get("trustedBy") or "") if is_trusted and trust else "",
            trusted_at=trust.get("trustedAt") if is_trusted and trust else None,
        )

    async def set_desk_bootstrap_trust(
        self,
        *,
        owner_subject: str,
        desk_id: str,
        script_hash: str,
        trusted: bool,
        actor_id: str,
    ) -> dict[str, Any]:
        desk = self.store.get_desk(owner_subject, desk_id)
        if desk.execution_host == "server_hosted" or not desk.repo_root:
            raise WorkbenchSecurityError("仅本机代码工作桌支持仓库引导脚本信任管理")
        spec = await asyncio.to_thread(inspect_repo_bootstrap, desk.repo_root)
        if trusted:
            if not spec.script_hash:
                raise WorkbenchError("当前仓库没有需要信任的引导脚本")
            if script_hash.strip() != spec.script_hash:
                raise WorkbenchConflict("仓库引导脚本已发生变化，请刷新后重新核对脚本内容再授权")
            saved = self.store.set_repo_bootstrap_trust(
                spec.repo_root, script_hash=spec.script_hash, trusted_by=actor_id
            )
            self.store.append_audit(
                owner_subject=owner_subject,
                org_id=desk.org_id or "local",
                action="repo_bootstrap_trusted",
                desk_id=desk.id,
                resource_ref=f"bootstrap:{spec.config_file or 'yaml'}",
                metadata={"script_hash": spec.script_hash[:16]},
            )
            return spec.to_dict(
                trusted=True,
                trusted_by=saved["trustedBy"],
                trusted_at=saved["trustedAt"],
            )
        self.store.revoke_repo_bootstrap_trust(spec.repo_root)
        self.store.append_audit(
            owner_subject=owner_subject,
            org_id=desk.org_id or "local",
            action="repo_bootstrap_revoked",
            desk_id=desk.id,
            resource_ref=f"bootstrap:{spec.config_file or 'yaml'}",
            metadata={},
        )
        return spec.to_dict(trusted=False)

    def _with_worktree(
        self,
        desk: DeskRecord,
        session: ToolSessionRecord,
        operation: Callable[[str, tuple[str, ...]], dict[str, Any]],
    ) -> dict[str, Any]:
        """工作线程中串行校验和执行，不能在主事件循环内等待 Git 互斥锁。"""
        path, branch = session.worktree_path, session.worktree_branch
        if desk.execution_host != "local_sidecar" or not desk.repo_root or not path or not branch:
            raise WorkbenchSecurityError("此操作需要本机受管隔离工作树")
        with locked_managed_worktree(desk.repo_root, path, branch):
            local_paths = self.store.worktree_local_paths(desk.owner_subject, session, desk.repo_root)
            return operation(path, local_paths)

    def _notify_diff(self, session: ToolSessionRecord) -> None:
        self._broadcast(session.desk_id, {
            "event": "diff.dirty", "deskId": session.desk_id, "sessionId": session.id,
        })

    async def run_session_bootstrap(self, owner_subject: str, session_id: str) -> dict[str, Any]:
        session = self.store.get_session(owner_subject, session_id)
        desk = self.store.get_desk(owner_subject, session.desk_id)
        if desk.execution_host == "server_hosted" or not desk.repo_root:
            raise WorkbenchSecurityError("服务器轻量托管模式不支持执行本地仓库引导脚本")
        target_dir = session.worktree_path
        if not target_dir:
            raise WorkbenchSecurityError("引导脚本只能在受管隔离工作树中运行")
        self._require_tool("terminal", "terminal", desk)
        repo_root = desk.repo_root
        spec = await asyncio.to_thread(inspect_repo_bootstrap, repo_root)
        if spec.invalid_scripts:
            raise WorkbenchError("引导脚本无效或超长，已停止执行")
        if spec.setup_script.strip():
            trust = self.store.get_repo_bootstrap_trust(spec.repo_root)
            if trust is None or trust.get("scriptHash") != spec.script_hash:
                raise WorkbenchSecurityError("该仓库引导脚本尚未获批或内容已变更，请先核对脚本内容并信任后再执行")

        def apply_bootstrap(path: str, _: tuple[str, ...]) -> dict[str, Any]:
            report = apply_safe_worktree_bootstrap(repo_root, path)
            self.store.worktree_local_paths(
                owner_subject, session, repo_root, add=report["linkedSharedDirs"]
            )
            if report["scriptHash"] != spec.script_hash:
                raise WorkbenchConflict("引导脚本内容已变化，请刷新后重新核对")
            return report

        safe_res = await asyncio.to_thread(self._with_worktree, desk, session, apply_bootstrap)
        if not spec.setup_script.strip():
            self._notify_diff(session)
            return {
                "ranScript": False,
                "exitCode": 0,
                "output": "",
                "durationMs": 0,
                **safe_res,
            }
        trust = self.store.get_repo_bootstrap_trust(spec.repo_root)
        if trust is None or trust.get("scriptHash") != spec.script_hash:
            raise WorkbenchSecurityError(
                "该仓库引导脚本尚未获批或内容已变更，请先核对脚本内容并信任后再执行"
            )

        started = time.time()
        runner = PtyTerminalAdapter()
        outcome = await runner.run_prompt_turn(
            ToolPromptContext(
                session_id=session.id,
                cwd=target_dir,
                prompt=spec.setup_script,
                require_isolation=self.guard.policy.sandbox_required,
            )
        )
        duration_ms = int((time.time() - started) * 1000)
        redacted_output = self.guard.redact_for_audit(outcome.text[-4000:])
        self.store.append_event(
            owner_subject=owner_subject,
            session_id=session.id,
            event_type="system",
            payload={
                "kind": "bootstrap_script",
                "configFile": spec.config_file or "vorto.yaml",
                "exitCode": outcome.exit_code,
                "durationMs": duration_ms,
                "output": redacted_output[-1000:],
            },
        )
        self.store.append_audit(
            owner_subject=owner_subject,
            org_id=desk.org_id or "local",
            action="repo_bootstrap_ran",
            desk_id=desk.id,
            resource_ref=f"session:{session.id}",
            metadata={"exit_code": outcome.exit_code, "duration_ms": duration_ms},
        )
        self._notify_diff(session)
        return {
            "ranScript": True,
            "exitCode": outcome.exit_code,
            "output": redacted_output,
            "durationMs": duration_ms,
            **safe_res,
        }

    async def open_session_in_ide(
        self, owner_subject: str, session_id: str, *, ide_id: str
    ) -> dict[str, Any]:
        session = self.store.get_session(owner_subject, session_id)
        desk = self.store.get_desk(owner_subject, session.desk_id)
        if desk.execution_host == "server_hosted":
            raise WorkbenchSecurityError("服务器轻量托管模式不支持唤起本机外部 IDE")
        target_dir = session.worktree_path or desk.working_dir
        res = await asyncio.to_thread(launch_external_ide, ide_id, target_dir)
        self.store.append_audit(
            owner_subject=owner_subject,
            org_id=desk.org_id or "local",
            action="ide_opened",
            desk_id=desk.id,
            resource_ref=f"ide:{res['ideId']}",
            metadata={"session_id": session.id},
        )
        return res

    async def git_status_session(
        self, owner_subject: str, session_id: str, *, include_pr: bool = True
    ) -> dict[str, Any]:
        session = self.store.get_session(owner_subject, session_id)
        desk = self.store.get_desk(owner_subject, session.desk_id)
        if desk.execution_host == "server_hosted":
            raise WorkbenchSecurityError("服务器轻量托管模式不开放本地 Git 仓库操作")
        return await asyncio.to_thread(
            self._with_worktree, desk, session,
            lambda path, local: inspect_worktree_git(
                path, base_commit=session.base_commit, include_pr=include_pr, excluded_paths=local
            ),
        )

    async def git_commit_session(
        self,
        owner_subject: str,
        session_id: str,
        *,
        message: str,
        paths: Sequence[str] = (),
        stage_all: bool = True,
        expected_paths: Optional[Sequence[str]] = None,
    ) -> dict[str, Any]:
        session = self.store.get_session(owner_subject, session_id)
        desk = self.store.get_desk(owner_subject, session.desk_id)
        if desk.execution_host == "server_hosted":
            raise WorkbenchSecurityError("服务器轻量托管模式不开放本地 Git 提交")
        res = await asyncio.to_thread(
            self._with_worktree, desk, session,
            lambda path, local: commit_worktree_changes(
                path, message=message, paths=paths, stage_all=stage_all,
                excluded_paths=local, expected_paths=expected_paths,
            ),
        )
        self.store.append_audit(
            owner_subject=owner_subject,
            org_id=desk.org_id or "local",
            action="git_committed",
            desk_id=desk.id,
            resource_ref=f"commit:{res['headCommit'][:12]}",
            metadata={"branch": res["branch"], "files": res["committedCount"]},
        )
        self._notify_diff(session)
        return res

    async def git_push_session(
        self,
        owner_subject: str,
        session_id: str,
        *,
        remote: str = "origin",
        confirmed: bool = False,
        expected_branch: str = "",
        expected_head: str = "",
        expected_remote_url: str = "",
        tainted: bool = False,
    ) -> dict[str, Any]:
        session = self.store.get_session(owner_subject, session_id)
        desk = self.store.get_desk(owner_subject, session.desk_id)
        if desk.execution_host == "server_hosted":
            raise WorkbenchSecurityError("服务器轻量托管模式不开放本地 Git 推送")
        target_dir = session.worktree_path
        if not target_dir:
            raise WorkbenchError("仅受管隔离 Worktree 会话支持工作台内推送分支")
        self._require_tool("terminal", "terminal", desk)
        gate = self.guard.check_action("git_push", tainted=tainted, pre_authorized=False)
        if not gate.allowed:
            raise WorkbenchSecurityError(gate.reason)
        if gate.requires_confirm and not confirmed:
            raise WorkbenchConflict("高危动作需要人工显式确认后才能执行 git push（confirmed=true）")

        if not expected_head or not expected_remote_url or expected_branch != session.worktree_branch:
            raise WorkbenchConflict("推送目标未确认或已变化，请刷新后重新核对")
        res = await asyncio.to_thread(
            self._with_worktree, desk, session,
            lambda path, _: push_worktree_branch(
                path, remote=remote, expected_branch=expected_branch, expected_head=expected_head,
                expected_remote_url=expected_remote_url,
            ),
        )
        self.store.append_audit(
            owner_subject=owner_subject,
            org_id=desk.org_id or "local",
            action="git_pushed",
            desk_id=desk.id,
            resource_ref=f"branch:{res['branch']}",
            metadata={"remote": res["remote"], "head": res["headCommit"][:12]},
        )
        return res

    async def git_create_pr_session(
        self,
        owner_subject: str,
        session_id: str,
        *,
        title: str,
        body: str = "",
        base_branch: Optional[str] = None,
        draft: bool = False,
        staging_bundle_id: Optional[str] = None,
        confirmed: bool = False,
        expected_branch: str = "",
        expected_head: str = "",
        expected_remote_url: str = "",
        tainted: bool = False,
    ) -> dict[str, Any]:
        session = self.store.get_session(owner_subject, session_id)
        desk = self.store.get_desk(owner_subject, session.desk_id)
        if desk.execution_host == "server_hosted":
            raise WorkbenchSecurityError("服务器轻量托管模式不开放本地 PR 创建")
        target_dir = session.worktree_path
        if not target_dir:
            raise WorkbenchError("仅受管隔离 Worktree 会话支持工作台内发起 PR")
        self._require_tool("terminal", "terminal", desk)
        gate = self.guard.check_action("external_http_write", tainted=tainted, pre_authorized=False)
        if not gate.allowed:
            raise WorkbenchSecurityError(gate.reason)
        if gate.requires_confirm and not confirmed:
            raise WorkbenchConflict("创建远端 Pull Request 需要人工显式确认（confirmed=true）")

        if not expected_head or not expected_remote_url or expected_branch != session.worktree_branch:
            raise WorkbenchConflict("PR 来源未确认或已变化，请刷新后重新核对")
        original = None
        if staging_bundle_id:
            original = self.store.get_staging_bundle(owner_subject, staging_bundle_id)
            if (
                original.desk_id != desk.id or original.source_session_id != session_id
                or original.branch_name != expected_branch or original.head_commit != expected_head
                or original.push_state != "draft"
            ):
                raise WorkbenchConflict("交付包与当前会话、分支或提交不匹配，请重新生成")

        res = await asyncio.to_thread(
            self._with_worktree, desk, session,
            lambda path, _: create_worktree_pr(
                path, title=title, body=body, base_branch=base_branch or desk.base_branch, draft=draft,
                expected_branch=expected_branch, expected_head=expected_head, expected_remote_url=expected_remote_url,
            ),
        )
        updated_bundle: Optional[dict[str, Any]] = None
        if original:
            try:
                if not res.get("url"):
                    raise WorkbenchError("未获得 PR 地址")
                bundle = self.store.update_staging_bundle(
                    owner_subject, original.id, expected_bundle=original,
                    push_state="pushed_pr", pushed_ref=res["url"],
                )
                updated_bundle = bundle.to_dict()
            except (WorkbenchError, WorkbenchNotFound):
                # 已有远端副作用，不能把回填冲突当作创建失败让客户端重复开 PR。
                res["bundleWarning"] = "PR 已创建，但交付包未回填。请核对现有 PR，勿重复创建。"
        self.store.append_audit(
            owner_subject=owner_subject,
            org_id=desk.org_id or "local",
            action="pr_created",
            desk_id=desk.id,
            resource_ref=res.get("url") or f"branch:{res['branch']}",
            metadata={"draft": draft, "number": res.get("number")},
        )
        return {**res, "bundle": updated_bundle}

    async def get_fleet_overview(
        self,
        owner_subject: str,
        *,
        execution_host: Optional[ExecutionHost] = None,
    ) -> dict[str, Any]:
        """个人工作台 Fleet 舰队总览（聚合全部活跃工作桌/会话的状态、等待确认、改动与用量）。"""
        desks = self.store.list_desks(owner_subject, status="active")
        if execution_host is not None:
            desks = [d for d in desks if d.execution_host == execution_host]

        lane_order = {"attention": 0, "running": 1, "review": 2, "idle": 3}
        counts = {"attention": 0, "running": 0, "review": 0, "idle": 0}
        total_in = 0
        total_out = 0
        total_cost = 0.0
        cards: list[dict[str, Any]] = []

        for desk in desks:
            sessions = self.store.list_sessions(owner_subject, desk.id)
            for sess in sessions:
                anns = self.store.list_annotations(owner_subject, sess.id)
                open_anns = sum(1 for a in anns if a.status == "open")

                wt_dirty = False
                changed_files = 0
                if (
                    desk.execution_host == "local_sidecar"
                    and sess.worktree_path
                    and Path(sess.worktree_path).is_dir()
                ):
                    try:
                        st = await asyncio.to_thread(worktree_status, sess.worktree_path)
                        wt_dirty = bool(st.get("dirty"))
                        changed_files = int(st.get("staged", 0)) + int(st.get("unstaged", 0)) + int(st.get("untracked", 0))
                    except Exception:
                        pass

                usage = sess.usage or {}
                in_tok = usage.get("input_tokens")
                out_tok = usage.get("output_tokens")
                cost_val = usage.get("cost_usd")
                if isinstance(in_tok, int):
                    total_in += in_tok
                if isinstance(out_tok, int):
                    total_out += out_tok
                if isinstance(cost_val, (int, float)) and not isinstance(cost_val, bool):
                    total_cost += float(cost_val)

                if sess.execution_state in ("waiting_user", "quota_limited", "failed"):
                    lane = "attention"
                elif sess.execution_state in ("running", "queued"):
                    lane = "running"
                elif sess.execution_state in ("idle", "finished") and (
                    wt_dirty or open_anns > 0 or (sess.execution_state == "finished" and sess.native_session_id)
                ):
                    lane = "review"
                else:
                    lane = "idle"
                counts[lane] += 1

                latest_snippet = ""
                try:
                    recent = self.store.list_recent_events(owner_subject, sess.id, limit=6)
                    for ev in reversed(recent):
                        if ev.event_type in ("quota", "assistant_text", "system", "tool_result"):
                            txt = str(
                                ev.payload.get("error")
                                or ev.payload.get("message")
                                or ev.payload.get("text")
                                or ev.payload.get("summary")
                                or ""
                            ).strip()
                            if txt:
                                latest_snippet = self.guard.redact_for_audit(txt)[:160]
                                break
                except Exception:
                    pass

                cards.append(
                    {
                        "deskId": desk.id,
                        "deskTitle": desk.title,
                        "deskKind": desk.kind,
                        "executionHost": desk.execution_host,
                        "linkedWorkId": desk.linked_work_id,
                        "sessionId": sess.id,
                        "sessionTitle": sess.title,
                        "toolId": sess.tool_id,
                        "toolKind": sess.tool_kind,
                        "executionState": sess.execution_state,
                        "lane": lane,
                        "branch": sess.worktree_branch or desk.base_branch or "",
                        "openAnnotations": open_anns,
                        "worktreeDirty": wt_dirty,
                        "changedFiles": changed_files,
                        "usage": usage,
                        "latestSnippet": latest_snippet,
                        "updatedAt": sess.updated_at,
                    }
                )

        cards.sort(key=lambda c: (lane_order.get(c["lane"], 9), -float(c["updatedAt"])))
        return {
            "summary": {
                "activeDesks": len(desks),
                "totalSessions": len(cards),
                "attentionCount": counts["attention"],
                "runningCount": counts["running"],
                "reviewCount": counts["review"],
                "idleCount": counts["idle"],
                "totalInputTokens": total_in,
                "totalOutputTokens": total_out,
                "totalCostUsd": round(total_cost, 6),
            },
            "sessions": cards,
        }

    # ── Phase 9: Worktree 文件树/快速编辑 & Coordinator Fan-out 并行派发 ─────

    MAX_FANOUT_WORKERS_PER_DESK = WorkbenchStore.MAX_FANOUT_WORKERS_PER_DESK

    async def list_session_files(
        self,
        owner_subject: str,
        session_id: str,
        *,
        subdir: str = "",
        query: str = "",
        limit: int = 500,
    ) -> dict[str, Any]:
        session = self.store.get_session(owner_subject, session_id)
        desk = self.store.get_desk(owner_subject, session.desk_id)
        return await asyncio.to_thread(
            self._with_worktree, desk, session,
            lambda root, _: list_worktree_files(root, subdir=subdir, query=query, limit=limit),
        )

    async def read_session_file(
        self, owner_subject: str, session_id: str, *, path: str
    ) -> dict[str, Any]:
        session = self.store.get_session(owner_subject, session_id)
        desk = self.store.get_desk(owner_subject, session.desk_id)
        return await asyncio.to_thread(
            self._with_worktree, desk, session, lambda root, _: read_worktree_file(root, path),
        )

    async def write_session_file(
        self,
        owner_subject: str,
        session_id: str,
        *,
        path: str,
        content: str,
        expected_sha256: Optional[str] = None,
    ) -> dict[str, Any]:
        session = self.store.get_session(owner_subject, session_id)
        desk = self.store.get_desk(owner_subject, session.desk_id)
        res = await asyncio.to_thread(
            self._with_worktree, desk, session,
            lambda root, _: write_worktree_file(root, path, content=content, expected_sha256=expected_sha256),
        )
        self.store.append_audit(
            owner_subject=owner_subject,
            org_id=desk.org_id or "local",
            action="worktree_file_edited",
            desk_id=desk.id,
            resource_ref=f"file:{res['path']}",
            metadata={"session_id": session.id, "size": res["size"]},
        )
        self._notify_diff(session)
        return res

    def _fanout_reply(
        self, desk: DeskRecord, request_id: str, outcomes: Sequence[dict[str, Any]], count: int,
    ) -> dict[str, Any]:
        current = {s.id: s for s in self.store.list_sessions(desk.owner_subject, desk.id)}
        spawned, failed = [], []
        for item in outcomes:
            if not item.get("turnId"):
                failed.append(item)
                continue
            session = current.get(item["sessionId"])
            if session is None:
                # 既有请求中的任务被用户删除后也不能重复启动。
                spawned.append({**item, "state": "deleted"})
            else:
                spawned.append({
                    **item, "session": session.to_dict(), "toolId": session.tool_id,
                    "title": session.title, "branch": session.worktree_branch,
                    "state": session.execution_state,
                })
        # 进程意外退出时最后一项可能已经受理，缺少回执的任务绝不静默重放。
        for index in range(len(outcomes), count):
            failed.append({"taskIndex": index, "retryable": False, "detail": "受理状态未知，请核对工作桌"})
        return {"requestId": request_id, "spawned": spawned, "failed": failed}

    async def _release_unsent(self, desk: DeskRecord, session: ToolSessionRecord) -> bool:
        """只清理本次新建、没有收到过指令且仍在原始版本的空闲工作树。"""
        try:
            current = self.store.get_session(desk.owner_subject, session.id)
            if current.execution_state != "idle" or any(
                event.event_type == "user_prompt"
                for event in self.store.list_events(desk.owner_subject, session.id)
            ):
                return False
            def cleanup_status(path: str, local: tuple[str, ...]) -> dict[str, Any]:
                status = worktree_status(path)
                if local and desk.repo_root and status["head_commit"] == session.base_commit:
                    if status["staged"] or status["unstaged"]:
                        return status
                    detach_unused_bootstrap_links(Path(desk.repo_root), Path(path), local)
                    return worktree_status(path)
                return status

            status = await asyncio.to_thread(self._with_worktree, desk, session, cleanup_status)
            if status["dirty"] or status["head_commit"] != session.base_commit:
                return False
            await self.delete_session(desk.owner_subject, session.id, cleanup_worktree=True, delete_branch=True)
            return True
        except (ValueError, WorkbenchNotFound, OSError):
            return False

    async def fanout_desk_workers(
        self, *, owner_subject: str, desk_id: str, tasks: Sequence[Mapping[str, Any]],
        request_id: Optional[str] = None, source_session_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """先为整批任务预留并核对隔离工作树，再逐项受理并保存回执。"""
        desk = self.store.get_desk(owner_subject, desk_id)
        if desk.kind != "code" or not desk.repo_root or desk.execution_host != "local_sidecar":
            raise WorkbenchSecurityError("并行任务需要本机代码桌和独立工作树")
        if not tasks or len(tasks) > 4:
            raise WorkbenchError("单次并行派发任务数须在 1 到 4 之间")
        key = request_id if request_id is not None else uuid.uuid4().hex
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", key):
            raise WorkbenchError("无效的任务请求编号")

        repo_root = desk.repo_root

        def check_source() -> None:
            if self._closing:
                raise WorkbenchConflict("工作台正在关闭，已停止派发")
            if source_session_id is None:
                return
            self._refresh_policy()
            if not self.guard.check_mcp_server(BRIDGE_SERVER_NAME).allowed:
                raise WorkbenchSecurityError("桥接权限已撤销")
            source = self.store.get_session(owner_subject, source_session_id)
            self.store.worktree_local_paths(owner_subject, source, repo_root)
            if source.desk_id != desk.id or not self.store.is_coordinator(owner_subject, source.id):
                raise WorkbenchSecurityError("当前会话没有同桌协调权限")

        check_source()
        validated: list[tuple[str, str, str]] = []
        for idx, item in enumerate(tasks):
            tid = str(item.get("toolId") or "").strip()
            prompt = str(item.get("prompt") or "").strip()
            title = str(item.get("title") or "").strip()[:120]
            if item.get("createWorktree", True) is not True:
                raise WorkbenchSecurityError("每个并行任务都必须使用独立工作树")
            if not tid or not prompt or len(prompt) > 16000:
                raise WorkbenchError(f"第 {idx + 1} 个子任务引擎或指令内容无效")
            adapter = self.registry.get(tid)
            if adapter is None or adapter.tool_kind != "agent_cli":
                raise WorkbenchError("并行派发仅支持已注册的助手引擎")
            self._require_tool(adapter.tool_id, adapter.tool_kind, desk)
            validated.append((adapter.tool_id, title or f"{adapter.name} #{idx + 1}", prompt))

        fingerprint = hashlib.sha256(json.dumps([source_session_id, validated]).encode()).hexdigest()
        prior = self.store.reserve_fanout(owner_subject, desk.id, key, fingerprint, len(tasks))
        if prior is not None:
            if prior["pending"]:
                raise FanoutPending("该请求仍在派发中，请用相同请求编号重试")
            return self._fanout_reply(desk, key, prior["outcomes"], len(tasks))

        completed = asyncio.Event()
        self._dispatches.add(completed)
        sessions: list[ToolSessionRecord] = []
        outcomes: list[dict[str, Any]] = []

        def record(item: dict[str, Any]) -> None:
            outcomes.append(item)
            self.store.record_fanout(owner_subject, desk.id, key, outcomes)

        async def failure(index: int, reason: str) -> None:
            item: dict[str, Any] = {"taskIndex": index, "detail": reason, "retryable": True}
            if index < len(sessions) and not await self._release_unsent(desk, sessions[index]):
                item.update(sessionId=sessions[index].id, retryable=False, detail="会话已保留，请核对状态后再操作")
            record(item)

        try:
            try:
                for tid, title, _ in validated:
                    check_source()
                    # 若连接中断，仍需等正在创建的工作树返回，才能一并回收。
                    preparing = asyncio.create_task(self.create_session(
                        owner_subject=owner_subject, desk_id=desk.id, tool_id=tid,
                        title=title, create_worktree=True, fanout_id=key,
                    ))
                    try:
                        sessions.append(await asyncio.shield(preparing))
                    except asyncio.CancelledError:
                        sessions.append(await preparing)
                        raise
                paths = set()
                for session in sessions:
                    verified = await asyncio.to_thread(
                        self._with_worktree, desk, session, lambda path, _: {"root": Path(path).resolve()}
                    )
                    paths.add(verified["root"])
                if len(paths) != len(tasks) or Path(desk.repo_root).resolve() in paths:
                    raise WorkbenchConflict("无法为每个任务分配独立工作树")
                check_source()
            except (Exception, asyncio.CancelledError) as exc:
                logging.getLogger(__name__).warning("派发准备失败 (%s)", type(exc).__name__)
                for index in range(len(validated)):
                    await failure(index, "工作树准备失败，整批任务均未启动")
                if isinstance(exc, asyncio.CancelledError):
                    raise
                return self._fanout_reply(desk, key, outcomes, len(tasks))

            for index, session in enumerate(sessions):
                try:
                    check_source()
                    turn = await self.send_prompt(
                        owner_subject=owner_subject, session_id=session.id,
                        text=validated[index][2], wait=False,
                        # 协调员可读到同桌其他会话的外部内容，来源不完全可追溯时始终走确认门。
                        tainted=source_session_id is not None,
                    )
                except Exception:
                    await failure(index, "指令未受理，可单独重试")
                else:
                    record({"taskIndex": index, "sessionId": session.id, "turnId": turn["turnId"]})
            return self._fanout_reply(desk, key, outcomes, len(tasks))
        finally:
            try:
                self.store.record_fanout(owner_subject, desk.id, key, outcomes, done=True)
            finally:
                self._dispatches.discard(completed)
                completed.set()

    async def shutdown(self) -> None:
        """服务关闭时确定性终止所有活动 PTY、回合任务与临时回环 BridgeMcp 服务。"""
        self._closing = True
        await asyncio.gather(*(event.wait() for event in self._dispatches))
        for sid in list(self._ptys):
            await self._stop_live_handles(sid)
        for sid in list(self._turn_tasks):
            await self._stop_live_handles(sid)
        await self._close_bridges()
