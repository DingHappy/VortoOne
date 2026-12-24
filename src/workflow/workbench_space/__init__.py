"""个人工具聚合空间（My Workbench）公开领域接口（ADR-043 Phase 1）。"""

from __future__ import annotations

from src.workflow.workbench_space.diff_engine import (
    collect_worktree_diff,
    format_annotations_prompt,
    reconcile_annotations,
)
from src.workflow.workbench_space.models import (
    ACTIVE_SESSION_STATES,
    DeskRecord,
    DiffAnnotationRecord,
    DiffHunk,
    DiffLine,
    EnterpriseLinkRecord,
    FileDiff,
    ManagedWorktree,
    PolicyCheckResult,
    PolicyEnvelope,
    SessionEventRecord,
    StagingBundleRecord,
    ToolSessionRecord,
    WorkbenchConflict,
    WorkbenchError,
    WorkbenchNotFound,
    WorkbenchSecurityError,
    WorktreeDiffSnapshot,
)
from src.workflow.workbench_space.policy_guard import (
    POLICY_SCHEMA_VERSION,
    PolicyGuard,
    local_default_policy,
    parse_policy_envelope,
)
from src.workflow.workbench_space.service import WorkbenchService
from src.workflow.workbench_space.store import (
    DEFAULT_PTY_LOG_MAX_BYTES,
    DEFAULT_PTY_TAIL_BYTES,
    SCHEMA_VERSION,
    WorkbenchStore,
)
from src.workflow.workbench_space.worktree_pool import (
    BRANCH_PREFIX,
    WORKBENCH_PREFIX,
    create_managed_worktree,
    list_managed_worktrees,
    remove_managed_worktree,
    resolve_git_repo_root,
    resolve_within_worktree,
    worktree_status,
)

__all__ = [
    "ACTIVE_SESSION_STATES",
    "BRANCH_PREFIX",
    "DEFAULT_PTY_LOG_MAX_BYTES",
    "DEFAULT_PTY_TAIL_BYTES",
    "POLICY_SCHEMA_VERSION",
    "SCHEMA_VERSION",
    "WORKBENCH_PREFIX",
    "DeskRecord",
    "DiffAnnotationRecord",
    "DiffHunk",
    "DiffLine",
    "EnterpriseLinkRecord",
    "FileDiff",
    "ManagedWorktree",
    "PolicyCheckResult",
    "PolicyEnvelope",
    "PolicyGuard",
    "SessionEventRecord",
    "StagingBundleRecord",
    "ToolSessionRecord",
    "WorkbenchConflict",
    "WorkbenchError",
    "WorkbenchNotFound",
    "WorkbenchSecurityError",
    "WorkbenchService",
    "WorkbenchStore",
    "WorktreeDiffSnapshot",
    "collect_worktree_diff",
    "create_managed_worktree",
    "format_annotations_prompt",
    "list_managed_worktrees",
    "local_default_policy",
    "parse_policy_envelope",
    "reconcile_annotations",
    "remove_managed_worktree",
    "resolve_git_repo_root",
    "resolve_within_worktree",
    "worktree_status",
]
