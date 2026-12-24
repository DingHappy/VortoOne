"""企业协作空间 ↔ 个人工具聚合空间双向桥接（ADR-043 Phase 2）。

四条安全与治理铁律在本模块的落地：
1. Private by Default：仅显式 Pull 的企业 Work 快照落入工作桌；个人过程会话永不回写企业。
2. Policy Down, Evidence Up：所有 Pull/Push 均只记元数据审计日志，绝不写入提示词正文。
3. Zero Credential Leakage：只读写本地已授权 ``BoardStore`` 与 ``WorkbenchStore``，不暴露登录令牌。
4. Verified Evidence Only：Push 交付卡严格依据暂存包内磁盘采集的 ``diff_stat`` 与独立命令 ``evidence`` 生成，
   且默认拦截未通过验证的失败证据包。
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Callable, Optional
import uuid

from src.workflow.board.store import Board, NotFound as BoardNotFound
from src.workflow.workbench_space.models import (
    DeskKind,
    DeskRecord,
    EnterpriseLinkRecord,
    ExecutionHost,
    StagingBundleRecord,
    WorkbenchConflict,
    WorkbenchError,
    WorkbenchNotFound,
    WorkbenchSecurityError,
)
from src.workflow.workbench_space.policy_guard import PolicyGuard
from src.workflow.workbench_space.store import WorkbenchStore

_ACTIVE_STAGES = {"todo", "in_progress", "in_review"}


def list_enterprise_work(
    root: str | Path,
    store: WorkbenchStore,
    *,
    owner_subject: str,
    org_id: str = "local",
    include_done: bool = False,
    limit: int = 40,
    can_see: Optional[Callable[[dict[str, Any]], bool]] = None,
) -> list[dict[str, Any]]:
    """读取当前主体可见的企业看板工作项，并标注是否已在个人工具台认领（linkedDeskId）。"""
    board = Board(str(root))
    raw_issues = board.read_issues()

    # 构建 linked_work_id -> desk_id 索引（避免 N+1 查询）
    desks = store.list_desks(owner_subject)
    desk_by_work: dict[str, str] = {}
    for desk in desks:
        if desk.linked_work_id and desk.status == "active" and desk.org_id == org_id:
            desk_by_work.setdefault(desk.linked_work_id, desk.id)

    items: list[dict[str, Any]] = []
    for issue in raw_issues:
        if can_see is not None and not can_see(issue):
            continue
        status = str(issue.get("status") or "todo")
        if not include_done and status not in _ACTIVE_STAGES:
            continue
        issue_id = str(issue.get("id") or "")
        items.append(
            {
                "id": issue_id,
                "number": int(issue.get("number") or 0),
                "title": str(issue.get("title") or ""),
                "description": str(issue.get("description") or "")[:600],
                "status": status,
                "priority": str(issue.get("priority") or "normal"),
                "assignee": issue.get("assignee"),
                "labels": list(issue.get("labels") or []),
                "dueDate": issue.get("dueDate"),
                "criteria": list(issue.get("criteria") or []),
                "channelId": issue.get("channelId"),
                "updated": issue.get("updated"),
                "orgId": org_id,
                "linkedDeskId": desk_by_work.get(issue_id),
            }
        )
        if len(items) >= max(1, min(int(limit), 100)):
            break
    return items


def _write_context_markdown(
    store: WorkbenchStore,
    guard: PolicyGuard,
    *,
    desk_id: str,
    issue: dict[str, Any],
) -> Path:
    ctx_dir = store.base_dir / "contexts" / desk_id
    ctx_dir.mkdir(parents=True, exist_ok=True)
    ctx_path = ctx_dir / "ENTERPRISE_CONTEXT.md"

    number = issue.get("number")
    title = str(issue.get("title") or "")
    status = str(issue.get("status") or "")
    priority = str(issue.get("priority") or "")
    desc = guard.redact_for_audit(str(issue.get("description") or "").strip())
    criteria = issue.get("criteria") or []

    lines = [
        f"# Enterprise Work #{number}: {title}",
        "",
        f"- **Work ID**: `{issue.get('id')}`",
        f"- **Status**: `{status}` | **Priority**: `{priority}`",
    ]
    if issue.get("dueDate"):
        lines.append(f"- **Due Date**: `{issue.get('dueDate')}`")
    if desc:
        lines.extend(["", "## Description", "", desc])
    if criteria:
        lines.extend(["", "## Acceptance Criteria", ""])
        for item in criteria:
            if isinstance(item, dict):
                mark = "x" if item.get("done") else " "
                text = guard.redact_for_audit(str(item.get("text") or ""))
                lines.append(f"- [{mark}] {text}")
    lines.append("")

    ctx_path.write_text("\n".join(lines), encoding="utf-8")
    try:
        os.chmod(ctx_path, 0o600)
    except OSError:
        pass
    return ctx_path


def pull_enterprise_work(
    root: str | Path,
    store: WorkbenchStore,
    guard: PolicyGuard,
    *,
    owner_subject: str,
    org_id: str,
    work_id: str,
    working_dir: Optional[str] = None,
    repo_root: Optional[str] = None,
    base_branch: Optional[str] = None,
    execution_host: ExecutionHost = "local_sidecar",
    can_see: Optional[Callable[[dict[str, Any]], bool]] = None,
) -> tuple[DeskRecord, EnterpriseLinkRecord, Path, bool]:
    """一键将当前主体可见的企业 Work 卡片 Pull 到个人工具台（同 Work 幂等复用已有 Desk 并刷新快照）。"""
    board = Board(str(root))
    issue = board.read_issue(work_id)
    if issue is None or (can_see is not None and not can_see(issue)):
        raise WorkbenchNotFound(f"企业工作项不存在：{work_id}")

    clean_org = str(org_id or "local").strip() or "local"
    number = issue.get("number")
    raw_title = str(issue.get("title") or "").strip() or f"Work #{number}"
    desk_title = f"#{number} {raw_title}"[:120]

    existing = store.find_desk_by_linked_work(
        owner_subject, org_id=clean_org, linked_work_id=str(issue["id"]), execution_host=execution_host
    )
    reused = existing is not None
    if existing is not None:
        desk = (
            store.update_desk(owner_subject, existing.id, status="active")
            if existing.status == "archived"
            else existing
        )
    else:
        if execution_host == "server_hosted":
            owner_bucket = hashlib.sha256(owner_subject.encode("utf-8")).hexdigest()[:16]
            hosted_dir = store.base_dir / "hosted" / owner_bucket / f"desk_{uuid.uuid4().hex[:12]}"
            hosted_dir.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(hosted_dir, 0o700)
            except OSError:
                pass
            target_dir = str(hosted_dir)
            desk_kind: DeskKind = "general"
            effective_repo: Optional[str] = None
            effective_branch: Optional[str] = None
        else:
            target_dir = str(Path(working_dir or root).expanduser().resolve())
            desk_kind = "code" if (repo_root and repo_root.strip()) else "general"
            effective_repo = repo_root if desk_kind == "code" else None
            effective_branch = base_branch
        desk = store.create_desk(
            owner_subject=owner_subject,
            title=desk_title,
            kind=desk_kind,
            working_dir=target_dir,
            repo_root=effective_repo,
            base_branch=effective_branch,
            execution_host=execution_host,
            org_id=clean_org,
            linked_work_id=str(issue["id"]),
            policy_revision=guard.policy.revision,
        )

    snapshot = {
        "id": issue["id"],
        "number": number,
        "title": raw_title,
        "description": guard.redact_for_audit(str(issue.get("description") or "")[:8000]),
        "status": issue.get("status"),
        "priority": issue.get("priority"),
        "dueDate": issue.get("dueDate"),
        "criteria": issue.get("criteria") or [],
        "labels": issue.get("labels") or [],
        "channelId": issue.get("channelId"),
    }
    link = store.upsert_enterprise_link(
        owner_subject=owner_subject,
        desk_id=desk.id,
        org_id=clean_org,
        resource_type="work",
        resource_id=str(issue["id"]),
        title=desk_title,
        snapshot=snapshot,
    )
    ctx_path = _write_context_markdown(store, guard, desk_id=desk.id, issue=issue)
    store.append_audit(
        owner_subject=owner_subject,
        org_id=clean_org,
        action="enterprise_pull",
        desk_id=desk.id,
        resource_ref=f"work:{issue['id']}",
        metadata={
            "work_number": number,
            "reused_desk": reused,
            "policy_revision": guard.policy.revision,
        },
    )
    return desk, link, ctx_path, reused


def format_delivery_card_markdown(
    bundle: StagingBundleRecord,
    guard: PolicyGuard,
    *,
    desk_title: str,
) -> str:
    """将可验证暂存包格式化为企业工作项交付卡（所有文本经 DLP 脱敏）。"""
    summary = guard.redact_for_audit(bundle.summary.strip() or desk_title)
    verdicts = {ev.get("verdict") for ev in bundle.evidence}
    if verdicts == {"passed"}:
        verification = "Verified by VortoOne Workbench"
    elif "failed" in verdicts:
        verification = "验证失败"
    else:
        verification = "未完成独立验证" if verdicts else "未运行验证"
    lines = [
        "### [Workbench 交付卡] 成果提交",
        "",
        summary,
        "",
    ]
    if bundle.branch_name or bundle.head_commit:
        branch_part = f"`{bundle.branch_name}`" if bundle.branch_name else "—"
        commit_part = f"`{bundle.head_commit[:10]}`" if bundle.head_commit else "—"
        lines.append(f"- **分支 / 提交**：{branch_part} @ {commit_part}")

    if bundle.diff_stat is not None:
        files = int(bundle.diff_stat.get("files", 0))
        adds = int(bundle.diff_stat.get("additions", 0))
        dels = int(bundle.diff_stat.get("deletions", 0))
        lines.append(f"- **磁盘 Diff 统计**：`{files}` 个文件（`+{adds}` / `-{dels}`）")
        paths = bundle.diff_stat.get("paths") or []
        if paths:
            shown = ", ".join(f"`{p}`" for p in paths[:8])
            more = f" 等共 {len(paths)} 项" if len(paths) > 8 else ""
            lines.append(f"- **变更文件**：{shown}{more}")

    if bundle.evidence:
        lines.extend(["", "**独立验证证据**"])
        for ev in bundle.evidence:
            verdict = str(ev.get("verdict") or "unknown")
            icon = "✅" if verdict == "passed" else ("❌" if verdict == "failed" else "ℹ️")
            cmd = guard.redact_for_audit(str(ev.get("command") or ev.get("kind") or "check"))
            code = ev.get("exit_code")
            code_part = f" (exit {code})" if code is not None else ""
            lines.append(f"- {icon} `{cmd}` → **{verdict}**{code_part}")
            ev_summary = guard.redact_for_audit(str(ev.get("summary") or "").strip())
            if ev_summary:
                excerpt = ev_summary[-400:]
                lines.append(f"  > {excerpt.replace(chr(10), ' ')}")

    lines.append(f"\n_Staging Bundle `{bundle.id}` · {verification}_")
    return "\n".join(lines)


def push_staging_bundle_to_work(
    root: str | Path,
    store: WorkbenchStore,
    guard: PolicyGuard,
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
    """将本机已验证暂存包单向推送到企业 Work 卡片（校验可见性/编辑权 + 写评论 + 记元数据审计）。"""
    desk = store.get_desk(owner_subject, desk_id)
    bundle = store.get_staging_bundle(owner_subject, bundle_id)
    if bundle.desk_id != desk.id:
        raise WorkbenchError("暂存包不属于当前工作桌")

    if not can_edit:
        raise WorkbenchSecurityError("当前成员缺少「编辑资料」权限，不能向企业工作项推送交付卡")

    # 策略门检查：send_message / external delivery 策略评估
    action_check = guard.check_action("send_message", tainted=False)
    if not action_check.allowed:
        raise WorkbenchSecurityError(action_check.reason)

    # Iron Law #4: 拦截含未通过验证命令的交付包（除非显式允许）
    failed_evidence = [ev for ev in bundle.evidence if ev.get("verdict") == "failed"]
    if failed_evidence and not allow_failed_evidence:
        raise WorkbenchConflict("暂存包包含未通过的验证命令（exit != 0），请修复并重新验证后再推送")

    work_id = (target_work_id or desk.linked_work_id or "").strip()
    if not work_id:
        raise WorkbenchError("请指定要交付的企业工作项 ID")

    board = Board(str(root))
    issue = board.read_issue(work_id)
    if issue is None or (can_see is not None and not can_see(issue)):
        raise WorkbenchNotFound(f"目标企业工作项不存在：{work_id}")

    author = {"type": "person", "id": actor_id}
    card_md = format_delivery_card_markdown(bundle, guard, desk_title=desk.title)
    try:
        comment = board.comment(work_id, author, card_md)
    except BoardNotFound as err:
        raise WorkbenchNotFound(str(err)) from err

    moved_to_review = False
    if move_to_review and issue.get("status") in {"todo", "in_progress"}:
        board.update(work_id, author, {"status": "in_review"})
        moved_to_review = True

    pushed_ref = f"work:{work_id}#comment:{comment['id']}"
    updated_bundle = store.update_staging_bundle(
        owner_subject,
        bundle.id,
        push_state="pushed_enterprise",
        pushed_ref=pushed_ref,
    )

    org_id = desk.org_id or "local"
    store.append_audit(
        owner_subject=owner_subject,
        org_id=org_id,
        action="enterprise_push",
        desk_id=desk.id,
        resource_ref=pushed_ref,
        metadata={
            "bundle_id": bundle.id,
            "work_id": work_id,
            "work_number": issue.get("number"),
            "moved_to_review": moved_to_review,
            "diff_files": int((bundle.diff_stat or {}).get("files", 0)),
            "evidence_verdicts": [str(ev.get("verdict") or "unknown") for ev in bundle.evidence],
            "policy_revision": guard.policy.revision,
        },
    )
    return {
        "bundle": updated_bundle.to_dict(),
        "workId": work_id,
        "workNumber": issue.get("number"),
        "commentId": comment["id"],
        "pushedRef": pushed_ref,
        "movedToReview": moved_to_review,
    }
