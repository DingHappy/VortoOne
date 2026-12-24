/**
 * Personal Tool Aggregation Space (My Workbench) HTTP + WebSocket client (ADR-043 Phase 1 PR-3).
 * HTTP and WebSocket share the authenticated workspace origin. A Tauri
 * advertisement alone grants no authenticated connection to another server.
 */

import { isLoopback } from "../lib/server";
import type { FetchLike } from "./http";
import type {
  OidcAdminProvider,
  OidcBoundIdentity,
  OidcProviderPreset,
  OidcPublicProvider,
  OidcStartResult,
  WorkbenchAdminOverview,
  WorkbenchAnnotation,
  WorkbenchAnnotationSide,
  WorkbenchAnnotationStatus,
  WorkbenchAuditEntry,
  WorkbenchBootstrapRunResult,
  WorkbenchCustomTool,
  WorkbenchCustomToolProtocol,
  WorkbenchDesk,
  WorkbenchDeskKind,
  WorkbenchDeskStatus,
  WorkbenchDiffSnapshot,
  WorkbenchEnterpriseLink,
  WorkbenchEnterpriseWorkItem,
  WorkbenchExecutionHost,
  WorkbenchExternalIde,
  WorkbenchFanoutResult,
  WorkbenchFanoutRequest,
  WorkbenchFileContent,
  WorkbenchFileTree,
  WorkbenchFileWriteResult,
  WorkbenchFleetOverview,
  WorkbenchGitCommitResult,
  WorkbenchGitConfirmation,
  WorkbenchGitPrCreateResult,
  WorkbenchGitPushResult,
  WorkbenchGitStatus,
  WorkbenchHostAdvertisement,
  WorkbenchManagedWorktree,
  WorkbenchPolicyEnvelope,
  WorkbenchPullResult,
  WorkbenchPushResult,
  WorkbenchRepoBootstrap,
  WorkbenchSession,
  WorkbenchSessionEvent,
  WorkbenchSidecarHealth,
  WorkbenchStagingBundle,
  WorkbenchToolInfo,
  WorkbenchWsServerFrame,
} from "./workbench-types";

export class WorkbenchApiError extends Error {
  status: number;
  detail: string;
  constructor(status: number, detail: string) {
    super(detail || `Workbench API error (${status})`);
    this.name = "WorkbenchApiError";
    this.status = status;
    this.detail = detail;
  }
}

/** Reads the Tauri-advertised local loopback sidecar origin, if present and valid loopback. */
export function advertisedWorkbenchHost(): WorkbenchHostAdvertisement | null {
  const g = globalThis as unknown as { __vortooneWorkbench?: unknown };
  const raw = g.__vortooneWorkbench;
  if (!raw || typeof raw !== "object") return null;
  const candidate = raw as { localOrigin?: unknown; mode?: unknown };
  if (typeof candidate.localOrigin !== "string" || !candidate.localOrigin) return null;
  try {
    const parsed = new URL(candidate.localOrigin);
    if (
      parsed.protocol !== "http:" ||
      !["127.0.0.1", "localhost", "[::1]"].includes(parsed.hostname)
    ) {
      return null;
    }
    const mode = candidate.mode === "local_sidecar" ? "local_sidecar" : "same_origin";
    return { localOrigin: parsed.origin, mode };
  } catch {
    return null;
  }
}

/** Resolves the base origin for `/api/workbench/*` calls (empty string = current origin). */
export function resolveWorkbenchOrigin(explicitOrigin?: string): string {
  return explicitOrigin?.replace(/\/+$/, "") ?? "";
}

/** An empty string means the signed-in origin, including in the desktop webview. */
export function resolveEnterpriseOrigin(
  explicitEnterpriseOrigin?: string,
  explicitBaseOrigin?: string,
): string {
  if (explicitEnterpriseOrigin !== undefined) return explicitEnterpriseOrigin.replace(/\/+$/, "");
  if (explicitBaseOrigin !== undefined) return explicitBaseOrigin.replace(/\/+$/, "");
  return "";
}

export function workbenchWsUrl(origin = resolveWorkbenchOrigin()): string {
  const base =
    origin ||
    (typeof window !== "undefined" && window.location?.origin ? window.location.origin : "http://127.0.0.1:8080");
  const url = new URL("/ws/workbench", base);
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  return url.toString();
}

