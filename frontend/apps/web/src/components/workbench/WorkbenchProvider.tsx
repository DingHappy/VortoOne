import {
  advertisedWorkbenchHost,
  createWorkbenchClient,
  decodeBase64Utf8,
  useMe,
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
import { createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { resolveEnterpriseOrgId } from "@/lib/space-mode";
import { STORAGE_KEYS, storage } from "@/lib/storage";

const MAX_PTY_CHARS = 180_000;

export interface WorkbenchContextValue {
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
  sessionAnnotations: Record<string, WorkbenchAnnotation[]>;
  diffRevision: Record<string, number>;
  quotaAlertBySession: Record<string, string>;
  refreshDesks: () => Promise<WorkbenchDesk[]>;
  refreshTools: () => Promise<void>;
  refreshSidecarHealth: () => Promise<WorkbenchSidecarHealth | null>;
  refreshEnterpriseWork: (orgId?: string) => Promise<WorkbenchEnterpriseWorkItem[]>;
  savePolicy: (nextPolicy: WorkbenchPolicyEnvelope, orgId?: string) => Promise<WorkbenchPolicyEnvelope>;
  loadSessionDetail: (sessionId: string) => Promise<void>;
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

export function WorkbenchProvider({ children }: { children: ReactNode }) {
  const me = useMe().data;
  const defaultOrgId = useMemo(
    () => resolveEnterpriseOrgId(me, storage.get(STORAGE_KEYS.lastOrg)) ?? "local",
    [me],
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
  const [enterpriseWork, setEnterpriseWork] = useState<WorkbenchEnterpriseWorkItem[]>([]);
  const [quotas, setQuotas] = useState<{ items: unknown[]; alerts: unknown[]; error?: string } | null>(null);
  const [ptyOutput, setPtyOutput] = useState<Record<string, string>>({});
  const [sessionEvents, setSessionEvents] = useState<Record<string, WorkbenchSessionEvent[]>>({});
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

  const updateSessionInState = useCallback((updated: WorkbenchSession) => {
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
  }, []);

  const refreshDesks = useCallback(async () => {
    try {
      setDesksError(null);
      const res = await client.listDesks();
      // Never attach the remote UI to an existing shell on the enterprise server.
      const desks = res.desks.filter((desk) => client.localAvailable || desk.execution_host === "server_hosted");
      setDesks(desks);
      return desks;
    } catch (err) {
      setDesksError(err instanceof Error ? err.message : String(err));
      return [];
    } finally {
      setLoadingDesks(false);
    }
  }, [client]);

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

  const refreshEnterpriseWork = useCallback(
    async (orgId?: string) => {
      try {
        const res = await client.listEnterpriseWork({ orgId: orgId || defaultOrgId || "local", limit: 30 });
        setEnterpriseWork(res.items);
        return res.items;
      } catch {
        return [];
      }
    },
    [client, defaultOrgId],
  );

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

  const loadSessionDetail = useCallback(
    async (sessionId: string) => {
      try {
        const res = await client.getSession(sessionId, { limit: 300 });
        updateSessionInState(res.session);
        setSessionEvents((prev) => ({ ...prev, [sessionId]: res.events }));
        setSessionAnnotations((prev) => ({ ...prev, [sessionId]: res.annotations }));
      } catch {
        // Ignore transient session load failures.
      }
    },
    [client, updateSessionInState],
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

  const setAnnotationsForSession = useCallback((sessionId: string, annotations: WorkbenchAnnotation[]) => {
    setSessionAnnotations((prev) => ({ ...prev, [sessionId]: annotations }));
  }, []);

  const bumpDiffRevision = useCallback((sessionId: string) => {
    setDiffRevision((prev) => ({ ...prev, [sessionId]: (prev[sessionId] ?? 0) + 1 }));
  }, []);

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
    void refreshEnterpriseWork();
    void refreshSidecarHealth();
    void client
      .getQuotas()
      .then((q) => setQuotas(q))
      .catch(() => null);
  }, [client, refreshDesks, refreshTools, refreshEnterpriseWork, refreshSidecarHealth]);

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
        const synthesized: WorkbenchSessionEvent = {
          seq: frame.seq,
          session_id: frame.sessionId,
          turn_id: null,
          event_type: frame.eventType,
          payload: frame.payload,
          tainted: false,
          created_at: Date.now() / 1000,
        };
        setSessionEvents((prev) => {
          const existing = prev[frame.sessionId] ?? [];
          if (existing.some((e) => e.seq === synthesized.seq)) return prev;
          return { ...prev, [frame.sessionId]: [...existing, synthesized] };
        });
        if (frame.eventType === "quota") {
          const msg = typeof frame.payload.message === "string" ? frame.payload.message : "";
          if (msg) {
            setQuotaAlertBySession((prev) => ({ ...prev, [frame.sessionId]: msg }));
          }
        }
      } else if (frame.event === "session.state") {
        setDesks((prev) =>
          prev.map((desk) => ({
            ...desk,
            sessions: (desk.sessions ?? []).map((s) =>
              s.id === frame.sessionId
                ? {
                    ...s,
                    execution_state: frame.state,
                    last_exit_code: frame.exitCode ?? s.last_exit_code,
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
  }, [socket]);

  const value = useMemo<WorkbenchContextValue>(
    () => ({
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
      sessionAnnotations,
      diffRevision,
      quotaAlertBySession,
      refreshDesks,
      refreshTools,
      refreshSidecarHealth,
      refreshEnterpriseWork,
      savePolicy,
      loadSessionDetail,
      loadPtyTail,
      clearPtyOutput,
      setSessionAnnotations: setAnnotationsForSession,
      bumpDiffRevision,
      updateSessionInState,
    }),
    [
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
      sessionAnnotations,
      diffRevision,
      quotaAlertBySession,
      refreshDesks,
      refreshTools,
      refreshSidecarHealth,
      refreshEnterpriseWork,
      savePolicy,
      loadSessionDetail,
      loadPtyTail,
      clearPtyOutput,
      setAnnotationsForSession,
      bumpDiffRevision,
      updateSessionInState,
    ],
  );

  return <WorkbenchContext.Provider value={value}>{children}</WorkbenchContext.Provider>;
}
