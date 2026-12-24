/**
 * Personal Tool Aggregation Space (My Workbench) TypeScript contracts (ADR-043 Phase 1).
 * Kept separate from `types.ts` so the workbench surface stays modular and self-contained.
 */

export type WorkbenchDeskKind = "code" | "general";
export type WorkbenchExecutionHost = "local_sidecar" | "server_hosted";
export type WorkbenchDeskStatus = "active" | "archived";
export type WorkbenchToolKind = "agent_cli" | "terminal" | "interactive";
export type WorkbenchViewMode = "structured" | "terminal" | "browser";
export type WorkbenchSessionState =
  | "idle"
  | "queued"
  | "running"
  | "waiting_user"
  | "quota_limited"
  | "finished"
  | "failed"
  | "cancelled"
  | "unknown";
export type WorkbenchAnnotationSide = "old" | "new";
export type WorkbenchAnnotationStatus = "open" | "sent" | "resolved" | "outdated";
export type WorkbenchStagingPushState = "draft" | "pushed_pr" | "pushed_enterprise";
export type WorkbenchModelPolicyMode = "enterprise_gateway" | "enterprise_or_byos" | "local_default";

export interface WorkbenchPolicyEnvelope {
  schemaVersion: number;
  orgId: string;
  memberId: string;
  revision: number;
  models: {
    mode: WorkbenchModelPolicyMode;
    allowedProviders: string[];
    monthlyBudgetUsd: number | null;
  };
  tools: {
    allowedToolKinds: WorkbenchToolKind[];
    allowedHarnesses: string[];
    allowedMcpServers: string[];
    allowUnlistedLocalMcp: boolean;
  };
  security: {
    enforceTaintTracking: boolean;
    requireConfirmFor: string[];
    dlpRedactPatterns: string[];
    sandboxRequired: boolean;
  };
  audit: {
    reportMetadataOnly: boolean;
    capturePromptContent: boolean;
  };
}

export interface WorkbenchToolInfo {
  tool_id: string;
  name: string;
  vendor: string;
  tool_kind: WorkbenchToolKind;
  status: "ready" | "cli_missing" | "shell_disabled" | "unavailable";
  binary_name: string;
  binary_path: string | null;
  capabilities: string[];
  summary_zh: string;
  summary_en: string;
  install_url: string;
  auth_command: string;
  policyAllowed: boolean;
  policyReason: string;
  isCustom?: boolean;
}

export interface WorkbenchSession {
  id: string;
  desk_id: string;
  tool_id: string;
  tool_kind: WorkbenchToolKind;
  title: string;
  worktree_path: string | null;
  worktree_branch: string | null;
  base_commit: string | null;
  native_session_id: string | null;
  view_mode: WorkbenchViewMode;
  execution_state: WorkbenchSessionState;
  execution_ref: Record<string, unknown> | null;
  usage: {
    input_tokens?: number | null;
    output_tokens?: number | null;
    cost_usd?: number | null;
  } | null;
  last_exit_code: number | null;
  created_at: number;
  updated_at: number;
  ptyActive?: boolean;
}

export interface WorkbenchDesk {
  id: string;
  owner_subject: string;
  title: string;
  kind: WorkbenchDeskKind;
  execution_host: WorkbenchExecutionHost;
  repo_root: string | null;
  base_branch: string | null;
  working_dir: string;
  status: WorkbenchDeskStatus;
  org_id: string | null;
  linked_work_id: string | null;
  policy_revision: number;
  created_at: number;
  updated_at: number;
  sessions?: WorkbenchSession[];
}

export interface WorkbenchSessionEvent {
  seq: number;
  session_id: string;
  turn_id: string | null;
  event_type: string;
  payload: Record<string, unknown>;
  tainted: boolean;
  created_at: number;
}

export interface WorkbenchAnnotation {
  id: string;
  desk_id: string;
  session_id: string;
  file_path: string;
  side: WorkbenchAnnotationSide;
  start_line: number;
  end_line: number;
  line_snippet: string;
  comment: string;
  status: WorkbenchAnnotationStatus;
  sent_turn_id: string | null;
  created_at: number;
  updated_at: number;
}

export interface WorkbenchDiffLine {
  kind: "context" | "add" | "del";
  old_lineno: number | null;
  new_lineno: number | null;
  text: string;
}