export interface WorkbenchClientOptions {
  baseOrigin?: string;
  enterpriseOrigin?: string;
  /** A member using a loopback server still has hosted-only access. */
  hostedOnly?: boolean;
  fetch?: FetchLike;
  headers?: () => Record<string, string>;
}

export function createWorkbenchClient(options: WorkbenchClientOptions = {}) {
  const origin = resolveWorkbenchOrigin(options.baseOrigin);
  const entOrigin = resolveEnterpriseOrigin(options.enterpriseOrigin, options.baseOrigin);
  const currentOrigin = typeof window !== "undefined" ? window.location.origin : "";
  const server = origin || currentOrigin;
  // Pull and Push resolve work IDs against the Board on the desk's own server.
  // Until an authenticated handoff exists, never mix two stores or share request headers.
  if (server !== (entOrigin || currentOrigin)) {
    throw new WorkbenchApiError(400, "Workbench and enterprise must use the same origin. Open the enterprise workspace to use hosted desks.");
  }
  const localAvailable = !options.hostedOnly && isLoopback(server);
  const defaultHost: WorkbenchExecutionHost = localAvailable ? "local_sidecar" : "server_hosted";
  const fetchFn: FetchLike =
    options.fetch ?? ((input, init) => globalThis.fetch(input, init));

  // Creation and enterprise Pull both default to local execution on the server.
  // Always choose a host explicitly and never transmit a local path to a remote server.
  function deskInput<T extends {
    executionHost?: WorkbenchExecutionHost;
    kind?: WorkbenchDeskKind;
    workingDir?: string;
    repoRoot?: string;
    baseBranch?: string;
  }>(input: T) {
    const executionHost = input.executionHost ?? defaultHost;
    if (!localAvailable && executionHost === "local_sidecar") {
      throw new WorkbenchApiError(403, "Open the local workspace to use local tools.");
    }
    if (executionHost === "local_sidecar") return { ...input, executionHost };
    const { workingDir, repoRoot, baseBranch, ...hosted } = input;
    return { ...hosted, executionHost, ...(input.kind && { kind: "general" }) };
  }

  async function sendRequest<T>(targetOrigin: string, method: string, path: string, body?: unknown): Promise<T> {
    const headers: Record<string, string> = {
      ...(options.headers ? options.headers() : {}),
    };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
    }
    const res = await fetchFn(`${targetOrigin}${path}`, {
      method,
      headers,
      credentials: "include",
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
    if (res.status === 204) return undefined as T;
    const text = await res.text();
    let parsed: unknown = null;
    if (text) {
      try {
        parsed = JSON.parse(text);
      } catch {
        parsed = { detail: text };
      }
    }
    if (!res.ok) {
      const detail =
        parsed && typeof parsed === "object" && "detail" in parsed && typeof (parsed as { detail: unknown }).detail === "string"
          ? (parsed as { detail: string }).detail
          : `Request failed (${res.status})`;
      throw new WorkbenchApiError(res.status, detail);
    }
    return parsed as T;
  }

  function request<T>(method: string, path: string, body?: unknown): Promise<T> {
    return sendRequest<T>(origin, method, path, body);
  }

  function enterpriseRequest<T>(method: string, path: string, body?: unknown): Promise<T> {
    return sendRequest<T>(entOrigin, method, path, body);
  }

  return {
    origin: () => origin,
    enterpriseOrigin: () => entOrigin,
    localAvailable,
    defaultHost,

    listTools(executionHost: WorkbenchExecutionHost = defaultHost) {
      const q = new URLSearchParams({ executionHost });
      return request<{ tools: WorkbenchToolInfo[]; policy: WorkbenchPolicyEnvelope }>(
        "GET",
        `/api/workbench/tools?${q.toString()}`,
      );
    },

    getQuotas() {
      return request<{ items: unknown[]; alerts: unknown[]; error?: string }>("GET", "/api/workbench/quotas");
    },

    listCustomTools() {
      return request<{ tools: WorkbenchCustomTool[] }>("GET", "/api/workbench/custom-tools");
    },

    registerCustomTool(input: {
      toolId: string;
      name: string;
      vendor?: string;
      protocol: WorkbenchCustomToolProtocol;
      binaryName: string;
      extraArgs?: string[];
      promptFlag?: string;
      summary?: string;
      installUrl?: string;
      authCommand?: string;
    }) {
      return request<{ tool: WorkbenchCustomTool }>("POST", "/api/workbench/custom-tools", input);
    },

    deleteCustomTool(toolId: string) {
      return request<void>("DELETE", `/api/workbench/custom-tools/${encodeURIComponent(toolId)}`);
    },

    listDesks(status?: WorkbenchDeskStatus) {
      const suffix = status ? `?status=${encodeURIComponent(status)}` : "";
      return request<{ desks: WorkbenchDesk[] }>("GET", `/api/workbench/desks${suffix}`);
    },

    async createDesk(input: {
      title: string;
      kind?: WorkbenchDeskKind;
      workingDir?: string;
      repoRoot?: string;
      baseBranch?: string;
      executionHost?: WorkbenchExecutionHost;
      orgId?: string;
      linkedWorkId?: string;
    }) {
      return request<{ desk: WorkbenchDesk }>("POST", "/api/workbench/desks", deskInput(input));
    },

    updateDesk(deskId: string, input: { title?: string; status?: WorkbenchDeskStatus }) {
      return request<{ desk: WorkbenchDesk }>(
        "PATCH",
        `/api/workbench/desks/${encodeURIComponent(deskId)}`,
        input,
      );
    },

    deleteDesk(deskId: string, opts: { cleanupWorktrees?: boolean; force?: boolean } = {}) {
      const q = new URLSearchParams();
      if (opts.cleanupWorktrees !== undefined) q.set("cleanupWorktrees", String(opts.cleanupWorktrees));
      if (opts.force !== undefined) q.set("force", String(opts.force));
      const suffix = q.toString() ? `?${q.toString()}` : "";
      return request<void>("DELETE", `/api/workbench/desks/${encodeURIComponent(deskId)}${suffix}`);
    },

    listDeskWorktrees(deskId: string) {
      return request<{ worktrees: WorkbenchManagedWorktree[] }>(
        "GET",
        `/api/workbench/desks/${encodeURIComponent(deskId)}/worktrees`,
      );
    },

    pruneDeskWorktrees(deskId: string, input: { deleteBranches?: boolean; force?: boolean } = {}) {
      return request<{ removed: string[]; skippedDirty: string[] }>(
        "POST",
        `/api/workbench/desks/${encodeURIComponent(deskId)}/worktrees/prune`,
        input,
      );
    },

    createSession(
      deskId: string,
      input: {
        toolId: string;
        title?: string;
        createWorktree?: boolean;
        coordinator?: boolean;
        startPty?: boolean;
        cols?: number;
        rows?: number;
      },
    ) {
      return request<{ session: WorkbenchSession }>(
        "POST",
        `/api/workbench/desks/${encodeURIComponent(deskId)}/sessions`,
        input,
      );
    },

    getSession(sessionId: string, opts: { afterSeq?: number; limit?: number } = {}) {
      const q = new URLSearchParams();
      if (opts.afterSeq !== undefined) q.set("afterSeq", String(opts.afterSeq));
      if (opts.limit !== undefined) q.set("limit", String(opts.limit));
      const suffix = q.toString() ? `?${q.toString()}` : "";
      return request<{
        session: WorkbenchSession;
        events: WorkbenchSessionEvent[];
        annotations: WorkbenchAnnotation[];
      }>("GET", `/api/workbench/sessions/${encodeURIComponent(sessionId)}${suffix}`);
    },

    getPtyTail(sessionId: string, maxBytes = 131072) {
      return request<{ sessionId: string; dataB64: string }>(
        "GET",
        `/api/workbench/sessions/${encodeURIComponent(sessionId)}/pty-tail?maxBytes=${maxBytes}`,
      );
    },

    sendPrompt(
      sessionId: string,
      input: { text?: string; annotationIds?: string[]; tainted?: boolean; wait?: boolean },
    ) {
      return request<{
        turnId: string;
        state: string;
        text?: string;
        error?: string;
        exitCode?: number | null;
        rateLimited?: boolean;
        session?: WorkbenchSession;
      }>("POST", `/api/workbench/sessions/${encodeURIComponent(sessionId)}/prompt`, input);
    },

    handoverSession(
      sessionId: string,
      input: { targetToolId: string; title?: string; note?: string },
    ) {
      return request<{ session: WorkbenchSession }>(
        "POST",
        `/api/workbench/sessions/${encodeURIComponent(sessionId)}/handover`,
        input,
      );
    },

    stopSession(sessionId: string, interruptOnly = false) {
      return request<{ session: WorkbenchSession }>(
        "POST",
        `/api/workbench/sessions/${encodeURIComponent(sessionId)}/stop`,
        { interruptOnly },
      );
    },

    deleteSession(
      sessionId: string,
      opts: { cleanupWorktree?: boolean; deleteBranch?: boolean; force?: boolean } = {},
    ) {
      const q = new URLSearchParams();
      if (opts.cleanupWorktree !== undefined) q.set("cleanupWorktree", String(opts.cleanupWorktree));
      if (opts.deleteBranch !== undefined) q.set("deleteBranch", String(opts.deleteBranch));
      if (opts.force !== undefined) q.set("force", String(opts.force));
      const suffix = q.toString() ? `?${q.toString()}` : "";
      return request<void>("DELETE", `/api/workbench/sessions/${encodeURIComponent(sessionId)}${suffix}`);
    },

    getSessionDiff(sessionId: string) {
      return request<{ diff: WorkbenchDiffSnapshot; outdatedAnnotationIds: string[] }>(
        "GET",
        `/api/workbench/sessions/${encodeURIComponent(sessionId)}/diff`,
      );
    },

    listAnnotations(sessionId: string, status?: WorkbenchAnnotationStatus) {
      const suffix = status ? `?status=${encodeURIComponent(status)}` : "";
      return request<{ annotations: WorkbenchAnnotation[] }>(
        "GET",
        `/api/workbench/sessions/${encodeURIComponent(sessionId)}/annotations${suffix}`,
      );
    },

    createAnnotation(
      sessionId: string,
      input: {
        filePath: string;
        side?: WorkbenchAnnotationSide;
        startLine: number;
        endLine: number;
        lineSnippet?: string;
        comment: string;
      },
    ) {
      return request<{ annotation: WorkbenchAnnotation }>(
        "POST",
        `/api/workbench/sessions/${encodeURIComponent(sessionId)}/annotations`,
        input,
      );
    },

    updateAnnotation(
      annotationId: string,
      input: { comment?: string; status?: WorkbenchAnnotationStatus },
    ) {
      return request<{ annotation: WorkbenchAnnotation }>(
        "PATCH",
        `/api/workbench/annotations/${encodeURIComponent(annotationId)}`,
        input,
      );
    },

    deleteAnnotation(annotationId: string) {
      return request<void>("DELETE", `/api/workbench/annotations/${encodeURIComponent(annotationId)}`);
    },

    createStagingBundle(
      deskId: string,
      input: {
        sourceSessionId?: string;
        summary?: string;
        verifyCommand?: string;
        selectedItems?: string[];
      },
    ) {
      return request<{ bundle: WorkbenchStagingBundle }>(
        "POST",
        `/api/workbench/desks/${encodeURIComponent(deskId)}/staging`,
        input,
      );
    },

    listStagingBundles(deskId: string) {
      return request<{ bundles: WorkbenchStagingBundle[] }>(
        "GET",
        `/api/workbench/desks/${encodeURIComponent(deskId)}/staging`,
      );
    },

    pushStagingBundle(
      deskId: string,
      bundleId: string,
      input: { targetWorkId?: string; moveToReview?: boolean; allowFailedEvidence?: boolean } = {},
    ) {
      return request<WorkbenchPushResult>(
        "POST",
        `/api/workbench/desks/${encodeURIComponent(deskId)}/staging/${encodeURIComponent(bundleId)}/push`,
        input,
      );
    },

    getPolicy() {
      return enterpriseRequest<{ policy: WorkbenchPolicyEnvelope; canEdit: boolean }>("GET", "/api/workbench/policy");
    },

    updatePolicy(policy: WorkbenchPolicyEnvelope, orgId = "") {
      return enterpriseRequest<{ policy: WorkbenchPolicyEnvelope; canEdit: boolean }>("PUT", "/api/workbench/policy", {
        policy,
        orgId,
      });
    },

    listAudit(opts: { orgId?: string; limit?: number } = {}) {
      const q = new URLSearchParams();
      if (opts.orgId) q.set("orgId", opts.orgId);
      if (opts.limit !== undefined) q.set("limit", String(opts.limit));
      const suffix = q.toString() ? `?${q.toString()}` : "";
      return enterpriseRequest<{ items: WorkbenchAuditEntry[] }>("GET", `/api/workbench/audit${suffix}`);
    },

    getAdminOverview(opts: { orgId?: string; days?: number } = {}) {
      const q = new URLSearchParams();
      if (opts.orgId) q.set("orgId", opts.orgId);
      if (opts.days !== undefined) q.set("days", String(opts.days));
      const suffix = q.toString() ? `?${q.toString()}` : "";
      return enterpriseRequest<WorkbenchAdminOverview>("GET", `/api/workbench/admin/overview${suffix}`);
    },

    listEnterpriseWork(opts: { orgId?: string; includeDone?: boolean; limit?: number } = {}) {
      const q = new URLSearchParams();
      if (opts.orgId) q.set("orgId", opts.orgId);
      if (opts.includeDone) q.set("includeDone", "true");
      if (opts.limit !== undefined) q.set("limit", String(opts.limit));
      const suffix = q.toString() ? `?${q.toString()}` : "";
      return enterpriseRequest<{ items: WorkbenchEnterpriseWorkItem[] }>(
        "GET",
        `/api/workbench/enterprise/work${suffix}`,
      );
    },

    async pullEnterpriseWork(input: {
      workId: string;
      orgId?: string;
      workingDir?: string;
      repoRoot?: string;
      baseBranch?: string;
      executionHost?: WorkbenchExecutionHost;
    }) {
      return request<WorkbenchPullResult>("POST", "/api/workbench/enterprise/pull", deskInput(input));
    },

    listDeskLinks(deskId: string) {
      return request<{ links: WorkbenchEnterpriseLink[] }>(
        "GET",
        `/api/workbench/desks/${encodeURIComponent(deskId)}/links`,
      );
    },

    exportAuditUrl(format: "jsonl" | "csv" = "jsonl", orgId?: string): string {
      const q = new URLSearchParams({ format });
      if (orgId) q.set("orgId", orgId);
      return `${entOrigin}/api/workbench/audit/export?${q.toString()}`;
    },

    async probeSidecarHealth(timeoutMs = 2500): Promise<WorkbenchSidecarHealth> {
      const advertised = advertisedWorkbenchHost();
      const localOrigin = origin;
      const mode: "local_sidecar" | "same_origin" =
        localAvailable && advertised?.mode === "local_sidecar" ? "local_sidecar" : "same_origin";
      const dualConnection = false;
      const started = Date.now();
      const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
      const timer =
        controller !== null ? setTimeout(() => controller.abort(), Math.max(250, timeoutMs)) : null;
      try {
        const res = await fetchFn(`${localOrigin}/api/health`, {
          method: "GET",
          credentials: "include",
          signal: controller?.signal,
        });
        return {
          mode,
          localOrigin,
          enterpriseOrigin: entOrigin,
          dualConnection,
          reachable: res.ok,
          latencyMs: Date.now() - started,
          ...(res.ok ? {} : { error: `HTTP ${res.status}` }),
        };
      } catch (err) {
        return {
          mode,
          localOrigin,
          enterpriseOrigin: entOrigin,
          dualConnection,
          reachable: false,
          latencyMs: null,
          error: err instanceof Error ? err.message : String(err),
        };
      } finally {
        if (timer !== null) clearTimeout(timer);
      }
    },

    listOidcProviders() {
      return enterpriseRequest<{ providers: OidcPublicProvider[] }>("GET", "/api/auth/oidc/providers");
    },

    startOidcLogin(providerId: string, returnTo = "/workbench", desktopRequestId?: string) {
      return enterpriseRequest<OidcStartResult>("POST", "/api/auth/oidc/start", {
        providerId,
        returnTo,
        desktopRequestId,
      });
    },

    listAdminOidcProviders() {
      return enterpriseRequest<{ providers: OidcAdminProvider[]; presets?: OidcProviderPreset[] }>(
        "GET",
        "/api/auth/oidc/admin/providers",
      );
    },

    saveAdminOidcProvider(input: {
      id?: string;
      name: string;
      issuer: string;
      clientId: string;
      clientSecret?: string;
      authorizationEndpoint?: string;
      tokenEndpoint?: string;
      jwksUri?: string;
      userinfoEndpoint?: string;
      scopes?: string;
      allowedDomains?: string[];
      autoProvision?: boolean;
      enabled?: boolean;
      discover?: boolean;
    }) {
      return enterpriseRequest<{ provider: OidcAdminProvider }>("POST", "/api/auth/oidc/admin/providers", input);
    },

    deleteAdminOidcProvider(providerId: string) {
      return enterpriseRequest<void>("DELETE", `/api/auth/oidc/admin/providers/${encodeURIComponent(providerId)}`);
    },

    listAdminOidcIdentities() {
      return enterpriseRequest<{ identities: OidcBoundIdentity[] }>("GET", "/api/auth/oidc/admin/identities");
    },

    unbindAdminOidcIdentity(memberId: string) {
      return enterpriseRequest<{
        unbound: boolean;
        memberId: string;
        email: string;
        issuer: string;
        authMode: string;
        revokedSessions: number;
      }>("DELETE", `/api/auth/oidc/admin/identities/${encodeURIComponent(memberId)}`);
    },

    // Phase 8: Fleet Overview, Worktree Bootstrap, External IDEs & GitOps
    getFleet(executionHost?: WorkbenchExecutionHost) {
      const effectiveHost = !localAvailable ? "server_hosted" : executionHost;
      const suffix = effectiveHost ? `?executionHost=${encodeURIComponent(effectiveHost)}` : "";
      return request<WorkbenchFleetOverview>("GET", `/api/workbench/fleet${suffix}`);
    },

    listExternalIdes() {
      return request<{ ides: WorkbenchExternalIde[] }>("GET", "/api/workbench/ides");
    },

    getDeskBootstrap(deskId: string) {
      return request<{ bootstrap: WorkbenchRepoBootstrap }>(
        "GET",
        `/api/workbench/desks/${encodeURIComponent(deskId)}/bootstrap`,
      );
    },

    trustDeskBootstrap(deskId: string, input: { scriptHash: string; trusted: boolean }) {
      return request<{ bootstrap: WorkbenchRepoBootstrap }>(
        "POST",
        `/api/workbench/desks/${encodeURIComponent(deskId)}/bootstrap/trust`,
        input,
      );
    },

    runSessionBootstrap(sessionId: string) {
      return request<WorkbenchBootstrapRunResult>(
        "POST",
        `/api/workbench/sessions/${encodeURIComponent(sessionId)}/bootstrap/run`,
      );
    },

    openSessionInIde(sessionId: string, ideId: string) {
      return request<{ launched: boolean; ideId: string; name: string; path: string }>(
        "POST",
        `/api/workbench/sessions/${encodeURIComponent(sessionId)}/open-ide`,
        { ideId },
      );
    },

    getSessionGitStatus(sessionId: string, opts: { includePr?: boolean } = {}) {
      const suffix = opts.includePr === false ? "?includePr=false" : "";
      return request<{ git: WorkbenchGitStatus }>(
        "GET",
        `/api/workbench/sessions/${encodeURIComponent(sessionId)}/git/status${suffix}`,
      );
    },

    commitSessionGit(
      sessionId: string,
      input: { message: string; expectedPaths: string[]; paths?: string[]; stageAll?: boolean },
    ) {
      return request<WorkbenchGitCommitResult>(
        "POST",
        `/api/workbench/sessions/${encodeURIComponent(sessionId)}/git/commit`,
        input,
      );
    },

    pushSessionGit(
      sessionId: string,
      input: WorkbenchGitConfirmation & { remote?: string; confirmed: boolean; tainted?: boolean },
    ) {
      return request<WorkbenchGitPushResult>(
        "POST",
        `/api/workbench/sessions/${encodeURIComponent(sessionId)}/git/push`,
        input,
      );
    },

    createSessionPr(
      sessionId: string,
      input: WorkbenchGitConfirmation & {
        title: string;
        body?: string;
        baseBranch?: string;
        draft?: boolean;
        stagingBundleId?: string;
        confirmed: boolean;
        tainted?: boolean;
      },
    ) {
      return request<WorkbenchGitPrCreateResult>(
        "POST",
        `/api/workbench/sessions/${encodeURIComponent(sessionId)}/git/pr`,
        input,
      );
    },

    // Phase 9: Worktree Files Quick-Editor & Coordinator Fan-out
    listSessionFiles(
      sessionId: string,
      opts: { dir?: string; query?: string; limit?: number } = {},
    ) {
      const q = new URLSearchParams();
      if (opts.dir) q.set("dir", opts.dir);
      if (opts.query) q.set("query", opts.query);
      if (opts.limit !== undefined) q.set("limit", String(opts.limit));
      const suffix = q.toString() ? `?${q.toString()}` : "";
      return request<WorkbenchFileTree>(
        "GET",
        `/api/workbench/sessions/${encodeURIComponent(sessionId)}/files${suffix}`,
      );
    },

    readSessionFile(sessionId: string, path: string) {
      const q = new URLSearchParams({ path });
      return request<WorkbenchFileContent>(
        "GET",
        `/api/workbench/sessions/${encodeURIComponent(sessionId)}/files/content?${q.toString()}`,
      );
    },

    writeSessionFile(
      sessionId: string,
      input: { path: string; content: string; expectedSha256?: string },
    ) {
      return request<WorkbenchFileWriteResult>(
        "PUT",
        `/api/workbench/sessions/${encodeURIComponent(sessionId)}/files/content`,
        input,
      );
    },

    fanoutDeskWorkers(deskId: string, input: WorkbenchFanoutRequest) {
      return request<WorkbenchFanoutResult>(
        "POST",
        `/api/workbench/desks/${encodeURIComponent(deskId)}/fanout`,
        input,
      );
    },
  };
}

export type WorkbenchClient = ReturnType<typeof createWorkbenchClient>;

export function encodeBase64Utf8(text: string): string {
  const bytes = new TextEncoder().encode(text);
  let binary = "";
  for (let i = 0; i < bytes.length; i += 1) binary += String.fromCharCode(bytes[i] ?? 0);
  return btoa(binary);
}

export function decodeBase64Utf8(b64: string): string {
  if (!b64) return "";
  const binary = atob(b64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  return new TextDecoder("utf-8", { fatal: false }).decode(bytes);
}

/** Lightweight live WebSocket controller for `/ws/workbench`. */
export class WorkbenchSocket {
  private ws: WebSocket | null = null;
  private listeners = new Set<(frame: WorkbenchWsServerFrame) => void>();
  private subscribedDesks = new Set<string>();
  private closed = false;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private readonly urlProvider: () => string;

  constructor(origin?: string) {
    this.urlProvider = () => workbenchWsUrl(origin !== undefined ? origin : resolveWorkbenchOrigin());
  }

  connect(): void {
    if (this.ws || typeof WebSocket === "undefined") return;
    this.closed = false;
    const sock = new WebSocket(this.urlProvider());
    this.ws = sock;
    sock.addEventListener("open", () => {
      if (this.ws !== sock) return;
      for (const deskId of this.subscribedDesks) {
        this.sendRaw({ op: "subscribe", deskId });
      }
    });
    sock.addEventListener("message", (ev) => {
      if (this.ws !== sock || typeof ev.data !== "string") return;
      try {
        const frame = JSON.parse(ev.data) as WorkbenchWsServerFrame;
        for (const cb of this.listeners) cb(frame);
      } catch {
        // Ignore malformed frames
      }
    });
    sock.addEventListener("close", () => {
      if (this.ws !== sock) return;
      this.ws = null;
      if (!this.closed && this.reconnectTimer === null) {
        this.reconnectTimer = setTimeout(() => {
          this.reconnectTimer = null;
          this.connect();
        }, 1500);
      }
    });
  }

  onFrame(listener: (frame: WorkbenchWsServerFrame) => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  subscribeDesk(deskId: string): void {
    this.subscribedDesks.add(deskId);
    this.sendRaw({ op: "subscribe", deskId });
  }

  sendPtyInput(sessionId: string, text: string): void {
    this.sendRaw({ op: "pty.input", sessionId, dataB64: encodeBase64Utf8(text) });
  }

  resizePty(sessionId: string, cols: number, rows: number): void {
    this.sendRaw({ op: "pty.resize", sessionId, cols, rows });
  }

  sendPrompt(sessionId: string, text: string, annotationIds: string[] = []): void {
    this.sendRaw({ op: "session.prompt", sessionId, text, annotationIds });
  }

  interruptSession(sessionId: string): void {
    this.sendRaw({ op: "session.interrupt", sessionId });
  }

  close(): void {
    this.closed = true;
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.ws?.close();
    this.ws = null;
    this.listeners.clear();
  }

  private sendRaw(payload: Record<string, unknown>): void {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(payload));
    }
  }
}
