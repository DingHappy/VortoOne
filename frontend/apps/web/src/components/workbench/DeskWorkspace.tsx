import { Link } from "@tanstack/react-router";
import { WorkbenchApiError, type WorkbenchDesk, type WorkbenchFanoutRequest, type WorkbenchSession } from "@vortoone/client";
import { Alert, Button, Dialog, DialogBody, DialogFooter, Field, Icon, Input, Select, Textarea } from "@vortoone/ui";
import { type FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { PaneDivider } from "./PaneDivider";
import { AgentStructuredView } from "./AgentStructuredView";
import { type PrimaryPane, selectPrimaryTab } from "./review-helpers";
import { SessionTabBar, type WorkbenchTabId } from "./SessionTabBar";
import { toolIcon } from "./tool-meta";
import { sessionBusy, useWorkbench } from "./WorkbenchProvider";
import { useWorktreeFiles } from "./use-worktree-files";
import { WorktreeFilesView } from "./WorktreeFilesView";

function errorMessage(err: unknown) {
  return err instanceof Error ? err.message : String(err);
}

type Pair = [WorkbenchSession, WorkbenchSession];
type BroadcastDraft = {
  text: string;
  pending?: boolean;
  retryIds?: string[];
  error?: string;
};

function pairKey(pair: Pair) {
  return JSON.stringify(pair.map((s) => s.id).sort());
}

function isIsolatedPair(desk: WorkbenchDesk, pair: Pair) {
  // Server-managed paths are absolute and canonical. Handovers can share one worktree.
  const normalize = (path: string | null) => path?.trim().replaceAll("\\", "/").replace(/\/+$/, "");
  const [left, right] = pair;
  return desk.kind === "code" && desk.execution_host === "local_sidecar" && !!desk.repo_root &&
    left.id !== right.id && left.tool_id !== right.tool_id && left.tool_id !== "builtin" && right.tool_id !== "builtin" &&
    normalize(left.worktree_path) !== normalize(right.worktree_path) &&
    pair.every((s) => {
      const path = normalize(s.worktree_path);
      return s.desk_id === desk.id && s.tool_kind === "agent_cli" && path &&
        path !== normalize(desk.repo_root) && path !== normalize(desk.working_dir);
    });
}

export interface DeskWorkspaceProps {
  desk: WorkbenchDesk;
  selection?: PrimaryPane;
  onSelectionChange?: (selection: PrimaryPane) => Promise<void>;
  /** Extension slots wired in PR-5 (Diff annotations, Browser preview, Context/Staging drawer). */
  renderDiff?: (
    session: WorkbenchSession | null,
    onSwitchToSession: (sessionId: string) => void,
    onEditFile?: (filePath: string) => void,
    onFileCount?: (count: number) => void,
  ) => React.ReactNode;
  renderBrowser?: (
    session: WorkbenchSession,
    agentSessions: WorkbenchSession[],
    onSwitchToSession: (sessionId: string) => void,
  ) => React.ReactNode;
  renderDrawer?: (
    desk: WorkbenchDesk,
    session: WorkbenchSession | null,
    onHandoverCreated: (session: WorkbenchSession) => void,
  ) => React.ReactNode;
}

export function DeskWorkspace({ desk, selection, onSelectionChange, renderDiff, renderBrowser, renderDrawer }: DeskWorkspaceProps) {
  const { t } = useTranslation();
  const {
    enterpriseWork, orgId, client, socket, toolsByHost, sessionDrafts, sessionAnnotations, diffRevision, refreshDesks, updateSessionInState,
    launchPrompt, loadSessionDetail, bumpDiffRevision,
  } = useWorkbench();
  const linkedTask = enterpriseWork.find(item => item.id === desk.linked_work_id &&
    item.orgId === orgId && (!desk.org_id || desk.org_id === "local" || item.orgId === desk.org_id));
  const deskTools = toolsByHost[desk.execution_host];
  const compareAiTools = useMemo(
    () => desk.kind === "code" && desk.execution_host === "local_sidecar" && desk.repo_root
      ? deskTools.filter((x) => x.tool_kind === "agent_cli" && x.tool_id !== "builtin" && x.policyAllowed && x.status === "ready")
      : [],
    [deskTools, desk.kind, desk.execution_host, desk.repo_root],
  );

  const sessions = desk.sessions ?? [];
  const [localSelection, setLocalSelection] = useState<PrimaryPane>({ sessionId: null, showDiff: false });
  const primary = selection ?? localSelection;
  const [splitSessions, setSplitSessions] = useState<string[]>([]);
  const [splitRequested, setSplitMode] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(() =>
    !!renderDrawer && desk.kind === "code" && sessions.length > 0 && !primary.showFiles && !primary.showDiff &&
      (typeof window === "undefined" || window.innerWidth > 1100),
  );
  const [changedFileCount, setChangedFileCount] = useState(0);

  // Dual-Engine Parallel Compare dialog & broadcast bar state
  const [compareOpen, setCompareOpen] = useState(false);
  const [leftToolId, setLeftToolId] = useState<string>("");
  const [rightToolId, setRightToolId] = useState<string>("");
  const [comparePrompt, setComparePrompt] = useState("");
  const [launchingCompare, setLaunchingCompare] = useState(false);
  const [compareErr, setCompareErr] = useState<string | null>(null);
  const [created, setCreated] = useState(new Map<string, WorkbenchSession>());
  const [drafts, setDrafts] = useState<Record<string, BroadcastDraft>>({});

  useEffect(() => socket.onFrame((frame) => {
    if (frame.event !== "subscribed" || frame.deskId !== desk.id) return;
    // Resubscription does not replay messages or the terminal state missed while offline.
    for (const session of sessions) {
      if (session.tool_kind !== "agent_cli") continue;
      void loadSessionDetail(session.id);
      bumpDiffRevision(session.id);
    }
  }), [desk.id, socket, sessions, loadSessionDetail, bumpDiffRevision]);

  // Phase 9: Worktree Files quick-jump target & Coordinator Fan-out dialog state
  const files = useWorktreeFiles(desk);
  const [editTargets, setEditTargets] = useState<Record<string, string>>({});
  const [findRequest, setFindRequest] = useState(0);
  const rememberFile = useCallback((id: string, path: string) => {
    setEditTargets((prev) => prev[id] === path ? prev : { ...prev, [id]: path });
  }, []);
  const [fanoutOpen, setFanoutOpen] = useState(false);
  const [fanoutRows, setFanoutRows] = useState<Array<{ toolId: string; title: string; prompt: string }>>([
    { toolId: "", title: "", prompt: "" },
    { toolId: "", title: "", prompt: "" },
  ]);
  const [launchingFanout, setLaunchingFanout] = useState(false);
  const [fanoutErr, setFanoutErr] = useState<string | null>(null);
  const [uncertainRequest, setUncertainRequest] = useState<WorkbenchFanoutRequest | null>(null);
  const [spawnedIds, setSpawnedIds] = useState<string[]>([]);

  const showFilesTab = desk.kind === "code" && desk.execution_host === "local_sidecar" && client.localAvailable;
  const agentSessions = useMemo(() => sessions.filter((s) => s.tool_kind === "agent_cli"), [sessions]);

  useEffect(() => {
    socket.subscribeDesk(desk.id);
  }, [desk.id, socket]);

  const activeSession = sessions.find((s) => s.id === primary.sessionId) ?? sessions[0] ?? null;
  const activeId = activeSession?.id ?? null;
  const reviewTab = showFilesTab && activeId ? (primary.showDiff ? "diff" : primary.showFiles && activeSession?.worktree_path ? "files" : null) : null;
  const otherSession = sessions.find((s) => s.id !== activeId);
  const canSplit = !!activeId && (showFilesTab || !!otherSession);
  const splitMode = splitRequested && canSplit;
  // File-only sessions can review and edit side by side even with no configured model.
  const filePair = splitMode && !!reviewTab && activeSession?.tool_id === "builtin" && !!activeSession.worktree_path;
  const primaryTab = filePair ? "diff" : splitMode ? activeId : reviewTab ?? activeId;
  // Keep both panes mounted while the router moves focus between them. The
  // other member of the pair is always the secondary, even during navigation.
  const partner = splitSessions.find((id) => id !== activeId && sessions.some((s) => s.id === id));
  const secondaryTab = filePair ? "files" : reviewTab ?? partner ?? (showFilesTab ? "diff" : otherSession?.id ?? null);

  // Async creates/deletes from a previous desk must not navigate the user back to it.
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  useEffect(() => {
    if (!canSplit) setSplitMode(false);
  }, [canSplit]);

  const setPrimaryTab = useCallback((tab: WorkbenchTabId | null) => {
    if (!mounted.current) return;
    if ((tab === "files" || tab === "diff") && !showFilesTab) return;
    if (tab === "files" && !activeSession?.worktree_path) return;
    if (tab === "files" || tab === "diff") setDrawerOpen(false);
    // Promoting the right pane swaps its position with the left. Review actions
    // always target the primary session, even if the review itself is on the right.
    if (splitMode && activeId && tab && tab === secondaryTab && tab !== "files" && tab !== "diff") {
      setSplitSessions([activeId, tab]);
    }
    const next = selectPrimaryTab({ sessionId: activeId, showDiff: false }, tab);
    if (onSelectionChange) return onSelectionChange(next);
    setLocalSelection(next);
  }, [activeId, activeSession?.worktree_path, splitMode, secondaryTab, showFilesTab, onSelectionChange]);

  const setSecondaryTab = (tab: WorkbenchTabId) => {
    if (tab === "diff" || tab === "files") {
      void setPrimaryTab(tab);
    } else if (tab === activeId) {
      if (secondaryTab && !reviewTab && secondaryTab !== "diff") void setPrimaryTab(secondaryTab);
    } else if (activeId) {
      setSplitSessions([tab, activeId]);
      if (reviewTab) void setPrimaryTab(activeId);
    }
  };
  const toggleSplit = useCallback(() => {
    if (!canSplit) return;
    if (!splitMode) setDrawerOpen(false);
    setSplitMode((v) => !v);
  }, [canSplit, splitMode]);

  // Workbench keyboard shortcuts: ⌘\ split, ⌘. drawer, Alt+1..9 tabs, Alt+D diff, Alt+F files
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key === "\\") {
        e.preventDefault();
        toggleSplit();
        return;
      }
      if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key === ".") {
        e.preventDefault();
        setDrawerOpen((v) => !v);
        return;
      }
      if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "p" &&
          showFilesTab && activeSession?.worktree_path && !document.querySelector('[role="dialog"]')) {
        e.preventDefault();
        setFindRequest((n) => n + 1);
        void setPrimaryTab("files");
        return;
      }
      const tag = (e.target as HTMLElement | null)?.tagName;
      const inEditable = tag === "INPUT" || tag === "TEXTAREA" || (e.target as HTMLElement | null)?.isContentEditable;
      if (inEditable) return;
      if (e.altKey && !e.metaKey && !e.ctrlKey) {
        if (e.key >= "1" && e.key <= "9") {
          const target = sessions[Number(e.key) - 1];
          if (target) {
            e.preventDefault();
            setPrimaryTab(target.id);
          }
          return;
        }
        if (e.key.toLowerCase() === "d" && showFilesTab) {
          e.preventDefault();
          setPrimaryTab("diff");
          return;
        }
        if (e.key.toLowerCase() === "f" && showFilesTab && activeSession?.worktree_path) {
          e.preventDefault();
          setPrimaryTab("files");
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [sessions, activeSession?.worktree_path, setPrimaryTab, toggleSplit, showFilesTab]);

  const splitPair = useMemo<[WorkbenchSession, WorkbenchSession] | null>(() => {
    if (
      !splitMode ||
      !primaryTab ||
      !secondaryTab ||
      primaryTab === "diff" ||
      secondaryTab === "diff" ||
      primaryTab === "files" ||
      secondaryTab === "files"
    ) {
      return null;
    }
    if (primaryTab === secondaryTab) return null;
    const left = sessions.find((s) => s.id === primaryTab);
    const right = sessions.find((s) => s.id === secondaryTab);
    if (!left || !right || !isIsolatedPair(desk, [left, right])) return null;
    return [left, right];
  }, [desk, splitMode, primaryTab, secondaryTab, sessions]);

  useEffect(() => setChangedFileCount(0), [activeId]);
  const diffVisible = !!renderDiff && (primaryTab === "diff" || (splitMode && secondaryTab === "diff"));
  const activeDiffRev = activeSession ? (diffRevision[activeSession.id] ?? 0) : 0;

  useEffect(() => {
    if (!activeSession || !showFilesTab) {
      setChangedFileCount(0);
      return;
    }
    if (diffVisible) return;
    let cancelled = false;
    void client
      .getSessionDiff(activeSession.id)
      .then((res) => {
        if (!cancelled) setChangedFileCount(res.diff.files.length);
      })
      .catch(() => {
        if (!cancelled) setChangedFileCount(0);
      });
    return () => {
      cancelled = true;
    };
  }, [client, activeSession?.id, activeDiffRev, showFilesTab, diffVisible]);

  const openAnnotationCount = useMemo(() => {
    if (!activeSession) return 0;
    return (sessionAnnotations[activeSession.id] ?? []).filter((a) => a.status === "open").length;
  }, [activeSession, sessionAnnotations]);

  const [starting, setStarting] = useState(false);
  const [toolError, setToolError] = useState<string | null>(null);
  const allowFileSession = showFilesTab && !!desk.repo_root && !sessions.some((s) => s.worktree_path) &&
    deskTools.some((tool) => tool.tool_id === "builtin" && tool.policyAllowed);

  // A managed checkout is tied to a session. The built-in session can own
  // files independently of chat availability. No prompt or PTY is launched.
  const openFiles = async () => {
    if (starting || !allowFileSession) return;
    setStarting(true);
    setToolError(null);
    try {
      const { session } = await client.createSession(desk.id, {
        toolId: "builtin", title: t("workbench.tabs.fileSession"),
        createWorktree: true, coordinator: false, startPty: false,
      });
      if (!mounted.current) return;
      updateSessionInState(session);
      if (!session.worktree_path) throw new Error(t("workbench.tabs.fileUnavailable"));
      setDrawerOpen(false);
      const next = { sessionId: session.id, showFiles: true, showDiff: false };
      if (onSelectionChange) await onSelectionChange(next);
      else setLocalSelection(next);
    } catch (err) {
      setToolError(errorMessage(err));
    } finally {
      await refreshDesks();
      setStarting(false);
    }
  };

  const handleAddTool = useCallback(
    async (toolId: string, createWorktree: boolean, coordinator = false) => {
      if (starting) return;
      setStarting(true);
      setToolError(null);
      try {
        const res = await client.createSession(desk.id, {
          toolId, createWorktree, coordinator, startPty: toolId === "terminal",
        });
        updateSessionInState(res.session);
        await refreshDesks();
        await setPrimaryTab(res.session.id);
      } catch (err) {
        setToolError(errorMessage(err));
      } finally {
        setStarting(false);
      }
    },
    [client, desk.id, refreshDesks, updateSessionInState, setPrimaryTab, starting],
  );

  const currentPane = useRef({ activeId, sessions, setPrimaryTab });
  useEffect(() => {
    currentPane.current = { activeId, sessions, setPrimaryTab };
  }, [activeId, sessions, setPrimaryTab]);

  const handleCloseSession = useCallback(
    async (sessionId: string) => {
      if (files.drafts.some((file) => file.sessionId === sessionId) && !window.confirm(t("workbench.files.discardAll"))) return;
      if (sessionDrafts.get(sessionId).prompt && !window.confirm(t("workbench.tabs.draftClose"))) return;
      setToolError(null);
      try {
        await client.deleteSession(sessionId, { cleanupWorktree: false });
      } catch (err) {
        setToolError(errorMessage(err));
        return;
      }
      files.release(sessionId);
      // Update the deep link before removing its session from the list. A user
      // may have switched to another tab while DELETE was still in flight.
      const current = currentPane.current;
      if (current.activeId === sessionId) {
        const next = current.sessions.find((s) => s.id !== sessionId);
        await current.setPrimaryTab(next?.id ?? null);
      }
      await refreshDesks();
    },
    [client, refreshDesks, files.drafts, files.release, sessionDrafts, t],
  );

  const handleHandoverCreated = useCallback(
    (created: WorkbenchSession) => {
      updateSessionInState(created);
      setPrimaryTab(created.id);
      void refreshDesks();
    },
    [refreshDesks, updateSessionInState, setPrimaryTab],
  );

  const draft = splitPair ? drafts[pairKey(splitPair)] : undefined;
  const saveDraft = (pair: Pair, next: BroadcastDraft) => {
    setDrafts((prev) => ({ ...prev, [pairKey(pair)]: next }));
  };

  const sendToPair = async (pair: Pair, input: BroadcastDraft) => {
    const text = input.text.trim();
    if (!text || input.pending || !isIsolatedPair(desk, pair)) return;
    const targets = pair.filter((s) => !input.retryIds || input.retryIds.includes(s.id));
    if (targets.some(sessionBusy)) return;
    saveDraft(pair, { ...input, pending: true });
    const results = await Promise.allSettled(targets.map((s) => launchPrompt(s, text)));
    const retryIds: string[] = [];
    const errors: string[] = [];
    results.forEach((result, i) => {
      const target = targets[i];
      if (result.status === "rejected" && target) {
        retryIds.push(target.id);
        errors.push(`${target.title} (${target.tool_id}): ${errorMessage(result.reason)}`);
      }
    });
    saveDraft(pair, retryIds.length ? { text: input.text, retryIds, error: errors.join(" · ") } : { text: "" });
  };

  const openCompareDialog = () => {
    setLeftToolId(compareAiTools[0]?.tool_id ?? "");
    setRightToolId(compareAiTools[1]?.tool_id ?? "");
    setCreated(new Map());
    setCompareErr(null);
    setCompareOpen(true);
  };

  const canFanout = client.localAvailable && compareAiTools.length > 0;
  const openFanoutDialog = () => {
    if (!canFanout) return;
    if (!uncertainRequest) {
      const first = compareAiTools[0]?.tool_id ?? "";
      setFanoutRows([
        { toolId: first, title: "", prompt: "" },
        { toolId: compareAiTools[1]?.tool_id ?? first, title: "", prompt: "" },
      ]);
      setSpawnedIds([]);
      setFanoutErr(null);
    }
    setFanoutOpen(true);
  };

  const rowsReady = fanoutRows.length > 0 && fanoutRows.every((row) =>
    row.prompt.trim() && compareAiTools.some((tool) => tool.tool_id === row.toolId),
  );
  const lockFanout = launchingFanout || !!uncertainRequest;

  const handleLaunchFanout = async (e: FormEvent) => {
    e.preventDefault();
    if (!canFanout || launchingFanout || (!uncertainRequest && !rowsReady)) return;
    const request: WorkbenchFanoutRequest = uncertainRequest ?? {
      requestId: crypto.randomUUID(),
      tasks: fanoutRows.map((row) => ({
        toolId: row.toolId,
        title: row.title.trim() || undefined,
        prompt: row.prompt.trim(),
        createWorktree: true,
      })),
    };
    setLaunchingFanout(true);
    setFanoutErr(null);
    try {
      const res = await client.fanoutDeskWorkers(desk.id, request);
      if (res.requestId !== request.requestId) throw new Error(t("workbench.fanout.unknownResult"));
      setUncertainRequest(null);
      // Replayed requests may reference sessions that the user has since deleted.
      const live = res.spawned.filter((item) => "session" in item);
      for (const item of live) updateSessionInState(item.session);
      const ids = [...new Set([...spawnedIds, ...live.map((item) => item.sessionId)])];
      setSpawnedIds(ids);
      await refreshDesks();
      if (ids[0]) setPrimaryTab(ids[0]);
      if (ids[0] && ids[1]) {
        setSplitSessions([ids[1], ids[0]]);
        setSplitMode(true);
      }
      if (res.failed.length) {
        setFanoutErr(res.failed.map((failure) => {
          const row = fanoutRows[failure.taskIndex];
          return [row?.title || row?.toolId, failure.sessionId, failure.detail].filter(Boolean).join(" · ");
        }).join("\n"));
        // Acknowledged partial failures get a new request containing only safe retries.
        const retry = new Set(res.failed.filter((item) => item.retryable).map((item) => item.taskIndex));
        setFanoutRows(fanoutRows.filter((_, index) => retry.has(index)));
      } else {
        setFanoutOpen(false);
      }
    } catch (err) {
      // An ambiguous transport failure may have launched all workers already.
      const rejected = err instanceof WorkbenchApiError && [400, 401, 403, 404, 409, 422].includes(err.status);
      setUncertainRequest(rejected ? null : request);
      setFanoutErr(rejected ? errorMessage(err) : t("workbench.fanout.unknownResult"));
      await refreshDesks();
    } finally {
      setLaunchingFanout(false);
    }
  };

  const handleEditFileFromDiff = useCallback(
    (filePath: string) => {
      if (!activeSession) return;
      rememberFile(activeSession.id, filePath);
      void setPrimaryTab("files");
    },
    [activeSession, rememberFile, setPrimaryTab],
  );

  const canLaunch = leftToolId !== rightToolId &&
    [leftToolId, rightToolId].every((id) => compareAiTools.some((tool) => tool.tool_id === id));

  const handleLaunchCompare = async (e: FormEvent) => {
    e.preventDefault();
    if (!canLaunch || launchingCompare) return;
    setLaunchingCompare(true);
    setCompareErr(null);
    try {
      // Keep successful sessions visible and reuse them on a partial creation retry.
      const ids = [leftToolId, rightToolId];
      const next = new Map(created);
      const errors: string[] = [];
      const results = await Promise.allSettled(ids.map(async (id) =>
        created.get(id) ?? (await client.createSession(desk.id, { toolId: id, createWorktree: true })).session,
      ));
      results.forEach((result, i) => {
        const id = ids[i]!;
        if (result.status === "rejected") {
          errors.push(`${id}: ${errorMessage(result.reason)}`);
        } else if (!created.has(id)) {
          next.set(id, result.value);
          updateSessionInState(result.value);
        }
      });
      setCreated(next);
      const refreshed = await refreshDesks();
      const current = refreshed.find((d) => d.id === desk.id)?.sessions ?? [];
      const left = current.find((s) => s.id === next.get(leftToolId)?.id);
      const right = current.find((s) => s.id === next.get(rightToolId)?.id);
      if (errors.length) {
        setCompareErr(errors.join(" · "));
        return;
      }
      if (!left || !right || !isIsolatedPair(desk, [left, right]) || sessionBusy(left) || sessionBusy(right)) {
        setCompareErr(t("workbench.tabs.compareIsolationError"));
        return;
      }
      setPrimaryTab(left.id);
      setSplitSessions([right.id, left.id]);
      setSplitMode(true);
      setCompareOpen(false);
      setComparePrompt("");
      void sendToPair([left, right], { text: comparePrompt });
    } finally {
      setLaunchingCompare(false);
    }
  };

  const compareOptions = compareAiTools.map((tool) => ({ value: tool.tool_id, label: tool.name }));
  const broadcastBusy = !!draft?.pending || splitPair?.some((s) =>
    (!draft?.retryIds || draft.retryIds.includes(s.id)) && sessionBusy(s),
  );

  const renderTabContent = (tab: WorkbenchTabId | null) => {
    if (!tab) {
      const quickTools = deskTools.filter((tool) => tool.policyAllowed && tool.status === "ready").slice(0, 5);
      return (
        <div className="wb-empty">
          <span className="wb-start__icon"><Icon name={showFilesTab ? "repo" : "plug"} size={20} /></span>
          <h2 className="wb-empty__title">{desk.title}</h2>
          {allowFileSession ? (
            <>
              <p className="wb-empty__hint">{t("workbench.tabs.browseHint")}</p>
              <Button variant="primary" icon="file" disabled={starting} onClick={() => void openFiles()}>
                {t("workbench.tabs.browseRepo")}
              </Button>
            </>
          ) : (
            <p className="wb-empty__hint">{t("workbench.tabs.emptySessionHint")}</p>
          )}
          {quickTools.length > 0 && (
            <div style={{ display: "flex", flexWrap: "wrap", gap: "var(--space-2)", justifyContent: "center" }}>
              {quickTools.map((tool) => (
                <Button
                  key={tool.tool_id}
                  disabled={starting}
                  variant={tool.tool_kind === "agent_cli" ? "default" : "ghost"}
                  size="sm"
                  icon={toolIcon(tool.tool_id)}
                  onClick={() =>
                    void handleAddTool(tool.tool_id, desk.kind === "code" && tool.tool_kind === "agent_cli" && tool.tool_id !== "builtin")
                  }
                >
                  {tool.name}
                </Button>
              ))}
              {compareAiTools.length >= 2 && (
                <Button variant="primary" size="sm" icon="swap" onClick={openCompareDialog}>
                  {t("workbench.tabs.compareAction")}
                </Button>
              )}
            </div>
          )}
        </div>
      );
    }
    if (tab === "diff") {
      if (renderDiff) {
        return renderDiff(
          activeSession,
          (sessionId) => setPrimaryTab(sessionId),
          showFilesTab && activeSession?.worktree_path ? handleEditFileFromDiff : undefined,
          setChangedFileCount,
        );
      }
      return (
        <div className="wb-empty">
          <Icon name="gitPull" size={20} />
          <h2 className="wb-empty__title">{t("workbench.diff.title")}</h2>
          <p className="wb-empty__hint">{t("workbench.diff.clickLineHint")}</p>
        </div>
      );
    }
    if (tab === "files" && showFilesTab) {
      return (
        <WorktreeFilesView
          key={activeSession?.id}
          session={activeSession}
          files={files}
          initialFilePath={activeId ? editTargets[activeId] : undefined}
          onOpenPath={rememberFile}
          findRequest={findRequest}
          onFindHandled={() => setFindRequest(0)}
          onSwitchToSession={(sessionId) => setPrimaryTab(sessionId)}
        />
      );
    }
    const session = sessions.find((s) => s.id === tab);
    if (!session) return null;
    if (session.tool_id === "browser" && renderBrowser) {
      return renderBrowser(session, agentSessions, (sessionId) => setPrimaryTab(sessionId));
    }
    return (
      <AgentStructuredView
        task={linkedTask}
        key={session.id}
        session={session}
        onRequestHandover={async () => {
          if (activeId !== session.id) await setPrimaryTab(session.id);
          setDrawerOpen(true);
        }}
      />
    );
  };

  return (
    <main className="wb-main">
      <SessionTabBar
        desk={desk}
        tools={deskTools}
        primaryTab={primaryTab}
        secondaryTab={secondaryTab}
        splitMode={splitMode}
        drawerOpen={drawerOpen}
        showFilesTab={showFilesTab && !!activeSession?.worktree_path}
        showDiffTab={showFilesTab && !!activeSession}
        openAnnotationCount={openAnnotationCount}
        changedFileCount={changedFileCount}
        onSelectPrimary={setPrimaryTab}
        onSelectSecondary={setSecondaryTab}
        onToggleSplit={toggleSplit}
        onToggleDrawer={() => setDrawerOpen((v) => !v)}
        onOpenCompare={compareAiTools.length >= 2 ? openCompareDialog : undefined}
        onOpenFanout={canFanout ? openFanoutDialog : undefined}
        onOpenFiles={allowFileSession && sessions.length > 0 && !starting ? openFiles : undefined}
        onAddTool={handleAddTool}
        onCloseSession={handleCloseSession}
      />

      {linkedTask && <Link className="wb-task-link" to="/workbench"
        search={{ orgId: linkedTask.orgId, workId: linkedTask.id }}>
        <Icon name="issues" size={16} /><span>#{linkedTask.number} · {linkedTask.title}</span>
        {t("workbench.board.brief")} <Icon name="chevronRight" size={14} />
      </Link>}
      {toolError && <Alert tone="danger">{toolError}</Alert>}
      {splitPair && (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (draft && !broadcastBusy) void sendToPair(splitPair, draft);
          }}
          style={{
            display: "flex",
            alignItems: "center",
            gap: "var(--space-2)",
            padding: "var(--space-2) var(--space-3)",
            borderBottom: "1px solid var(--line)",
            background: "var(--sunken)",
          }}
        >
          <Icon name="swap" size={14} />
          <Input
            value={draft?.text ?? ""}
            readOnly={!!draft?.pending || !!draft?.retryIds}
            onChange={(e) => saveDraft(splitPair, { text: e.target.value })}
            placeholder={t("workbench.tabs.compareBroadcastBar")}
            style={{ flex: 1 }}
          />
          {draft?.error && <Alert tone="danger">{draft.error}</Alert>}
          {draft?.retryIds && (
            <Button type="button" variant="ghost" size="sm" disabled={draft.pending}
              onClick={() => saveDraft(splitPair, { text: "" })}>
              {t("workbench.tabs.compareDiscard")}
            </Button>
          )}
          <Button type="submit" variant="primary" size="sm" disabled={broadcastBusy || !draft?.text.trim()}>
            {draft?.retryIds ? t("workbench.tabs.compareRetry") : t("workbench.tabs.compareBroadcastSend")}
          </Button>
        </form>
      )}

      <div className="wb-body" data-drawer-open={(drawerOpen && !!renderDrawer) || undefined}>
        <div className="wb-panes" data-split={splitMode || undefined}>
          <div key={primaryTab} className="wb-pane" data-primary="true" data-session-id={activeId}>
            {renderTabContent(primaryTab)}
          </div>
          {splitMode && secondaryTab && <PaneDivider />}
          {splitMode && secondaryTab && (
            <div key={secondaryTab} className="wb-pane"
              data-session-id={secondaryTab === "files" || secondaryTab === "diff" ? activeId : secondaryTab}>
              {renderTabContent(secondaryTab)}
            </div>
          )}
        </div>
        {drawerOpen && renderDrawer && renderDrawer(desk, activeSession, handleHandoverCreated)}
      </div>

      <Dialog
        open={compareOpen}
        onOpenChange={(open) => { if (!launchingCompare) setCompareOpen(open); }}
        title={t("workbench.tabs.compareTitle")}
        description={t("workbench.tabs.compareDesc")}
        closeLabel={t("workbench.newDesk.cancel")}
        width={480}
      >
        <form onSubmit={handleLaunchCompare}>
          <DialogBody>
            {compareErr && <Alert tone="danger">{compareErr}</Alert>}
            <Field label={t("workbench.tabs.compareLeftLabel")}>
              <Select
                value={leftToolId}
                disabled={launchingCompare || created.has(leftToolId)}
                onValueChange={setLeftToolId}
                options={compareOptions.filter((o) => !created.has(rightToolId) || o.value !== rightToolId)}
                size="sm"
                aria-label={t("workbench.tabs.compareLeftLabel")}
              />
            </Field>
            <Field label={t("workbench.tabs.compareRightLabel")}>
              <Select
                value={rightToolId}
                disabled={launchingCompare || created.has(rightToolId)}
                onValueChange={setRightToolId}
                options={compareOptions.filter((o) => !created.has(leftToolId) || o.value !== leftToolId)}
                size="sm"
                aria-label={t("workbench.tabs.compareRightLabel")}
              />
            </Field>
            <Field label={t("workbench.tabs.comparePromptLabel")}>
              <Textarea
                value={comparePrompt}
                disabled={launchingCompare}
                onChange={(e) => setComparePrompt(e.target.value)}
                placeholder={t("workbench.tabs.comparePromptPlaceholder")}
                rows={3}
              />
            </Field>
          </DialogBody>
          <DialogFooter>
            <Button type="button" variant="ghost" size="sm" disabled={launchingCompare} onClick={() => setCompareOpen(false)}>
              {t("workbench.newDesk.cancel")}
            </Button>
            <Button
              type="submit"
              variant="primary"
              size="sm"
              icon="swap"
              disabled={launchingCompare || !canLaunch}
            >
              {launchingCompare ? t("workbench.tabs.compareLaunching")
                : created.size ? t("workbench.tabs.compareResume") : t("workbench.tabs.compareLaunch")}
            </Button>
          </DialogFooter>
        </form>
      </Dialog>

      <Dialog
        open={fanoutOpen}
        onOpenChange={(open) => { if (!launchingFanout) setFanoutOpen(open); }}
        title={t("workbench.fanout.dialogTitle")}
        description={t("workbench.fanout.dialogDesc")}
        closeLabel={t("workbench.newDesk.cancel")}
        width={560}
      >
        <form onSubmit={handleLaunchFanout}>
          <DialogBody>
            {fanoutErr && <Alert tone="danger">{fanoutErr}</Alert>}
            {fanoutRows.map((row, idx) => (
              <div
                // biome-ignore lint/suspicious/noArrayIndexKey: bounded editable 1..4 fan-out form rows
                key={idx}
                style={{
                  padding: "var(--space-2) var(--space-3)",
                  borderRadius: "var(--radius-sm)",
                  border: "1px solid var(--line)",
                  background: "var(--sunken)",
                  display: "flex",
                  flexDirection: "column",
                  gap: "var(--space-2)",
                }}
              >
                <div style={{ display: "flex", gap: 8, alignItems: "flex-end" }}>
                  <div style={{ flex: 1 }}>
                    <Field label={t("workbench.fanout.engineLabel")}>
                      <Select
                        value={row.toolId}
                        disabled={lockFanout}
                        onValueChange={(val) =>
                          setFanoutRows((prev) => prev.map((r, i) => (i === idx ? { ...r, toolId: val } : r)))
                        }
                        options={compareOptions}
                        size="sm"
                        aria-label={t("workbench.fanout.engineLabel")}
                      />
                    </Field>
                  </div>
                  <div style={{ flex: 1 }}>
                    <Field label={t("workbench.fanout.titleLabel")}>
                      <Input
                        value={row.title}
                        disabled={lockFanout}
                        onChange={(e) =>
                          setFanoutRows((prev) => prev.map((r, i) => (i === idx ? { ...r, title: e.target.value } : r)))
                        }
                        placeholder={t("workbench.fanout.titlePlaceholder")}
                      />
                    </Field>
                  </div>
                  {!lockFanout && fanoutRows.length > 1 && (
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      onClick={() => setFanoutRows((prev) => prev.filter((_, i) => i !== idx))}
                    >
                      {t("workbench.fanout.removeSubtask")}
                    </Button>
                  )}
                </div>
                <Field label={t("workbench.fanout.promptLabel")}>
                  <Textarea
                    rows={2}
                    value={row.prompt}
                    disabled={lockFanout}
                    onChange={(e) =>
                      setFanoutRows((prev) => prev.map((r, i) => (i === idx ? { ...r, prompt: e.target.value } : r)))
                    }
                    placeholder={t("workbench.fanout.promptPlaceholder")}
                    required
                  />
                </Field>
              </div>
            ))}
            {!lockFanout && fanoutRows.length > 0 && fanoutRows.length < 4 && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                icon="plus"
                onClick={() =>
                  setFanoutRows((prev) => [
                    ...prev,
                    { toolId: compareAiTools[0]?.tool_id ?? "", title: "", prompt: "" },
                  ])
                }
              >
                {t("workbench.fanout.addSubtask")}
              </Button>
            )}
          </DialogBody>
          <DialogFooter>
            <Button type="button" variant="ghost" size="sm" disabled={launchingFanout} onClick={() => setFanoutOpen(false)}>
              {t("workbench.newDesk.cancel")}
            </Button>
            {fanoutRows.length > 0 && <Button
              type="submit"
              variant="primary"
              size="sm"
              icon="layers"
              disabled={launchingFanout || !canFanout || (!uncertainRequest && !rowsReady)}
            >
              {launchingFanout
                ? t("workbench.fanout.launchingAction")
                : uncertainRequest ? t("workbench.fanout.resume")
                : fanoutErr && fanoutRows.length ? t("workbench.fanout.retry")
                : t("workbench.fanout.launchAction", { count: fanoutRows.length })}
            </Button>}
          </DialogFooter>
        </form>
      </Dialog>
    </main>
  );
}
