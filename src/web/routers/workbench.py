"""个人工具聚合空间（My Workbench）薄 HTTP + WebSocket 路由（ADR-043 Phase 1 PR-2）。

设计边界：
- 仅做身份解析、Pydantic 严格入参校验、异常到 HTTP 状态码映射与 WebSocket 帧转发；
  所有业务规则、Worktree、Diff、安全策略与存储均位于 ``src.workflow.workbench_space``。
- 全量路由挂载在 ``/api/workbench/*``（19 条 HTTP）与 ``/ws/workbench``，不混入
  ``/api/app/organizations/*``，为 Tauri 双连接（本机 Sidecar + 远程企业服）提供清晰边界。
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from contextlib import suppress
import os
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field

from src.gateway.app_protocol import make_workbench_frame
from src.gateway.protocol import ProtocolError
from src.web import app_board, app_members, app_views, member_auth
from src.web.auth import ws_token_ok
from src.workflow.workbench_space import (
    WorkbenchConflict,
    WorkbenchError,
    WorkbenchNotFound,
    WorkbenchSecurityError,
    WorkbenchService,
)
from src.workflow.workbench_space.bridge_mcp import FanoutPending

router = member_auth.MemberAPIRouter(tags=["workbench"])


def _owner_subject(request: Request) -> str:
    account = getattr(request.state, "member_account", None)
    if account is not None:
        return app_members.member_auth_key(account)
    return app_views.owner_id(os.getcwd())


def _is_policy_admin(request: Request) -> bool:
    """Phase 2/3 策略与审计管理门禁：仅工作空间所有者可修改企业策略或导出审计（非所有者 fail-closed）。"""
    return getattr(request.state, "member_account", None) is None


def _effective_host(
    request: Request, requested: Literal["local_sidecar", "server_hosted"]
) -> Literal["local_sidecar", "server_hosted"]:
    """非所有者远程成员调用企业服务器时强制落入隔离的 server_hosted 托管环境，绝不触碰宿主机路径/终端。"""
    if getattr(request.state, "member_account", None) is not None:
        return "server_hosted"
    return requested


def _service(app: Any) -> WorkbenchService:
    root = str(Path(os.getcwd()).resolve())
    services: Optional[dict[str, WorkbenchService]] = getattr(app.state, "workbench_services", None)
    if services is None:
        services = {}
        app.state.workbench_services = services
    svc = services.get(root)
    if svc is None:
        svc = WorkbenchService(root)
        services[root] = svc
    return svc


def _translate_error(error: Exception) -> HTTPException:
    if isinstance(error, WorkbenchNotFound):
        return HTTPException(status_code=404, detail=str(error))
    if isinstance(error, FanoutPending):
        return HTTPException(status_code=425, detail=str(error))
    if isinstance(error, WorkbenchConflict):
        return HTTPException(status_code=409, detail=str(error))
    if isinstance(error, WorkbenchSecurityError):
        return HTTPException(status_code=403, detail=str(error))
    if isinstance(error, (WorkbenchError, ValueError)):
        return HTTPException(status_code=400, detail=str(error))
    return HTTPException(status_code=500, detail="个人工具台内部错误")


class CreateDeskBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: str = Field(min_length=1, max_length=120)
    kind: Literal["code", "general"] = "code"
    workingDir: Optional[str] = Field(default=None, max_length=1024)
    repoRoot: Optional[str] = Field(default=None, max_length=1024)
    baseBranch: Optional[str] = Field(default=None, max_length=128)
    executionHost: Literal["local_sidecar", "server_hosted"] = "local_sidecar"
    orgId: Optional[str] = Field(default=None, max_length=128)
    linkedWorkId: Optional[str] = Field(default=None, max_length=128)


class UpdateDeskBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: Optional[str] = Field(default=None, min_length=1, max_length=120)
    status: Optional[Literal["active", "archived"]] = None


class CreateSessionBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    toolId: str = Field(min_length=1, max_length=64)
    title: Optional[str] = Field(default=None, max_length=120)
    createWorktree: bool = True
    coordinator: bool = False
    startPty: bool = False
    cols: int = Field(default=120, ge=20, le=500)
    rows: int = Field(default=36, ge=5, le=200)


class PromptBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: str = Field(default="", max_length=32000)
    annotationIds: list[str] = Field(default_factory=list, max_length=100)
    tainted: bool = False
    wait: bool = True


class HandoverBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    targetToolId: str = Field(min_length=1, max_length=64)
    title: Optional[str] = Field(default=None, max_length=120)
    note: str = Field(default="", max_length=2000)


class StopSessionBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    interruptOnly: bool = False


class CreateAnnotationBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    filePath: str = Field(min_length=1, max_length=512)
    side: Literal["old", "new"] = "new"
    startLine: int = Field(ge=1)
    endLine: int = Field(ge=1)
    lineSnippet: str = Field(default="", max_length=4000)
    comment: str = Field(min_length=1, max_length=4000)


class UpdateAnnotationBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    comment: Optional[str] = Field(default=None, min_length=1, max_length=4000)
    status: Optional[Literal["open", "sent", "resolved", "outdated"]] = None


class CreateStagingBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sourceSessionId: Optional[str] = Field(default=None, max_length=64)
    summary: str = Field(default="", max_length=8000)
    verifyCommand: Optional[str] = Field(default=None, max_length=2000)
    selectedItems: list[str] = Field(default_factory=list, max_length=100)


class PullEnterpriseWorkBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    workId: str = Field(min_length=1, max_length=128)
    orgId: str = Field(default="local", min_length=1, max_length=128)
    workingDir: Optional[str] = Field(default=None, max_length=1024)
    repoRoot: Optional[str] = Field(default=None, max_length=1024)
    baseBranch: Optional[str] = Field(default=None, max_length=128)
    executionHost: Literal["local_sidecar", "server_hosted"] = "local_sidecar"


class PushStagingBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    targetWorkId: Optional[str] = Field(default=None, max_length=128)
    moveToReview: bool = True
    allowFailedEvidence: bool = False


class UpdatePolicyBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    policy: dict[str, Any]
    orgId: str = Field(default="", max_length=128)


class PruneWorktreesBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    deleteBranches: bool = False
    force: bool = False


class RegisterCustomToolBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    toolId: str = Field(min_length=2, max_length=48)
    name: str = Field(min_length=1, max_length=64)
    vendor: str = Field(default="Custom", max_length=64)
    protocol: Literal["acp", "stream_json", "cli_text"] = "acp"
    binaryName: str = Field(min_length=1, max_length=256)
    extraArgs: list[str] = Field(default_factory=list, max_length=20)
    promptFlag: str = Field(default="-p", max_length=32)
    summary: str = Field(default="", max_length=240)
    installUrl: str = Field(default="", max_length=256)
    authCommand: str = Field(default="", max_length=128)


class TrustBootstrapBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scriptHash: str = Field(default="", max_length=128)
    trusted: bool = True


class OpenIdeBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ideId: str = Field(min_length=1, max_length=32)


class GitCommitBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    message: str = Field(min_length=1, max_length=4000)
    paths: list[str] = Field(default_factory=list, max_length=200)
    stageAll: bool = True
    expectedPaths: Optional[list[str]] = Field(default=None, max_length=600)


class GitConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expectedBranch: str = Field(default="", max_length=256)
    expectedHead: str = Field(default="", max_length=64)
    expectedRemoteUrl: str = Field(default="", max_length=4096)
    confirmed: bool = False
    tainted: bool = False


class GitPushBody(GitConfirmation):
    remote: str = Field(default="origin", min_length=1, max_length=64)


class GitCreatePrBody(GitConfirmation):
    title: str = Field(min_length=1, max_length=256)
    body: str = Field(default="", max_length=16000)
    baseBranch: Optional[str] = Field(default=None, max_length=128)
    draft: bool = False
    stagingBundleId: Optional[str] = Field(default=None, max_length=64)


class WriteWorktreeFileBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    path: str = Field(min_length=1, max_length=512)
    content: str = Field(max_length=524288)
    expectedSha256: Optional[str] = Field(default=None, max_length=128)


class FanoutTaskItem(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    toolId: str = Field(min_length=1, max_length=64)
    title: str = Field(default="", max_length=120)
    prompt: str = Field(min_length=1, max_length=16000)
    createWorktree: bool = True


class FanoutWorkersBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    requestId: str = Field(pattern=r"^[A-Za-z0-9_-]{1,96}$")
    tasks: list[FanoutTaskItem] = Field(min_length=1, max_length=4)


# ── 工具发现与额度（2 条） ────────────────────────────────────────────────


@router.get("/api/workbench/tools", member=member_auth.ALLOW)
async def list_tools(
    request: Request,
    executionHost: Literal["local_sidecar", "server_hosted"] = Query(default="local_sidecar"),
):
    svc = _service(request.app)
    host = _effective_host(request, executionHost)
    return {"tools": svc.list_tools(execution_host=host), "policy": svc.guard.policy.to_dict()}


@router.get("/api/workbench/quotas")
async def get_quotas(request: Request):
    svc = _service(request.app)
    return await svc.get_quotas()


@router.get("/api/workbench/custom-tools")
async def list_custom_tools_route(request: Request):
    if not _is_policy_admin(request):
        raise HTTPException(status_code=403, detail="仅工作空间所有者可管理自定义引擎")
    svc = _service(request.app)
    return {"tools": svc.list_custom_tools()}


@router.post("/api/workbench/custom-tools", status_code=201)
async def register_custom_tool_route(request: Request, body: RegisterCustomToolBody):
    if not _is_policy_admin(request):
        raise HTTPException(status_code=403, detail="仅工作空间所有者可注册自定义引擎")
    svc = _service(request.app)
    try:
        rec = svc.register_custom_tool(
            owner_subject=_owner_subject(request),
            tool_id=body.toolId,
            name=body.name,
            vendor=body.vendor,
            protocol=body.protocol,
            binary_name=body.binaryName,
            extra_args=body.extraArgs,
            prompt_flag=body.promptFlag,
            summary=body.summary,
            install_url=body.installUrl,
            auth_command=body.authCommand,
        )
        return {"tool": rec}
    except Exception as error:
        raise _translate_error(error) from None


@router.delete("/api/workbench/custom-tools/{tool_id}", status_code=204)
async def delete_custom_tool_route(request: Request, tool_id: str):
    if not _is_policy_admin(request):
        raise HTTPException(status_code=403, detail="仅工作空间所有者可移除自定义引擎")
    svc = _service(request.app)
    try:
        svc.delete_custom_tool(owner_subject=_owner_subject(request), tool_id=tool_id)
        return Response(status_code=204)
    except Exception as error:
        raise _translate_error(error) from None


# ── 工作桌（4 条） ────────────────────────────────────────────────────────


@router.get("/api/workbench/desks", member=member_auth.ALLOW)
async def list_desks(
    request: Request,
    status: Optional[Literal["active", "archived"]] = Query(default=None),
):
    svc = _service(request.app)
    return {"desks": svc.list_desks(_owner_subject(request), status=status)}


@router.post("/api/workbench/desks", member=member_auth.ALLOW)
async def create_desk(request: Request, body: CreateDeskBody):
    svc = _service(request.app)
    host = _effective_host(request, body.executionHost)
    try:
        desk = svc.create_desk(
            owner_subject=_owner_subject(request),
            title=body.title,
            kind=body.kind,
            working_dir=body.workingDir,
            repo_root=body.repoRoot,
            base_branch=body.baseBranch,
            execution_host=host,
            org_id=body.orgId,
            linked_work_id=body.linkedWorkId,
        )
        return {"desk": desk.to_dict()}
    except Exception as error:
        raise _translate_error(error) from None


@router.patch("/api/workbench/desks/{desk_id}", member=member_auth.ALLOW)
async def update_desk(request: Request, desk_id: str, body: UpdateDeskBody):
    svc = _service(request.app)
    try:
        desk = svc.update_desk(
            _owner_subject(request), desk_id, title=body.title, status=body.status
        )
        return {"desk": desk.to_dict()}
    except Exception as error:
        raise _translate_error(error) from None


@router.delete("/api/workbench/desks/{desk_id}", member=member_auth.ALLOW)
async def delete_desk(
    request: Request,
    desk_id: str,
    cleanupWorktrees: bool = Query(default=True),
    force: bool = Query(default=False),
    discardChanges: bool = Query(default=False),
):
    svc = _service(request.app)
    try:
        await svc.delete_desk(
            _owner_subject(request), desk_id, cleanup_worktrees=cleanupWorktrees, force=force,
            discard_changes=discardChanges,
        )
        return Response(status_code=204)
    except Exception as error:
        raise _translate_error(error) from None


@router.get("/api/workbench/desks/{desk_id}/worktrees", member=member_auth.ALLOW)
async def list_desk_worktrees(request: Request, desk_id: str):
    svc = _service(request.app)
    try:
        worktrees = await svc.list_desk_worktrees(_owner_subject(request), desk_id)
        return {"worktrees": worktrees}
    except Exception as error:
        raise _translate_error(error) from None


@router.post("/api/workbench/desks/{desk_id}/worktrees/prune", member=member_auth.ALLOW)
async def prune_desk_worktrees(request: Request, desk_id: str, body: PruneWorktreesBody):
    svc = _service(request.app)
    try:
        return await svc.prune_orphan_worktrees(
            _owner_subject(request),
            desk_id,
            delete_branches=body.deleteBranches,
            force=body.force,
        )
    except Exception as error:
        raise _translate_error(error) from None


# ── 工具会话（7 条） ──────────────────────────────────────────────────────


@router.post("/api/workbench/desks/{desk_id}/sessions", member=member_auth.ALLOW)
async def create_session(request: Request, desk_id: str, body: CreateSessionBody):
    if body.coordinator and not _is_policy_admin(request):
        raise HTTPException(status_code=403, detail="仅工作空间所有者可授予协调权限")
    svc = _service(request.app)
    try:
        session = await svc.create_session(
            owner_subject=_owner_subject(request),
            desk_id=desk_id,
            tool_id=body.toolId,
            title=body.title,
            create_worktree=body.createWorktree,
            coordinator=body.coordinator,
            start_pty=body.startPty,
            cols=body.cols,
            rows=body.rows,
        )
        return {"session": session.to_dict()}
    except Exception as error:
        raise _translate_error(error) from None


@router.get("/api/workbench/sessions/{session_id}", member=member_auth.ALLOW)
async def get_session(
    request: Request,
    session_id: str,
    afterSeq: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=1000),
):
    svc = _service(request.app)
    try:
        return svc.get_session_detail(
            _owner_subject(request), session_id, after_seq=afterSeq, limit=limit
        )
    except Exception as error:
        raise _translate_error(error) from None


@router.get("/api/workbench/sessions/{session_id}/pty-tail", member=member_auth.ALLOW)
async def get_pty_tail(
    request: Request,
    session_id: str,
    maxBytes: int = Query(default=131072, ge=1024, le=1048576),
):
    svc = _service(request.app)
    try:
        raw = svc.read_pty_tail(_owner_subject(request), session_id, max_bytes=maxBytes)
        return {"sessionId": session_id, "dataB64": base64.b64encode(raw).decode("ascii")}
    except Exception as error:
        raise _translate_error(error) from None


@router.post("/api/workbench/sessions/{session_id}/prompt", member=member_auth.ALLOW)
async def send_prompt(request: Request, session_id: str, body: PromptBody):
    svc = _service(request.app)
    try:
        return await svc.send_prompt(
            owner_subject=_owner_subject(request),
            session_id=session_id,
            text=body.text,
            annotation_ids=body.annotationIds,
            tainted=body.tainted,
            wait=body.wait,
        )
    except Exception as error:
        raise _translate_error(error) from None


@router.post("/api/workbench/sessions/{session_id}/handover", member=member_auth.ALLOW)
async def handover_session(request: Request, session_id: str, body: HandoverBody):
    svc = _service(request.app)
    try:
        session = await svc.handover_session(
            owner_subject=_owner_subject(request),
            session_id=session_id,
            target_tool_id=body.targetToolId,
            title=body.title,
            note=body.note,
        )
        return {"session": session.to_dict()}
    except Exception as error:
        raise _translate_error(error) from None


@router.post("/api/workbench/sessions/{session_id}/stop", member=member_auth.ALLOW)
async def stop_session(request: Request, session_id: str, body: StopSessionBody):
    svc = _service(request.app)
    try:
        session = await svc.stop_session(
            _owner_subject(request), session_id, interrupt_only=body.interruptOnly
        )
        return {"session": session.to_dict()}
    except Exception as error:
        raise _translate_error(error) from None


@router.delete("/api/workbench/sessions/{session_id}", member=member_auth.ALLOW)
async def delete_session(
    request: Request,
    session_id: str,
    cleanupWorktree: bool = Query(default=False),
    deleteBranch: bool = Query(default=False),
    force: bool = Query(default=False),
    discardChanges: bool = Query(default=False),
):
    svc = _service(request.app)
    try:
        await svc.delete_session(
            _owner_subject(request),
            session_id,
            cleanup_worktree=cleanupWorktree,
            discard_changes=discardChanges,
            delete_branch=deleteBranch,
            force=force,
        )
        return Response(status_code=204)
    except Exception as error:
        raise _translate_error(error) from None


# ── Diff 与行级批注（5 条） ───────────────────────────────────────────────


@router.get("/api/workbench/sessions/{session_id}/diff", member=member_auth.ALLOW)
async def get_session_diff(request: Request, session_id: str):
    svc = _service(request.app)
    try:
        return await svc.get_session_diff(_owner_subject(request), session_id)
    except Exception as error:
        raise _translate_error(error) from None


@router.get("/api/workbench/sessions/{session_id}/annotations", member=member_auth.ALLOW)
async def list_annotations(
    request: Request,
    session_id: str,
    status: Optional[Literal["open", "sent", "resolved", "outdated"]] = Query(default=None),
):
    svc = _service(request.app)
    try:
        items = svc.list_annotations(_owner_subject(request), session_id, status=status)
        return {"annotations": [item.to_dict() for item in items]}
    except Exception as error:
        raise _translate_error(error) from None


@router.post("/api/workbench/sessions/{session_id}/annotations", member=member_auth.ALLOW)
async def create_annotation(request: Request, session_id: str, body: CreateAnnotationBody):
    svc = _service(request.app)
    try:
        ann = svc.create_annotation(
            owner_subject=_owner_subject(request),
            session_id=session_id,
            file_path=body.filePath,
            side=body.side,
            start_line=body.startLine,
            end_line=body.endLine,
            line_snippet=body.lineSnippet,
            comment=body.comment,
        )
        return {"annotation": ann.to_dict()}
    except Exception as error:
        raise _translate_error(error) from None


@router.patch("/api/workbench/annotations/{annotation_id}", member=member_auth.ALLOW)
async def update_annotation(request: Request, annotation_id: str, body: UpdateAnnotationBody):
    svc = _service(request.app)
    try:
        ann = svc.update_annotation(
            _owner_subject(request), annotation_id, comment=body.comment, status=body.status
        )
        return {"annotation": ann.to_dict()}
    except Exception as error:
        raise _translate_error(error) from None


@router.delete("/api/workbench/annotations/{annotation_id}", member=member_auth.ALLOW)
async def delete_annotation(request: Request, annotation_id: str):
    svc = _service(request.app)
    try:
        svc.delete_annotation(_owner_subject(request), annotation_id)
        return Response(status_code=204)
    except Exception as error:
        raise _translate_error(error) from None


# ── 暂存交付包与企业双向桥接（Phase 1 + Phase 2） ─────────────────────────


@router.get("/api/workbench/policy", member=member_auth.ALLOW)
async def get_policy(request: Request):
    svc = _service(request.app)
    return {"policy": svc.get_policy(), "canEdit": _is_policy_admin(request)}


@router.put("/api/workbench/policy")
async def update_policy(request: Request, body: UpdatePolicyBody):
    if not _is_policy_admin(request):
        raise HTTPException(status_code=403, detail="仅工作空间管理员可更新企业治理策略")
    svc = _service(request.app)
    try:
        updated = svc.update_policy(
            body.policy,
            updated_by=_owner_subject(request),
            org_id=body.orgId,
        )
        return {"policy": updated, "canEdit": True}
    except Exception as error:
        raise _translate_error(error) from None


@router.get("/api/workbench/audit")
async def list_audit(
    request: Request,
    orgId: Optional[str] = Query(default=None, max_length=128),
    limit: int = Query(default=50, ge=1, le=200),
):
    svc = _service(request.app)
    items = svc.list_audit(org_id=orgId, limit=limit)
    return {"items": [item.to_dict() for item in items]}


@router.get("/api/workbench/admin/overview")
async def admin_workbench_overview(
    request: Request,
    orgId: Optional[str] = Query(default=None, max_length=128),
    days: int = Query(default=30, ge=1, le=365),
):
    if not _is_policy_admin(request):
        raise HTTPException(status_code=403, detail="仅工作空间管理员可查看企业工具台治理看板")
    svc = _service(request.app)
    from fastapi.responses import JSONResponse

    data = await svc.admin_usage_overview(
        org_id=orgId,
        days=days,
        owner_id=app_views.owner_id(os.getcwd()),
    )
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@router.get("/api/workbench/audit/export")
async def export_audit(
    request: Request,
    orgId: Optional[str] = Query(default=None, max_length=128),
    format: Literal["jsonl", "csv"] = Query(default="jsonl"),
    limit: int = Query(default=500, ge=1, le=1000),
):
    if not _is_policy_admin(request):
        raise HTTPException(status_code=403, detail="仅工作空间管理员可导出企业审计日志")
    svc = _service(request.app)
    try:
        media_type, payload = svc.export_audit(org_id=orgId, fmt=format, limit=limit)
    except Exception as error:
        raise _translate_error(error) from None
    ext = "csv" if format == "csv" else "jsonl"
    return Response(
        content=payload,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="workbench-audit.{ext}"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/api/workbench/enterprise/work", member=member_auth.ALLOW)
async def list_enterprise_work_route(
    request: Request,
    orgId: str = Query(default="local", max_length=128),
    includeDone: bool = Query(default=False),
    limit: int = Query(default=40, ge=1, le=100),
):
    svc = _service(request.app)
    who = member_auth.principal(request, svc.root)
    try:
        items = svc.list_enterprise_work(
            _owner_subject(request),
            org_id=orgId,
            include_done=includeDone,
            limit=limit,
            can_see=lambda issue: app_board.can_see(issue, who),
        )
        return {"items": items}
    except Exception as error:
        raise _translate_error(error) from None


@router.post("/api/workbench/enterprise/pull", status_code=201, member=member_auth.ALLOW)
async def pull_enterprise_work_route(request: Request, body: PullEnterpriseWorkBody):
    svc = _service(request.app)
    who = member_auth.principal(request, svc.root)
    host = _effective_host(request, body.executionHost)
    try:
        return svc.pull_enterprise_work(
            owner_subject=_owner_subject(request),
            org_id=body.orgId,
            work_id=body.workId,
            working_dir=body.workingDir,
            repo_root=body.repoRoot,
            base_branch=body.baseBranch,
            execution_host=host,
            can_see=lambda issue: app_board.can_see(issue, who),
        )
    except Exception as error:
        raise _translate_error(error) from None


@router.get("/api/workbench/desks/{desk_id}/links", member=member_auth.ALLOW)
async def list_desk_links(request: Request, desk_id: str):
    svc = _service(request.app)
    try:
        links = svc.list_desk_links(_owner_subject(request), desk_id)
        return {"links": [lnk.to_dict() for lnk in links]}
    except Exception as error:
        raise _translate_error(error) from None


@router.get("/api/workbench/desks/{desk_id}/staging", member=member_auth.ALLOW)
async def list_staging(request: Request, desk_id: str):
    svc = _service(request.app)
    try:
        bundles = svc.list_staging_bundles(_owner_subject(request), desk_id)
        return {"bundles": [b.to_dict() for b in bundles]}
    except Exception as error:
        raise _translate_error(error) from None


@router.post("/api/workbench/desks/{desk_id}/staging", member=member_auth.ALLOW)
async def create_staging(request: Request, desk_id: str, body: CreateStagingBody):
    svc = _service(request.app)
    try:
        bundle = await svc.create_staging_bundle(
            owner_subject=_owner_subject(request),
            desk_id=desk_id,
            source_session_id=body.sourceSessionId,
            summary=body.summary,
            verify_command=body.verifyCommand,
            selected_items=body.selectedItems,
        )
        return {"bundle": bundle.to_dict()}
    except Exception as error:
        raise _translate_error(error) from None


@router.post("/api/workbench/desks/{desk_id}/staging/{bundle_id}/push", member=member_auth.ALLOW)
async def push_staging(
    request: Request, desk_id: str, bundle_id: str, body: PushStagingBody
):
    svc = _service(request.app)
    owner = _owner_subject(request)
    who = member_auth.principal(request, svc.root)
    try:
        return svc.push_staging_bundle(
            owner_subject=owner,
            actor_id=who.id,
            desk_id=desk_id,
            bundle_id=bundle_id,
            target_work_id=body.targetWorkId,
            move_to_review=body.moveToReview,
            allow_failed_evidence=body.allowFailedEvidence,
            can_see=lambda issue: app_board.can_see(issue, who),
            can_edit=app_board.can_edit(svc.root, who),
        )
    except Exception as error:
        raise _translate_error(error) from None


# ── Phase 8: Fleet 舰队总览、外部 IDE、Worktree 引导与 GitOps ──────────────


@router.get("/api/workbench/fleet", member=member_auth.ALLOW)
async def workbench_fleet(
    request: Request,
    executionHost: Optional[Literal["local_sidecar", "server_hosted"]] = Query(default=None),
):
    svc = _service(request.app)
    effective_filter: Optional[Literal["local_sidecar", "server_hosted"]] = (
        "server_hosted" if not _is_policy_admin(request) else executionHost
    )
    try:
        return await svc.get_fleet_overview(_owner_subject(request), execution_host=effective_filter)
    except Exception as error:
        raise _translate_error(error) from None


@router.get("/api/workbench/ides", member=member_auth.ALLOW)
async def list_workbench_ides(request: Request):
    if not _is_policy_admin(request):
        return {"ides": []}
    svc = _service(request.app)
    return {"ides": svc.list_external_ides()}


@router.get("/api/workbench/desks/{desk_id}/bootstrap", member=member_auth.ALLOW)
async def get_desk_bootstrap(request: Request, desk_id: str):
    svc = _service(request.app)
    try:
        return {"bootstrap": await svc.get_desk_bootstrap(_owner_subject(request), desk_id)}
    except Exception as error:
        raise _translate_error(error) from None


@router.post("/api/workbench/desks/{desk_id}/bootstrap/trust", member=member_auth.ALLOW)
async def trust_desk_bootstrap(request: Request, desk_id: str, body: TrustBootstrapBody):
    if not _is_policy_admin(request):
        raise HTTPException(status_code=403, detail="仅工作空间所有者可审批本地仓库引导脚本")
    svc = _service(request.app)
    who = member_auth.principal(request, svc.root)
    try:
        res = await svc.set_desk_bootstrap_trust(
            owner_subject=_owner_subject(request),
            desk_id=desk_id,
            script_hash=body.scriptHash,
            trusted=body.trusted,
            actor_id=who.id,
        )
        return {"bootstrap": res}
    except Exception as error:
        raise _translate_error(error) from None


@router.post("/api/workbench/sessions/{session_id}/bootstrap/run", member=member_auth.ALLOW)
async def run_session_bootstrap(request: Request, session_id: str):
    if not _is_policy_admin(request):
        raise HTTPException(status_code=403, detail="仅工作空间所有者可执行本地仓库引导脚本")
    svc = _service(request.app)
    try:
        return await svc.run_session_bootstrap(_owner_subject(request), session_id)
    except Exception as error:
        raise _translate_error(error) from None


@router.post("/api/workbench/sessions/{session_id}/open-ide", member=member_auth.ALLOW)
async def open_session_ide(request: Request, session_id: str, body: OpenIdeBody):
    if not _is_policy_admin(request):
        raise HTTPException(status_code=403, detail="仅工作空间所有者可唤起本机外部 IDE")
    svc = _service(request.app)
    try:
        return await svc.open_session_in_ide(_owner_subject(request), session_id, ide_id=body.ideId)
    except Exception as error:
        raise _translate_error(error) from None


@router.get("/api/workbench/sessions/{session_id}/git/status", member=member_auth.ALLOW)
async def session_git_status(
    request: Request,
    session_id: str,
    includePr: bool = Query(default=True),
):
    svc = _service(request.app)
    try:
        return {"git": await svc.git_status_session(_owner_subject(request), session_id, include_pr=includePr)}
    except Exception as error:
        raise _translate_error(error) from None


@router.post("/api/workbench/sessions/{session_id}/git/commit", member=member_auth.ALLOW)
async def session_git_commit(request: Request, session_id: str, body: GitCommitBody):
    if not _is_policy_admin(request):
        raise HTTPException(status_code=403, detail="仅工作空间所有者可执行本地 Git 提交")
    if body.expectedPaths is None:
        raise HTTPException(status_code=409, detail="请先刷新并确认待提交文件清单")
    svc = _service(request.app)
    try:
        return await svc.git_commit_session(
            _owner_subject(request),
            session_id,
            message=body.message,
            paths=body.paths,
            stage_all=body.stageAll,
            expected_paths=body.expectedPaths,
        )
    except Exception as error:
        raise _translate_error(error) from None


@router.post("/api/workbench/sessions/{session_id}/git/push", member=member_auth.ALLOW)
async def session_git_push(request: Request, session_id: str, body: GitPushBody):
    if not _is_policy_admin(request):
        raise HTTPException(status_code=403, detail="仅工作空间所有者可执行本地 Git 推送")
    svc = _service(request.app)
    try:
        return await svc.git_push_session(
            _owner_subject(request),
            session_id,
            remote=body.remote,
            confirmed=body.confirmed,
            expected_branch=body.expectedBranch,
            expected_head=body.expectedHead,
            expected_remote_url=body.expectedRemoteUrl,
            tainted=body.tainted,
        )
    except Exception as error:
        raise _translate_error(error) from None


@router.post("/api/workbench/sessions/{session_id}/git/pr", member=member_auth.ALLOW)
async def session_git_pr(request: Request, session_id: str, body: GitCreatePrBody):
    if not _is_policy_admin(request):
        raise HTTPException(status_code=403, detail="仅工作空间所有者可从本地分支创建 Pull Request")
    svc = _service(request.app)
    try:
        return await svc.git_create_pr_session(
            _owner_subject(request),
            session_id,
            title=body.title,
            body=body.body,
            base_branch=body.baseBranch,
            draft=body.draft,
            staging_bundle_id=body.stagingBundleId,
            confirmed=body.confirmed,
            expected_branch=body.expectedBranch,
            expected_head=body.expectedHead,
            expected_remote_url=body.expectedRemoteUrl,
            tainted=body.tainted,
        )
    except Exception as error:
        raise _translate_error(error) from None


# ── Phase 9: Worktree 文件树/快速编辑 & Coordinator Fan-out 并行派发 ───────


@router.get("/api/workbench/sessions/{session_id}/files", member=member_auth.ALLOW)
async def list_session_files(
    request: Request,
    session_id: str,
    dir: str = Query(default="", max_length=512),
    query: str = Query(default="", max_length=128),
    limit: int = Query(default=500, ge=1, le=500),
):
    if not _is_policy_admin(request):
        raise HTTPException(status_code=403, detail="仅工作空间所有者可浏览本地仓库文件树")
    svc = _service(request.app)
    try:
        return await svc.list_session_files(
            _owner_subject(request), session_id, subdir=dir, query=query, limit=limit
        )
    except Exception as error:
        raise _translate_error(error) from None


@router.get("/api/workbench/sessions/{session_id}/files/content", member=member_auth.ALLOW)
async def read_session_file(
    request: Request,
    session_id: str,
    path: str = Query(min_length=1, max_length=512),
):
    if not _is_policy_admin(request):
        raise HTTPException(status_code=403, detail="仅工作空间所有者可读取本地仓库文件")
    svc = _service(request.app)
    try:
        return await svc.read_session_file(_owner_subject(request), session_id, path=path)
    except Exception as error:
        raise _translate_error(error) from None


@router.put("/api/workbench/sessions/{session_id}/files/content", member=member_auth.ALLOW)
async def write_session_file(
    request: Request, session_id: str, body: WriteWorktreeFileBody
):
    if not _is_policy_admin(request):
        raise HTTPException(status_code=403, detail="仅工作空间所有者可保存本地仓库文件")
    svc = _service(request.app)
    try:
        return await svc.write_session_file(
            _owner_subject(request),
            session_id,
            path=body.path,
            content=body.content,
            expected_sha256=body.expectedSha256,
        )
    except Exception as error:
        raise _translate_error(error) from None


@router.post("/api/workbench/desks/{desk_id}/fanout", member=member_auth.ALLOW)
async def fanout_desk_workers(
    request: Request, desk_id: str, body: FanoutWorkersBody
):
    if not _is_policy_admin(request):
        raise HTTPException(status_code=403, detail="仅工作空间所有者可派发本地并行任务")
    svc = _service(request.app)
    try:
        return await svc.fanout_desk_workers(
            request_id=body.requestId,
            owner_subject=_owner_subject(request),
            desk_id=desk_id,
            tasks=[item.model_dump() for item in body.tasks],
        )
    except Exception as error:
        raise _translate_error(error) from None


# ── 实时 WebSocket（/ws/workbench） ───────────────────────────────────────


_MEMBER_WS_RECHECK_SECONDS = 1.0


def _workbench_member(websocket: WebSocket) -> Optional[tuple[str, str]]:
    """Re-read the original cookie or relay grant and the current membership on every check."""
    account = member_auth.account(websocket)
    if not account or account.get("deletion"):
        return None
    member_id = member_auth.member_id(account)
    if not member_id:
        return None
    return app_members.member_auth_key(account), member_id


@router.websocket("/ws/workbench")
async def workbench_ws(websocket: WebSocket):
    bound = None
    if ws_token_ok(websocket):
        owner = app_views.owner_id(os.getcwd())
    else:
        bound = _workbench_member(websocket)
        if bound is None or not member_auth.same_origin(websocket):
            await websocket.close(code=4401)
            return
        owner = bound[0]
    await websocket.accept()
    svc = _service(websocket.app)
    sub_tasks: dict[str, asyncio.Task[None]] = {}
    send_lock = asyncio.Lock()
    revoked = asyncio.Event()

    def _session_valid() -> bool:
        if bound is None:
            return True
        if revoked.is_set() or _workbench_member(websocket) != bound:
            revoked.set()
            return False
        return True

    async def _send_json(payload: dict[str, Any]) -> None:
        async with send_lock:
            if _session_valid():
                await websocket.send_json(make_workbench_frame(**payload))

    async def _forward_desk(desk_id: str) -> None:
        async with svc.subscribe(desk_id) as queue:
            while not revoked.is_set():
                frame = await queue.get()
                try:
                    await _send_json(frame)
                except ProtocolError:
                    await _send_json({"event": "error", "detail": "工作台事件格式错误", "status": 500})

    async def _listen() -> None:
        while not revoked.is_set():
            msg = await websocket.receive_json()
            if not _session_valid():
                return
            if not isinstance(msg, dict):
                await _send_json({"event": "error", "detail": "无效的帧格式"})
                continue
            op = msg.get("op")
            try:
                if op == "subscribe":
                    desk_id = str(msg.get("deskId") or "").strip()
                    svc.store.get_desk(owner, desk_id)
                    if desk_id not in sub_tasks or sub_tasks[desk_id].done():
                        sub_tasks[desk_id] = asyncio.create_task(_forward_desk(desk_id))
                    await _send_json({"event": "subscribed", "deskId": desk_id})
                elif op == "pty.input":
                    sid = str(msg.get("sessionId") or "").strip()
                    raw_b64 = str(msg.get("dataB64") or "")
                    try:
                        data = base64.b64decode(raw_b64, validate=True)
                    except (binascii.Error, ValueError):
                        await _send_json({"event": "error", "detail": "无效的 base64 输入"})
                        continue
                    await svc.write_pty(owner, sid, data)
                elif op == "pty.resize":
                    sid = str(msg.get("sessionId") or "").strip()
                    cols = int(msg.get("cols", 120))
                    rows = int(msg.get("rows", 36))
                    svc.resize_pty(owner, sid, cols, rows)
                elif op == "session.prompt":
                    sid = str(msg.get("sessionId") or "").strip()
                    text = str(msg.get("text") or "")
                    ann_ids = msg.get("annotationIds") or []
                    if not isinstance(ann_ids, list):
                        ann_ids = []
                    res = await svc.send_prompt(
                        owner_subject=owner,
                        session_id=sid,
                        text=text,
                        annotation_ids=[str(x) for x in ann_ids],
                        tainted=bool(msg.get("tainted", False)),
                        wait=False,
                    )
                    await _send_json({"event": "prompt.accepted", **res})
                elif op == "session.interrupt":
                    sid = str(msg.get("sessionId") or "").strip()
                    await svc.stop_session(owner, sid, interrupt_only=True)
                else:
                    await _send_json({"event": "error", "detail": f"不支持的操作：{op!r}"})
            except Exception as err:
                http_err = _translate_error(err)
                await _send_json({"event": "error", "status": http_err.status_code, "detail": http_err.detail})

    async def _watch_revocation() -> None:
        # An idle socket (or a long-running operation) must not survive a logout in another worker.
        while not revoked.is_set():
            try:
                await asyncio.wait_for(revoked.wait(), timeout=_MEMBER_WS_RECHECK_SECONDS)
            except asyncio.TimeoutError:
                if not _session_valid():
                    return

    tasks: list[asyncio.Task[None]] = []
    try:
        if bound is None:
            await _listen()
            return
        listener = asyncio.create_task(_listen())
        tasks = [listener, asyncio.create_task(_watch_revocation())]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if revoked.is_set():
            async with send_lock:
                await websocket.close(code=4401)
        elif listener.done():
            await listener
    except WebSocketDisconnect:
        pass
    finally:
        tasks.extend(sub_tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            # The ASGI server can cancel a connection concurrently with its disconnect frame.
            with suppress(asyncio.CancelledError):
                await asyncio.gather(*tasks, return_exceptions=True)
