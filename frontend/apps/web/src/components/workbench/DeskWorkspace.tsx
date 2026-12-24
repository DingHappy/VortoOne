import type { WorkbenchDesk, WorkbenchSession } from "@vortoone/client";
import { Alert, Button, Dialog, DialogBody, DialogFooter, Field, Icon, Input, Select, Textarea } from "@vortoone/ui";
import { type FormEvent, useCallback, useEffect, useMemo, useReducer, useState } from "react";
import { useTranslation } from "react-i18next";
import { AgentStructuredView } from "./AgentStructuredView";
import { selectPrimaryTab } from "./review-helpers";
import { SessionTabBar, type WorkbenchTabId } from "./SessionTabBar";
import { toolIcon } from "./tool-meta";
import { useWorkbench } from "./WorkbenchProvider";

export interface DeskWorkspaceProps {
  desk: WorkbenchDesk;
  /** Extension slots wired in PR-5 (Diff annotations, Browser preview, Context/Staging drawer). */
  renderDiff?: (session: WorkbenchSession | null, onSwitchToSession: (sessionId: string) => void) => React.ReactNode;
  renderBrowser?: (session: WorkbenchSession) => React.ReactNode;
  renderDrawer?: (
    desk: WorkbenchDesk,
    session: WorkbenchSession | null,
    onHandoverCreated: (session: WorkbenchSession) => void,
  ) => React.ReactNode;
}