export interface WorkbenchDiffHunk {
  old_start: number;
  old_count: number;
  new_start: number;
  new_count: number;
  header: string;
  lines: WorkbenchDiffLine[];
}

export interface WorkbenchFileDiff {
  path: string;
  old_path: string | null;
  status: "added" | "modified" | "deleted" | "renamed" | "untracked";
  is_binary: boolean;
  additions: number;
  deletions: number;
  hunks: WorkbenchDiffHunk[];
}

export interface WorkbenchDiffSnapshot {
  worktree_path: string;
  base_commit: string;
  head_commit: string;
  branch: string;
  truncated: boolean;
  total_additions: number;
  total_deletions: number;
  files: WorkbenchFileDiff[];
}

export interface WorkbenchStagingEvidence {
  evidence_id: string;
  kind: string;
  command?: string;
  verdict: "passed" | "failed" | "unknown";
  exit_code?: number | null;
  summary: string;
  observed_at: number;
  verified_revision?: string;
}

export interface WorkbenchStagingBundle {
  id: string;
  desk_id: string;
  source_session_id: string | null;
  summary: string;
  branch_name: string | null;
  head_commit: string | null;
  diff_stat: {
    files: number;
    additions: number;
    deletions: number;
    paths?: string[];
    truncated?: boolean;
  } | null;
  evidence: WorkbenchStagingEvidence[];
  selected_items: string[];
  push_state: WorkbenchStagingPushState;
  pushed_ref: string | null;
  created_at: number;
  updated_at: number;
}

export interface WorkbenchHostAdvertisement {
  localOrigin: string;
  mode: "local_sidecar" | "same_origin";
}

export interface WorkbenchEnterpriseWorkItem {
  id: string;
  number: number;
  title: string;
  description: string;
  status: string;
  priority: string;
  assignee: { type: string; id: string } | null;
  labels: string[];
  dueDate: string | null;
  criteria: Array<{ text: string; done?: boolean }>;
  channelId: string | null;
  updated: string | null;
  orgId: string;
  linkedDeskId: string | null;
}

export interface WorkbenchEnterpriseLink {
  id: string;
  desk_id: string;
  org_id: string;
  resource_type: "work" | "channel_thread" | "wiki_page";
  resource_id: string;
  title: string;
  snapshot: Record<string, unknown>;
  pulled_at: number;
}

export interface WorkbenchAuditEntry {
  id: string;
  owner_subject: string;
  org_id: string;
  action: string;
  desk_id: string | null;
  resource_ref: string | null;
  metadata: Record<string, unknown>;
  created_at: number;
}

export interface WorkbenchPullResult {
  desk: WorkbenchDesk;
  link: WorkbenchEnterpriseLink;
  contextPath: string;
  reused: boolean;
}

export interface WorkbenchPushResult {
  bundle: WorkbenchStagingBundle;
  workId: string;
  workNumber: number | null;
  commentId: string;
  pushedRef: string;
  movedToReview: boolean;
}

export interface OidcPublicProvider {
  id: string;
  name: string;
  issuer: string;
}

export interface OidcAdminProvider extends OidcPublicProvider {
  clientId: string;
  hasClientSecret: boolean;
  authorizationEndpoint: string;
  tokenEndpoint: string;
  jwksUri: string;
  userinfoEndpoint: string;
  scopes: string;
  allowedDomains: string[];
  autoProvision: boolean;
  enabled: boolean;
  updatedAt: number;
}

export interface OidcProviderPreset {
  id: string;
  labelZh: string;
  labelEn: string;
  defaultName: string;
  issuerPlaceholder: string;
  suggestedIssuer: string;
  scopes: string;
  discover: boolean;
  userinfoEndpoint: string;
  hintZh: string;
  hintEn: string;
}

export interface OidcStartResult {
  providerId: string;
  state: string;
  authorizationUrl: string;
}

export interface OidcBoundIdentity {
  accountId: string;
  memberId: string;
  email: string;
  name: string;
  authMode: "external_only" | "hybrid";
  issuer: string;
  subject: string;
  status: "active" | "revoked";
  activeExternalSessions: number;
  created: string;
}

export interface WorkbenchAdminToolRow {
  toolId: string;
  toolKind: WorkbenchToolKind;
  sessionCount: number;
  activeCount: number;
}

