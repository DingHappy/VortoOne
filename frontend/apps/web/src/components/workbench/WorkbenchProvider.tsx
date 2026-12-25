import {
  advertisedWorkbenchHost,
  createWorkbenchClient,
  decodeBase64Utf8,
  useMe,
  useIssues,
  type WorkbenchAnnotation,
  type WorkbenchClient,
  type WorkbenchDesk,
  type WorkbenchEnterpriseWorkItem,
  type WorkbenchExecutionHost,
  type WorkbenchHostAdvertisement,
  type WorkbenchPolicyEnvelope,
  type WorkbenchSession,
  type WorkbenchSessionEvent,
  type WorkbenchSidecarHealth,
  WorkbenchSocket,
  type WorkbenchToolInfo,
  type WorkbenchWsServerFrame,
} from "@vortoone/client";
import { createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { resolveEnterpriseOrgId } from "@/lib/space-mode";
import { STORAGE_KEYS, storage } from "@/lib/storage";
import { SessionDrafts } from "./session-drafts";

const MAX_PTY_CHARS = 180_000;
const EVENT_PAGE_SIZE = 300;

interface SessionSync {
  // Only HTTP pages advance the cursor. A live frame can jump over a gap during reconnect.
  cursor: number;
  revision: number;
  pending: boolean;
  refreshAfterAck?: boolean;
  turnId?: string;
  previousTurnId?: string;
}

function mergeEvents(current: WorkbenchSessionEvent[], incoming: WorkbenchSessionEvent[]) {
  const events = new Map(current.map((ev) => [ev.seq, ev]));
  for (const ev of incoming) events.set(ev.seq, ev);
  return [...events.values()].sort((a, b) => a.seq - b.seq);
}

export function sessionBusy(session: WorkbenchSession) {
  return session.execution_state === "running" || session.execution_state === "queued";
}

export interface WorkbenchContextValue {
  orgId: string | null;
  client: WorkbenchClient;
  socket: WorkbenchSocket;
  hostInfo: WorkbenchHostAdvertisement | null;
  sidecarHealth: WorkbenchSidecarHealth | null;
  desks: WorkbenchDesk[];
  loadingDesks: boolean;
  desksError: string | null;
  tools: WorkbenchToolInfo[];
  toolsByHost: Record<WorkbenchExecutionHost, WorkbenchToolInfo[]>;
  policy: WorkbenchPolicyEnvelope | null;
  canEditPolicy: boolean;
  enterpriseWork: WorkbenchEnterpriseWorkItem[];
  quotas: { items: unknown[]; alerts: unknown[]; error?: string } | null;
  ptyOutput: Record<string, string>;
  sessionEvents: Record<string, WorkbenchSessionEvent[]>;
  sessionDrafts: SessionDrafts;
  sessionLoadErrors: Record<string, string>;
  sessionAnnotations: Record<string, WorkbenchAnnotation[]>;
  diffRevision: Record<string, number>;
  quotaAlertBySession: Record<string, string>;
  refreshDesks: () => Promise<WorkbenchDesk[]>;
  refreshTools: () => Promise<void>;
  refreshSidecarHealth: () => Promise<WorkbenchSidecarHealth | null>;
  refreshEnterpriseWork: () => Promise<void>;
  savePolicy: (nextPolicy: WorkbenchPolicyEnvelope, orgId?: string) => Promise<WorkbenchPolicyEnvelope>;
  loadSessionDetail: (sessionId: string) => Promise<void>;
  launchPrompt: (session: WorkbenchSession, text: string, annotationIds?: string[], tainted?: boolean) => Promise<void>;
  loadPtyTail: (sessionId: string) => Promise<void>;
  clearPtyOutput: (sessionId: string) => void;
  setSessionAnnotations: (sessionId: string, annotations: WorkbenchAnnotation[]) => void;
  bumpDiffRevision: (sessionId: string) => void;
  updateSessionInState: (session: WorkbenchSession) => void;
}

const WorkbenchContext = createContext<WorkbenchContextValue | null>(null);

export function useWorkbench(): WorkbenchContextValue {
  const ctx = useContext(WorkbenchContext);
  if (!ctx) throw new Error("useWorkbench must be used inside WorkbenchProvider");
  return ctx;
}

function appendPtyChunk(prev: string, chunk: string): string {
  const next = prev + chunk;
  return next.length > MAX_PTY_CHARS ? next.slice(next.length - MAX_PTY_CHARS) : next;
}

export function WorkbenchProvider({ children, orgId }: { children: ReactNode; orgId?: string | null }) {
  const me = useMe().data;
  const defaultOrgId = useMemo(
    () => resolveEnterpriseOrgId(me, orgId ?? storage.get(STORAGE_KEYS.lastOrg)) ?? "local",
    [me, orgId],
  );
  const [hostInfo, setHostInfo] = useState<WorkbenchHostAdvertisement | null>(() => advertisedWorkbenchHost());
  const [sidecarHealth, setSidecarHealth] = useState<WorkbenchSidecarHealth | null>(null);
  const [desks, setDesks] = useState<WorkbenchDesk[]>([]);
  const [loadingDesks, setLoadingDesks] = useState(true);
  const [desksError, setDesksError] = useState<string | null>(null);
  const [tools, setTools] = useState<WorkbenchToolInfo[]>([]);
  const [toolsByHost, setToolsByHost] = useState<Record<WorkbenchExecutionHost, WorkbenchToolInfo[]>>({
    local_sidecar: [],
    server_hosted: [],
  });
  const [policy, setPolicy] = useState<WorkbenchPolicyEnvelope | null>(null);
  const [canEditPolicy, setCanEditPolicy] = useState(false);
  // Share the board query with the workspace and the team. The legacy bridge's
  // capped preview drops older assignments and truncates descriptions.
  const issues = useIssues(defaultOrgId, "", "", !!orgId);
  const enterpriseWork = useMemo<WorkbenchEnterpriseWorkItem[]>(() => {
    if (!orgId || issues.isPlaceholderData || issues.isError) return [];
    const linked = new Map(desks.filter(d => d.status === "active" && d.org_id === orgId)
      .map(d => [d.linked_work_id, d.id]));
    return (issues.data ?? []).map(item => ({
      ...item, orgId, updated: item.updatedAt, linkedDeskId: linked.get(item.id) ?? null,
    }));
  }, [orgId, desks, issues.data, issues.isPlaceholderData, issues.isError]);
  const refetchIssues = issues.refetch;
  const refreshEnterpriseWork = useCallback(async () => {
    if (orgId) await refetchIssues();
  }, [orgId, refetchIssues]);
  const [quotas, setQuotas] = useState<{ items: unknown[]; alerts: unknown[]; error?: string } | null>(null);
  const [ptyOutput, setPtyOutput] = useState<Record<string, string>>({});
  const [sessionEvents, setSessionEvents] = useState<Record<string, WorkbenchSessionEvent[]>>({});
  const [sessionDrafts] = useState(() => new SessionDrafts());
  const [sessionLoadErrors, setSessionLoadErrors] = useState<Record<string, string>>({});
  const [sessionAnnotations, setSessionAnnotations] = useState<Record<string, WorkbenchAnnotation[]>>({});
  const [diffRevision, setDiffRevision] = useState<Record<string, number>>({});
  const [quotaAlertBySession, setQuotaAlertBySession] = useState<Record<string, string>>({});

  useEffect(() => {
    const onHostChanged = () => setHostInfo(advertisedWorkbenchHost());
    window.addEventListener("vortoone:workbench-host-changed", onHostChanged);
    return () => window.removeEventListener("vortoone:workbench-host-changed", onHostChanged);
  }, []);

  const hostedOnly = me?.organizations.find((org) => org.id === defaultOrgId)?.role === "member";
  const client = useMemo(() => createWorkbenchClient({ hostedOnly }), [hostedOnly]);
  const [socket] = useState(() => new WorkbenchSocket());
  const syncById = useRef(new Map<string, SessionSync>());
  const sessionSync = useCallback((id: string): SessionSync => {
    const entry = syncById.current.get(id) ?? { cursor: 0, revision: 0, pending: false };
    syncById.current.set(id, entry);
    return entry;
  }, []);

  const updateSessionInState = useCallback((updated: WorkbenchSession) => {
    sessionSync(updated.id).revision++;
    setDesks((prev) =>
      prev.map((desk) => {
        if (desk.id !== updated.desk_id) return desk;
        const list = desk.sessions ?? [];
        const exists = list.some((s) => s.id === updated.id);
        return {
          ...desk,
          sessions: exists ? list.map((s) => (s.id === updated.id ? updated : s)) : [...list, updated],
        };
      }),
    );
  }, [sessionSync]);

  const listRevision = useRef(0);
  const refreshDesks = useCallback(async () => {
    const revision = ++listRevision.current;
    try {
      setDesksError(null);
      const revisions = new Map([...syncById.current].map(([id, sync]) => [id, sync.revision]));
      const res = await client.listDesks();
      // Never attach the remote UI to an existing shell on the enterprise server.
      const desks = res.desks.filter((desk) => client.localAvailable || desk.execution_host === "server_hosted");
      // Only the latest successful list can invalidate drafts, never a failed or superseded fetch.
      if (revision !== listRevision.current) return desks;
      sessionDrafts.retain(new Set(desks.flatMap((desk) => (desk.sessions ?? []).map((s) => s.id))));
      // A desk refresh may have started before a prompt or its terminal frame.
      const changed = new Set([...syncById.current].filter(([id, sync]) =>
        sync.pending || sync.revision !== (revisions.get(id) ?? 0),
      ).map(([id]) => id));
      setDesks((previous) => {
        if (!changed.size) return desks;
        const sessions = new Map(previous.flatMap((d) => d.sessions ?? []).map((s) => [s.id, s]));
        return desks.map((desk) => ({
          ...desk,
          sessions: desk.sessions?.map((s) => (changed.has(s.id) ? sessions.get(s.id) ?? s : s)),
        }));
      });
      return desks;
    } catch (err) {
      if (revision === listRevision.current) setDesksError(err instanceof Error ? err.message : String(err));
      return [];
    } finally {
      if (revision === listRevision.current) setLoadingDesks(false);
    }
  }, [client, sessionDrafts]);

  const refreshTools = useCallback(async () => {
    try {
      const [localRes, hostedRes, polRes] = await Promise.all([
        client.localAvailable ? client.listTools("local_sidecar").catch(() => null) : null,
        client.listTools("server_hosted"),
        client.getPolicy().catch(() => null),
      ]);
      const hosted = hostedRes.tools.filter((tool) => tool.tool_id === "builtin" || tool.tool_id === "browser");
      setTools(localRes?.tools ?? hosted);
      setToolsByHost({
        local_sidecar: localRes?.tools ?? [],
        server_hosted: hosted,
      });
      setPolicy(polRes?.policy ?? hostedRes.policy);
      setCanEditPolicy(Boolean(polRes?.canEdit));
    } catch {
      // Keep previous catalog on transient failure.
    }
  }, [client]);

  const savePolicy = useCallback(
    async (nextPolicy: WorkbenchPolicyEnvelope, orgId = "") => {
      const res = await client.updatePolicy(nextPolicy, orgId);
      setPolicy(res.policy);
      setCanEditPolicy(res.canEdit);
      await refreshTools();
      return res.policy;
    },
    [client, refreshTools],
  );

  const setAnnotationsForSession = useCallback((sessionId: string, annotations: WorkbenchAnnotation[]) => {
    setSessionAnnotations((prev) => {
      const prior = new Map((prev[sessionId] ?? []).map((a) => [a.id, a]));
      return {
        ...prev,
        [sessionId]: annotations.map((a) => {
          // An older diff request can finish after the prompt acknowledging these annotations.
          const last = prior.get(a.id);
          return last && last.status === "sent" && a.status === "open" && last.updated_at >= a.updated_at ? last : a;
        }),
      };
    });
  }, []);

  const loadSessionDetail = useCallback(
    async (sessionId: string) => {
      const sync = sessionSync(sessionId);
      if (sync.pending) {
        // The server may not have accepted the prompt yet. Read after the ACK instead.
        sync.refreshAfterAck = true;
        return;
      }
      const revision = ++sync.revision;
      let afterSeq = sync.cursor;
      try {
        for (;;) {
          const res = await client.getSession(sessionId, { afterSeq, limit: EVENT_PAGE_SIZE });
          const lastSeq = res.events.at(-1)?.seq ?? afterSeq;
          if (res.events.length) {
            sync.cursor = Math.max(sync.cursor, lastSeq);
            setSessionEvents((prev) => ({
              ...prev,
              [sessionId]: mergeEvents(prev[sessionId] ?? [], res.events),
            }));
          }
          if (res.events.length < EVENT_PAGE_SIZE || lastSeq <= afterSeq) {
            if (sync.revision === revision && !sync.pending) {
              updateSessionInState(res.session);
              if (!res.events.length) {
                setSessionEvents((prev) => prev[sessionId] ? prev : { ...prev, [sessionId]: [] });
              }
              setAnnotationsForSession(sessionId, res.annotations);
              setSessionLoadErrors((prev) => {
                if (!prev[sessionId]) return prev;
                const next = { ...prev };
                delete next[sessionId];
                return next;
              });
            }
            break;
          }
          afterSeq = lastSeq;
        }
      } catch (err) {
        if (sync.revision === revision) {
          const message = err instanceof Error ? err.message : String(err);
          setSessionLoadErrors((prev) => ({ ...prev, [sessionId]: message }));
        }
      }
    },
    [client, sessionSync, setAnnotationsForSession, updateSessionInState],
  );

  const loadPtyTail = useCallback(
    async (sessionId: string) => {
      try {
        const res = await client.getPtyTail(sessionId);
        if (res.dataB64) {
          const decoded = decodeBase64Utf8(res.dataB64);
          setPtyOutput((prev) => ({ ...prev, [sessionId]: decoded }));
        }
      } catch {
        // Ignore when no PTY buffer exists yet.
      }
    },
    [client],
  );

  const clearPtyOutput = useCallback((sessionId: string) => {
    setPtyOutput((prev) => ({ ...prev, [sessionId]: "" }));
  }, []);

  const bumpDiffRevision = useCallback((sessionId: string) => {
    setDiffRevision((prev) => ({ ...prev, [sessionId]: (prev[sessionId] ?? 0) + 1 }));
  }, []);

  const markAnnotationsSent = useCallback((sessionId: string, ids: string[], turnId: string) => {
    if (!ids.length) return;
    setSessionAnnotations((prev) => ({
      ...prev,
      [sessionId]: (prev[sessionId] ?? []).map((a) =>
        a.status === "open" && ids.includes(a.id) ? { ...a, status: "sent", sent_turn_id: turnId } : a,
      ),
    }));
  }, []);

  const launchPrompt = useCallback(async (session: WorkbenchSession, text: string, annotationIds: string[] = [], tainted?: boolean) => {
    const sync = sessionSync(session.id);
    if (sync.pending || sessionBusy(session)) throw new Error("This session is already running.");
    sync.pending = true;
    const lastTurn = session.execution_ref?.turn_id;
    sync.previousTurnId = sync.turnId ?? (typeof lastTurn === "string" ? lastTurn : undefined);
    sync.turnId = undefined;
    // Render the pending state before POST. The ACK can arrive after the final socket frame.
    updateSessionInState({ ...session, execution_state: "running" });
    try {
      const ack = await client.sendPrompt(session.id, { text, annotationIds, tainted, wait: false });
      sync.turnId ??= ack.turnId;
      markAnnotationsSent(session.id, annotationIds, ack.turnId);
    } catch (err) {
      // A lost HTTP response does not mean rejection. The stream can prove acceptance first.
      if (sync.turnId) {
        markAnnotationsSent(session.id, annotationIds, sync.turnId);
        return;
      }
      sync.turnId = sync.previousTurnId;
      updateSessionInState(session);
      sync.refreshAfterAck = true;
      throw err;
    } finally {
      sync.pending = false;
      if (sync.refreshAfterAck) {
        sync.refreshAfterAck = false;
        void loadSessionDetail(session.id);
      }
    }
  }, [client, loadSessionDetail, markAnnotationsSent, sessionSync, updateSessionInState]);

  const refreshSidecarHealth = useCallback(async () => {
    if (!client.localAvailable) {
      setSidecarHealth(null);
      return null;
    }
    const health = await client.probeSidecarHealth(2500);
    setSidecarHealth(health);
    return health;
  }, [client]);

  useEffect(() => {
    void refreshDesks();
    void refreshTools();
    void refreshSidecarHealth();
    void client
      .getQuotas()
      .then((q) => setQuotas(q))
      .catch(() => null);
  }, [client, refreshDesks, refreshTools, refreshSidecarHealth]);

  useEffect(() => {
    socket.connect();
    const unsub = socket.onFrame((frame: WorkbenchWsServerFrame) => {
      if (frame.event === "pty.output") {
        const decoded = decodeBase64Utf8(frame.dataB64);
        setPtyOutput((prev) => ({
          ...prev,
          [frame.sessionId]: appendPtyChunk(prev[frame.sessionId] ?? "", decoded),
        }));
      } else if (frame.event === "session.event") {
        if (frame.eventType === "user_prompt" && frame.turnId) {
          const sync = sessionSync(frame.sessionId);
          if (frame.turnId !== sync.previousTurnId) sync.turnId = frame.turnId;
          if (Array.isArray(frame.payload.annotationIds)) {
            markAnnotationsSent(frame.sessionId, frame.payload.annotationIds, frame.turnId);
          }
        }
        const synthesized: WorkbenchSessionEvent = {
          seq: frame.seq,
          session_id: frame.sessionId,
          turn_id: frame.turnId ?? null,
          event_type: frame.eventType,
          payload: frame.payload,
          tainted: false,
          created_at: Date.now() / 1000,
        };
        setSessionEvents((prev) => {
          const existing = prev[frame.sessionId] ?? [];
          if (existing.some((e) => e.seq === synthesized.seq)) return prev;
          return { ...prev, [frame.sessionId]: (existing.at(-1)?.seq ?? 0) < frame.seq
            ? [...existing, synthesized] : mergeEvents(existing, [synthesized]) };
        });
        if (frame.eventType === "quota") {
          const msg = typeof frame.payload.message === "string" ? frame.payload.message : "";
          if (msg) {
            setQuotaAlertBySession((prev) => ({ ...prev, [frame.sessionId]: msg }));
          }
        }
      } else if (frame.event === "session.state") {
        const sync = sessionSync(frame.sessionId);
        const live = frame.state === "running" || frame.state === "queued";
        if (frame.turnId && frame.turnId === sync.previousTurnId) return;
        if (!live && frame.turnId && sync.turnId && sync.turnId !== frame.turnId) return;
        sync.revision++;
        if (frame.turnId) sync.turnId = frame.turnId;
        if (!live) bumpDiffRevision(frame.sessionId);
        setDesks((prev) =>
          prev.map((desk) => ({
            ...desk,
            sessions: (desk.sessions ?? []).map((s) =>
              s.id === frame.sessionId
                ? {
                    ...s,
                    execution_state: frame.state,
                    last_exit_code: frame.exitCode === undefined ? s.last_exit_code : frame.exitCode,
                    usage: frame.usage ? { ...(s.usage ?? {}), ...frame.usage } : s.usage,
                  }
                : s,
            ),
          })),
        );
      } else if (frame.event === "diff.dirty") {
        setDiffRevision((prev) => ({
          ...prev,
          [frame.sessionId]: (prev[frame.sessionId] ?? 0) + 1,
        }));
      }
    });
    return () => {
      unsub();
      socket.close();
    };
  }, [socket, bumpDiffRevision, markAnnotationsSent, sessionSync]);

  const value = useMemo<WorkbenchContextValue>(
    () => ({
      orgId: orgId ?? null,
      client,
      socket,
      hostInfo,
      sidecarHealth,
      desks,
      loadingDesks,
      desksError,
      tools,
      toolsByHost,
      policy,
      canEditPolicy,
      enterpriseWork,
      quotas,
      ptyOutput,
      sessionEvents,
      sessionDrafts,
      sessionLoadErrors,
      sessionAnnotations,
      diffRevision,
      quotaAlertBySession,
      refreshDesks,
      refreshTools,
      refreshSidecarHealth,
      refreshEnterpriseWork,
      savePolicy,
      loadSessionDetail,
      launchPrompt,
      loadPtyTail,
      clearPtyOutput,
      setSessionAnnotations: setAnnotationsForSession,
      bumpDiffRevision,
      updateSessionInState,
    }),
    [
      orgId,
      client,
      socket,
      hostInfo,
      sidecarHealth,
      desks,
      loadingDesks,
      desksError,
      tools,
      toolsByHost,
      policy,
      canEditPolicy,
      enterpriseWork,
      quotas,
      ptyOutput,
      sessionEvents,
      sessionDrafts,
      sessionLoadErrors,
      sessionAnnotations,
      diffRevision,
      quotaAlertBySession,
      refreshDesks,
      refreshTools,
      refreshSidecarHealth,
      refreshEnterpriseWork,
      savePolicy,
      loadSessionDetail,
      launchPrompt,
      loadPtyTail,
      clearPtyOutput,
      setAnnotationsForSession,
      bumpDiffRevision,
      updateSessionInState,
    ],
  );

  return <WorkbenchContext.Provider value={value}>{children}</WorkbenchContext.Provider>;
}