export function DeskWorkspace({ desk, renderDiff, renderBrowser, renderDrawer }: DeskWorkspaceProps) {
  const { t } = useTranslation();
  const { client, socket, toolsByHost, sessionAnnotations, diffRevision, refreshDesks, updateSessionInState } =
    useWorkbench();
  const deskTools = toolsByHost[desk.execution_host];
  const compareAiTools = useMemo(
    () => deskTools.filter((x) => x.tool_kind === "agent_cli" && x.policyAllowed),
    [deskTools],
  );

  const sessions = desk.sessions ?? [];
  const [primary, setPrimaryTab] = useReducer(selectPrimaryTab, {
    sessionId: sessions[0]?.id ?? null,
    showDiff: false,
  });
  const [secondaryTab, setSecondaryTab] = useState<WorkbenchTabId | null>("diff");
  const [splitMode, setSplitMode] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(Boolean(renderDrawer));
  const [changedFileCount, setChangedFileCount] = useState(0);

  // Dual-Engine Parallel Compare dialog & broadcast bar state
  const [compareOpen, setCompareOpen] = useState(false);
  const [leftToolId, setLeftToolId] = useState<string>("");
  const [rightToolId, setRightToolId] = useState<string>("");
  const [comparePrompt, setComparePrompt] = useState("");
  const [launchingCompare, setLaunchingCompare] = useState(false);
  const [compareErr, setCompareErr] = useState<string | null>(null);
  const [broadcastInput, setBroadcastInput] = useState("");
  const [broadcasting, setBroadcasting] = useState(false);

  useEffect(() => {
    socket.subscribeDesk(desk.id);
  }, [desk.id, socket]);

  const activeSession = sessions.find((s) => s.id === primary.sessionId) ?? sessions[0] ?? null;
  const primaryTab = primary.showDiff ? "diff" : activeSession?.id ?? null;

  // Workbench keyboard shortcuts: ⌘\ split, ⌘. drawer, Alt+1..9 tabs, Alt+D diff
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key === "\\") {
        e.preventDefault();
        setSplitMode((v) => {
          if (!v && primary.showDiff) {
            setPrimaryTab(activeSession?.id ?? null);
            setSecondaryTab("diff");
          }
          return !v;
        });
        return;
      }
      if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key === ".") {
        e.preventDefault();
        setDrawerOpen((v) => !v);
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
        if (e.key.toLowerCase() === "d") {
          e.preventDefault();
          setPrimaryTab("diff");
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [sessions, primary.showDiff, activeSession?.id]);

  const splitPair = useMemo<[WorkbenchSession, WorkbenchSession] | null>(() => {
    if (!splitMode || !primaryTab || !secondaryTab || primaryTab === "diff" || secondaryTab === "diff") return null;
    if (primaryTab === secondaryTab) return null;
    const left = sessions.find((s) => s.id === primaryTab);
    const right = sessions.find((s) => s.id === secondaryTab);
    if (!left || !right || left.tool_kind !== "agent_cli" || right.tool_kind !== "agent_cli") return null;
    return [left, right];
  }, [splitMode, primaryTab, secondaryTab, sessions]);

  const activeDiffRev = activeSession ? (diffRevision[activeSession.id] ?? 0) : 0;

  useEffect(() => {
    if (!activeSession) {
      setChangedFileCount(0);
      return;
    }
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
  }, [client, activeSession?.id, activeDiffRev]);

  const openAnnotationCount = useMemo(() => {
    if (!activeSession) return 0;
    return (sessionAnnotations[activeSession.id] ?? []).filter((a) => a.status === "open").length;
  }, [activeSession, sessionAnnotations]);

  const handleAddTool = useCallback(
    async (toolId: string, createWorktree: boolean) => {
      const res = await client.createSession(desk.id, {
        toolId,
        createWorktree,
        startPty: toolId === "terminal",
      });
      updateSessionInState(res.session);
      await refreshDesks();
      setPrimaryTab(res.session.id);
    },
    [client, desk.id, refreshDesks, updateSessionInState],
  );

  const handleCloseSession = useCallback(
    async (sessionId: string) => {
      await client.deleteSession(sessionId, { cleanupWorktree: false });
      await refreshDesks();
      if (activeSession?.id === sessionId) {
        const next = sessions.find((s) => s.id !== sessionId);
        setPrimaryTab(next?.id ?? null);
      }
      if (secondaryTab === sessionId) {
        setSecondaryTab("diff");
      }
    },
    [client, sessions, activeSession?.id, secondaryTab, refreshDesks],
  );

  const handleHandoverCreated = useCallback(
    (created: WorkbenchSession) => {
      updateSessionInState(created);
      setPrimaryTab(created.id);
      void refreshDesks();
    },
    [refreshDesks, updateSessionInState],
  );

  const openCompareDialog = () => {
    const readyFirst = [...compareAiTools].sort((a, b) => (a.status === "ready" ? -1 : 1) - (b.status === "ready" ? -1 : 1));
    setLeftToolId(readyFirst[0]?.tool_id ?? "");
    setRightToolId(readyFirst[1]?.tool_id ?? readyFirst[0]?.tool_id ?? "");
    setCompareErr(null);
    setCompareOpen(true);
  };

  const handleLaunchCompare = async (e: FormEvent) => {
    e.preventDefault();
    if (!leftToolId || !rightToolId) return;
    setLaunchingCompare(true);
    setCompareErr(null);
    try {
      const isolate = desk.kind === "code";
      const [leftRes, rightRes] = await Promise.all([
        client.createSession(desk.id, { toolId: leftToolId, createWorktree: isolate }),
        client.createSession(desk.id, { toolId: rightToolId, createWorktree: isolate }),
      ]);
      updateSessionInState(leftRes.session);
      updateSessionInState(rightRes.session);
      await refreshDesks();
      setPrimaryTab(leftRes.session.id);
      setSecondaryTab(rightRes.session.id);
      setSplitMode(true);
      const text = comparePrompt.trim();
      if (text) {
        await Promise.all([
          client.sendPrompt(leftRes.session.id, { text, wait: false }),
          client.sendPrompt(rightRes.session.id, { text, wait: false }),
        ]);
      }
      setComparePrompt("");
      setCompareOpen(false);
    } catch (err) {
      setCompareErr(err instanceof Error ? err.message : String(err));
    } finally {
      setLaunchingCompare(false);
    }
  };

  const handleBroadcastBoth = async (e: FormEvent) => {
    e.preventDefault();
    if (!splitPair || !broadcastInput.trim()) return;
    setBroadcasting(true);
    try {
      const text = broadcastInput.trim();
      await Promise.all([
        client.sendPrompt(splitPair[0].id, { text, wait: false }),
        client.sendPrompt(splitPair[1].id, { text, wait: false }),
      ]);
      setBroadcastInput("");
    } finally {
      setBroadcasting(false);
    }
  };

  const compareOptions = useMemo(
    () =>
      compareAiTools.map((tool) => ({
        value: tool.tool_id,
        label: tool.name,
        description: tool.status === "ready" ? t("workbench.tabs.toolReady") : t("workbench.tabs.toolMissing"),
      })),
    [compareAiTools, t],
  );

  const renderTabContent = (tab: WorkbenchTabId | null) => {
    if (!tab) {
      const quickTools = deskTools.filter((tool) => tool.policyAllowed && tool.status === "ready").slice(0, 5);
      return (
        <div className="wb-empty">
          <Icon name="plug" size={20} />
          <h2 className="wb-empty__title">{t("workbench.tabs.emptySessionTitle")}</h2>
          <p className="wb-empty__hint">{t("workbench.tabs.emptySessionHint")}</p>
          {quickTools.length > 0 && (
            <div style={{ display: "flex", flexWrap: "wrap", gap: "var(--space-2)", justifyContent: "center" }}>
              {quickTools.map((tool) => (
                <Button
                  key={tool.tool_id}
                  variant={tool.tool_kind === "agent_cli" ? "default" : "ghost"}
                  size="sm"
                  icon={toolIcon(tool.tool_id)}
                  onClick={() =>
                    void handleAddTool(tool.tool_id, desk.kind === "code" && tool.tool_kind === "agent_cli")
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
        return renderDiff(activeSession, (sessionId) => setPrimaryTab(sessionId));
      }
      return (
        <div className="wb-empty">
          <Icon name="gitPull" size={20} />
          <h2 className="wb-empty__title">{t("workbench.diff.title")}</h2>
          <p className="wb-empty__hint">{t("workbench.diff.clickLineHint")}</p>
        </div>
      );
    }
    const session = sessions.find((s) => s.id === tab);
    if (!session) return null;
    if (session.tool_id === "browser" && renderBrowser) {
      return renderBrowser(session);
    }
    return <AgentStructuredView key={session.id} session={session} onRequestHandover={() => setDrawerOpen(true)} />;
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
        openAnnotationCount={openAnnotationCount}
        changedFileCount={changedFileCount}
        onSelectPrimary={setPrimaryTab}
        onSelectSecondary={setSecondaryTab}
        onToggleSplit={() => {
          if (!splitMode && primary.showDiff) {
            setPrimaryTab(activeSession?.id ?? null);
            setSecondaryTab("diff");
          }
          setSplitMode((v) => !v);
        }}
        onToggleDrawer={() => setDrawerOpen((v) => !v)}
        onOpenCompare={openCompareDialog}
        onAddTool={handleAddTool}
        onCloseSession={handleCloseSession}
      />

      {splitPair && (
        <form
          onSubmit={handleBroadcastBoth}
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
            value={broadcastInput}
            onChange={(e) => setBroadcastInput(e.target.value)}
            placeholder={t("workbench.tabs.compareBroadcastBar")}
            style={{ flex: 1 }}
          />
          <Button
            type="submit"
            variant="primary"
            size="sm"
            disabled={broadcasting || !broadcastInput.trim()}
          >
            {t("workbench.tabs.compareBroadcastSend")}
          </Button>
        </form>
      )}

      <div className="wb-body">
        <div className="wb-panes" data-split={splitMode || undefined}>
          <div className="wb-pane">{renderTabContent(primaryTab)}</div>
          {splitMode && (
            <div className="wb-pane">
              {secondaryTab ? (
                renderTabContent(secondaryTab)
              ) : (
                <div className="wb-empty">
                  <p className="wb-empty__hint">{t("workbench.session.splitRightEmpty")}</p>
                  <Button variant="ghost" size="sm" onClick={() => setSecondaryTab("diff")}>
                    {t("workbench.tabs.diffTab")}
                  </Button>
                </div>
              )}
            </div>
          )}
        </div>
        {drawerOpen && renderDrawer && renderDrawer(desk, activeSession, handleHandoverCreated)}
      </div>

      <Dialog
        open={compareOpen}
        onOpenChange={setCompareOpen}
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
                onValueChange={setLeftToolId}
                options={compareOptions}
                size="sm"
                aria-label={t("workbench.tabs.compareLeftLabel")}
              />
            </Field>
            <Field label={t("workbench.tabs.compareRightLabel")}>
              <Select
                value={rightToolId}
                onValueChange={setRightToolId}
                options={compareOptions}
                size="sm"
                aria-label={t("workbench.tabs.compareRightLabel")}
              />
            </Field>
            <Field label={t("workbench.tabs.comparePromptLabel")}>
              <Textarea
                value={comparePrompt}
                onChange={(e) => setComparePrompt(e.target.value)}
                placeholder={t("workbench.tabs.comparePromptPlaceholder")}
                rows={3}
              />
            </Field>
          </DialogBody>
          <DialogFooter>
            <Button type="button" variant="ghost" size="sm" onClick={() => setCompareOpen(false)}>
              {t("workbench.newDesk.cancel")}
            </Button>
            <Button
              type="submit"
              variant="primary"
              size="sm"
              icon="swap"
              disabled={launchingCompare || !leftToolId || !rightToolId}
            >
              {launchingCompare ? t("workbench.tabs.compareLaunching") : t("workbench.tabs.compareLaunch")}
            </Button>
          </DialogFooter>
        </form>
      </Dialog>
    </main>
  );
}