export interface WorkbenchAdminSubjectRow {
  ownerSubject: string;
  displayName: string;
  email: string;
  memberId: string;
  isOwner: boolean;
  deskCount: number;
  activeDeskCount: number;
  localDeskCount: number;
  hostedDeskCount: number;
  sessionCount: number;
  activeSessionCount: number;
  pushedCount: number;
  lastActivityAt: number;
}

export interface WorkbenchAdminOverview {
  windowDays: number;
  metadataOnly: boolean;
  totals: {
    subjects: number;
    desks: number;
    activeDesks: number;
    localDesks: number;
    hostedDesks: number;
    sessions: number;
    activeSessions: number;
    stagingBundles: number;
    pushedBundles: number;
    pullCount: number;
    pushCount: number;
    auditEventsInWindow: number;
  };
  byTool: WorkbenchAdminToolRow[];
  bySubject: WorkbenchAdminSubjectRow[];
  recentAudit: WorkbenchAuditEntry[];
  policy: {
    revision: number;
    modelMode: WorkbenchModelPolicyMode;
    enforceTaintTracking: boolean;
    sandboxRequired: boolean;
    reportMetadataOnly: boolean;
  };
  quotas: {
    items: Array<Record<string, unknown>>;
    alerts: Array<Record<string, unknown>>;
    error?: string;
  };
}

export interface WorkbenchSidecarHealth {
  mode: "local_sidecar" | "same_origin";
  localOrigin: string;
  enterpriseOrigin: string;
  dualConnection: boolean;
  reachable: boolean;
  latencyMs: number | null;
  error?: string;
}

export interface WorkbenchManagedWorktree {
  worktree_id: string;
  worktree_path: string;
  branch: string;
  head_commit: string;
  dirty: boolean;
  staged?: number;
  unstaged?: number;
  untracked?: number;
  unreadable?: boolean;
  orphaned: boolean;
  attachedSessions: Array<{
    sessionId: string;
    deskId: string;
    title: string;
    toolId: string;
  }>;
}

export type WorkbenchCustomToolProtocol = "acp" | "stream_json" | "cli_text";

export interface WorkbenchCustomTool {
  toolId: string;
  name: string;
  vendor: string;
  protocol: WorkbenchCustomToolProtocol;
  binaryName: string;
  extraArgs: string[];
  promptFlag: string;
  summary: string;
  installUrl: string;
  authCommand: string;
  createdAt: number;
  updatedAt: number;
}

export interface WorkbenchExternalIde {
  id: string;
  name: string;
  available: boolean;
}

export interface WorkbenchRepoBootstrap {
  repoRoot: string;
  configFile: string | null;
  hasConfig: boolean;
  setupScript: string;
  archiveScript: string;
  hasSetupScript: boolean;
  hasArchiveScript: boolean;
  scriptHash: string;
  startupPolicy: string;
  sharedDirectories: string[];
  includedFiles: string[];
  defaultTabs: Array<{ title: string; toolId?: string; command?: string }>;
  warnings: string[];
  trusted: boolean;
  trustedBy: string;
  trustedAt: number | null;
}

export interface WorkbenchBootstrapRunResult {
  ranScript: boolean;
  exitCode: number | null;
  output: string;
  durationMs: number;
  configFile: string | null;
  linkedSharedDirs: string[];
  skippedSharedDirs: string[];
  includedFiles: string[];
  hasSetupScript: boolean;
  scriptHash: string;
}

export interface WorkbenchGitPrCheck {
  name: string;
  status: string;
}

export interface WorkbenchGitPrInfo {
  number: number | null;
  url: string;
  state: string;
  title: string;
  isDraft: boolean;
  baseBranch: string;
  headBranch: string;
  checks: WorkbenchGitPrCheck[];
}

export interface WorkbenchGitStatus {
  worktreePath: string;
  branch: string;
  headCommit: string;
  baseCommit: string;
  protectedBranch: boolean;
  remote: string;
  remoteUrl: string;
  ahead: number;
  behind: number;
  dirty: boolean;
  stagedFiles: string[];
  unstagedFiles: string[];
  untrackedFiles: string[];
  excludedPaths: string[];
  stagedCount: number;
  unstagedCount: number;
  untrackedCount: number;
  ghAvailable: boolean;
  pullRequest: WorkbenchGitPrInfo | null;
}

