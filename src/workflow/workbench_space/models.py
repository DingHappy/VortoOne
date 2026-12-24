"""个人工具聚合空间（My Workbench）领域数据模型（ADR-043 Phase 1）。

纯数据结构与校验常量，不依赖存储、子进程或 Web 层；所有模块单向导入本模块，避免导入期环。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal, Mapping, Optional

DeskKind = Literal["code", "general"]
ExecutionHost = Literal["local_sidecar", "server_hosted"]
DeskStatus = Literal["active", "archived"]
ToolKind = Literal["agent_cli", "terminal", "interactive"]
ViewMode = Literal["structured", "terminal", "browser"]
SessionExecutionState = Literal[
    "idle",
    "queued",
    "running",
    "waiting_user",
    "quota_limited",
    "finished",
    "failed",
    "cancelled",
    "unknown",
]
AnnotationSide = Literal["old", "new"]
AnnotationStatus = Literal["open", "sent", "resolved", "outdated"]
StagingPushState = Literal["draft", "pushed_pr", "pushed_enterprise"]
EnterpriseResourceType = Literal["work", "channel_thread", "wiki_page"]
ModelPolicyMode = Literal["enterprise_gateway", "enterprise_or_byos", "local_default"]
DiffLineKind = Literal["context", "add", "del"]

DESK_KINDS: frozenset[str] = frozenset({"code", "general"})
EXECUTION_HOSTS: frozenset[str] = frozenset({"local_sidecar", "server_hosted"})
DESK_STATUSES: frozenset[str] = frozenset({"active", "archived"})
TOOL_KINDS: frozenset[str] = frozenset({"agent_cli", "terminal", "interactive"})
VIEW_MODES: frozenset[str] = frozenset({"structured", "terminal", "browser"})
SESSION_STATES: frozenset[str] = frozenset(
    {
        "idle",
        "queued",
        "running",
        "waiting_user",
        "quota_limited",
        "finished",
        "failed",
        "cancelled",
        "unknown",
    }
)
ACTIVE_SESSION_STATES: frozenset[str] = frozenset({"queued", "running", "waiting_user"})
ANNOTATION_SIDES: frozenset[str] = frozenset({"old", "new"})
ANNOTATION_STATUSES: frozenset[str] = frozenset({"open", "sent", "resolved", "outdated"})
STAGING_PUSH_STATES: frozenset[str] = frozenset({"draft", "pushed_pr", "pushed_enterprise"})
ENTERPRISE_RESOURCE_TYPES: frozenset[str] = frozenset({"work", "channel_thread", "wiki_page"})
MODEL_POLICY_MODES: frozenset[str] = frozenset(
    {"enterprise_gateway", "enterprise_or_byos", "local_default"}
)


class WorkbenchError(ValueError):
    """个人工具空间领域错误（参数无效、状态冲突或安全越界）。"""


class WorkbenchNotFound(KeyError):
    """请求的工作桌、会话、批注或暂存包不存在或不属于当前主体。"""


class WorkbenchConflict(WorkbenchError):
    """操作与当前运行状态冲突（例如删除仍有运行中会话的工作桌）。"""


class WorkbenchSecurityError(WorkbenchError):
    """路径逃逸、符号链接越界或策略拦截。"""


@dataclass(frozen=True)
class DeskRecord:
    id: str
    owner_subject: str
    title: str
    kind: DeskKind
    execution_host: ExecutionHost
    repo_root: Optional[str]
    base_branch: Optional[str]
    working_dir: str
    status: DeskStatus
    org_id: Optional[str]
    linked_work_id: Optional[str]
    policy_revision: int
    created_at: float
    updated_at: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ToolSessionRecord:
    id: str
    desk_id: str
    tool_id: str
    tool_kind: ToolKind
    title: str
    worktree_path: Optional[str]
    worktree_branch: Optional[str]
    base_commit: Optional[str]
    native_session_id: Optional[str]
    view_mode: ViewMode
    execution_state: SessionExecutionState
    execution_ref: Optional[dict[str, Any]]
    usage: Optional[dict[str, Any]]
    last_exit_code: Optional[int]
    created_at: float
    updated_at: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SessionEventRecord:
    seq: int
    session_id: str
    turn_id: Optional[str]
    event_type: str
    payload: dict[str, Any]
    tainted: bool
    created_at: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DiffAnnotationRecord:
    id: str
    desk_id: str
    session_id: str
    file_path: str
    side: AnnotationSide
    start_line: int
    end_line: int
    line_snippet: str
    comment: str
    status: AnnotationStatus
    sent_turn_id: Optional[str]
    created_at: float
    updated_at: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class StagingBundleRecord:
    id: str
    desk_id: str
    source_session_id: Optional[str]
    summary: str
    branch_name: Optional[str]
    head_commit: Optional[str]
    diff_stat: Optional[dict[str, Any]]
    evidence: tuple[dict[str, Any], ...]
    selected_items: tuple[str, ...]
    push_state: StagingPushState
    pushed_ref: Optional[str]
    created_at: float
    updated_at: float

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["evidence"] = list(self.evidence)
        data["selected_items"] = list(self.selected_items)
        return data


@dataclass(frozen=True)
class EnterpriseLinkRecord:
    id: str
    desk_id: str
    org_id: str
    resource_type: EnterpriseResourceType
    resource_id: str
    title: str
    snapshot: dict[str, Any]
    pulled_at: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DiffLine:
    kind: DiffLineKind
    old_lineno: Optional[int]
    new_lineno: Optional[int]
    text: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DiffHunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    header: str
    lines: tuple[DiffLine, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "old_start": self.old_start,
            "old_count": self.old_count,
            "new_start": self.new_start,
            "new_count": self.new_count,
            "header": self.header,
            "lines": [line.to_dict() for line in self.lines],
        }


@dataclass(frozen=True)
class FileDiff:
    path: str
    old_path: Optional[str]
    status: Literal["added", "modified", "deleted", "renamed", "untracked"]
    is_binary: bool
    additions: int
    deletions: int
    hunks: tuple[DiffHunk, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "old_path": self.old_path,
            "status": self.status,
            "is_binary": self.is_binary,
            "additions": self.additions,
            "deletions": self.deletions,
            "hunks": [hunk.to_dict() for hunk in self.hunks],
        }


@dataclass(frozen=True)
class WorktreeDiffSnapshot:
    worktree_path: str
    base_commit: str
    head_commit: str
    branch: str
    truncated: bool
    total_additions: int
    total_deletions: int
    files: tuple[FileDiff, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "worktree_path": self.worktree_path,
            "base_commit": self.base_commit,
            "head_commit": self.head_commit,
            "branch": self.branch,
            "truncated": self.truncated,
            "total_additions": self.total_additions,
            "total_deletions": self.total_deletions,
            "files": [item.to_dict() for item in self.files],
        }


@dataclass(frozen=True)
class ManagedWorktree:
    worktree_id: str
    repo_root: str
    worktree_path: str
    branch_name: str
    base_commit: str
    included_files: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PolicyEnvelope:
    schema_version: int
    org_id: str
    member_id: str
    revision: int
    model_mode: ModelPolicyMode
    allowed_providers: tuple[str, ...]
    monthly_budget_usd: Optional[float]
    allowed_tool_kinds: tuple[str, ...]
    allowed_harnesses: tuple[str, ...]
    allowed_mcp_servers: tuple[str, ...]
    allow_unlisted_local_mcp: bool
    enforce_taint_tracking: bool
    require_confirm_for: tuple[str, ...]
    dlp_redact_patterns: tuple[str, ...]
    sandbox_required: bool
    report_metadata_only: bool = True
    capture_prompt_content: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": self.schema_version,
            "orgId": self.org_id,
            "memberId": self.member_id,
            "revision": self.revision,
            "models": {
                "mode": self.model_mode,
                "allowedProviders": list(self.allowed_providers),
                "monthlyBudgetUsd": self.monthly_budget_usd,
            },
            "tools": {
                "allowedToolKinds": list(self.allowed_tool_kinds),
                "allowedHarnesses": list(self.allowed_harnesses),
                "allowedMcpServers": list(self.allowed_mcp_servers),
                "allowUnlistedLocalMcp": self.allow_unlisted_local_mcp,
            },
            "security": {
                "enforceTaintTracking": self.enforce_taint_tracking,
                "requireConfirmFor": list(self.require_confirm_for),
                "dlpRedactPatterns": list(self.dlp_redact_patterns),
                "sandboxRequired": self.sandbox_required,
            },
            "audit": {
                "reportMetadataOnly": self.report_metadata_only,
                "capturePromptContent": self.capture_prompt_content,
            },
        }


@dataclass(frozen=True)
class PolicyCheckResult:
    allowed: bool
    requires_confirm: bool
    reason: str
    policy_revision: int = 0
    details: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "requires_confirm": self.requires_confirm,
            "reason": self.reason,
            "policy_revision": self.policy_revision,
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class AuditLogRecord:
    """个人工具空间元数据审计记录（ADR-043 铁律 #2：默认仅记录元数据，绝不采集原始提示词或本地源码）。"""

    id: str
    owner_subject: str
    org_id: str
    action: str
    desk_id: Optional[str]
    resource_ref: Optional[str]
    metadata: dict[str, Any]
    created_at: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