/** Exact published revision and redacted push destination presented to the user. */
export interface WorkbenchGitConfirmation {
  expectedBranch: string;
  expectedHead: string;
  expectedRemoteUrl: string;
}

export interface WorkbenchGitCommitResult {
  headCommit: string;
  branch: string;
  message: string;
  committedFiles: string[];
  committedCount: number;
}

export interface WorkbenchGitPushResult {
  remote: string;
  branch: string;
  headCommit: string;
  output: string;
}

export interface WorkbenchGitPrCreateResult {
  url: string;
  number: number | null;
  title: string;
  branch: string;
  baseBranch: string;
  draft: boolean;
  bundle: WorkbenchStagingBundle | null;
  bundleWarning?: string;
}

export type WorkbenchFleetLane = "attention" | "running" | "review" | "idle";

export interface WorkbenchFleetSessionCard {
  deskId: string;
  deskTitle: string;
  deskKind: WorkbenchDeskKind;
  executionHost: WorkbenchExecutionHost;
  linkedWorkId: string | null;
  sessionId: string;
  sessionTitle: string;
  toolId: string;
  toolKind: WorkbenchToolKind;
  executionState: WorkbenchSessionState;
  lane: WorkbenchFleetLane;
  branch: string;
  openAnnotations: number;
  worktreeDirty: boolean;
  changedFiles: number;
  usage: {
    input_tokens?: number | null;
    output_tokens?: number | null;
    cost_usd?: number | null;
  };
  latestSnippet: string;
  updatedAt: number;
}

export interface WorkbenchFleetSummary {
  activeDesks: number;
  totalSessions: number;
  attentionCount: number;
  runningCount: number;
  reviewCount: number;
  idleCount: number;
  totalInputTokens: number;
  totalOutputTokens: number;
  totalCostUsd: number;
}

export interface WorkbenchFleetOverview {
  summary: WorkbenchFleetSummary;
  sessions: WorkbenchFleetSessionCard[];
}

export interface WorkbenchFileEntry {
  path: string;
  name: string;
  kind: "dir" | "file";
  size: number;
  dirty: boolean;
}

export interface WorkbenchFileTree {
  dir: string;
  query: string;
  entries: WorkbenchFileEntry[];
  truncated: boolean;
}

export interface WorkbenchFileContent {
  path: string;
  content: string;
  size: number;
  sha256: string;
  lineCount: number;
}

export interface WorkbenchFileWriteResult {
  path: string;
  size: number;
  sha256: string;
  lineCount: number;
}

export interface WorkbenchFanoutTaskInput {
  toolId: string;
  title?: string;
  prompt: string;
  createWorktree: true;
}

export interface WorkbenchFanoutRequest {
  requestId: string;
  tasks: WorkbenchFanoutTaskInput[];
}

export interface WorkbenchFanoutSpawned {
  taskIndex: number;
  session: WorkbenchSession;
  sessionId: string;
  toolId: string;
  title: string;
  branch: string;
  turnId: string;
  state: string;
}

export interface WorkbenchFanoutResult {
  requestId: string;
  spawned: Array<WorkbenchFanoutSpawned | {
    taskIndex: number;
    sessionId: string;
    turnId: string;
    state: "deleted";
  }>;
  failed: { taskIndex: number; detail: string; sessionId?: string; retryable: boolean }[];
}

export type WorkbenchWsServerFrame =
  | { event: "subscribed"; deskId: string }
  | { event: "pty.output"; sessionId: string; dataB64: string }
  | { event: "session.event"; sessionId: string; turnId?: string; seq: number; eventType: string; payload: Record<string, unknown> }
  | {
      event: "session.state";
      sessionId: string;
      turnId?: string;
      state: WorkbenchSessionState;
      exitCode?: number | null;
      usage?: { input_tokens?: number | null; output_tokens?: number | null; cost_usd?: number | null } | null;
    }
  | ({ event: "diff.dirty"; deskId: string; sessionId: string } & (
      | { changedFiles: number; additions: number; deletions: number }
      | { changedFiles?: never; additions?: never; deletions?: never }
    ))
  | { event: "prompt.accepted"; turnId: string; state: string; sessionId: string }
  | { event: "error"; status?: number; detail: string };
