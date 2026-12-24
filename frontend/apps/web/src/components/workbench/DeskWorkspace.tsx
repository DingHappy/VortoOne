import type { WorkbenchDesk, WorkbenchSession } from "@vortoone/client";
import { Button, Icon } from "@vortoone/ui";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { AgentStructuredView } from "./AgentStructuredView";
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
  const { client, socket, tools, toolsByHost, sessionAnnotations, diffRevision, refreshDesks, updateSessionInState } =
    useWorkbench();
  const deskTools = toolsByHost[desk.execution_host]?.length ? toolsByHost[desk.execution_host] : tools;

  const sessions = desk.sessions ?? [];
  const [primaryTab, setPrimaryTab] = useState<WorkbenchTabId | null>(() => sessions[0]?.id ?? null);
  const [secondaryTab, setSecondaryTab] = useState<WorkbenchTabId | null>("diff");
  const [splitMode, setSplitMode] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(Boolean(renderDrawer));
  const [changedFileCount, setChangedFileCount] = useState(0);

  useEffect(() => {
    socket.subscribeDesk(desk.id);
  }, [desk.id, socket]);

  useEffect(() => {
    if (primaryTab === "diff") return;
    if (!primaryTab || !sessions.some((s) => s.id === primaryTab)) {
      setPrimaryTab(sessions[0]?.id ?? null);
    }
  }, [desk.id, sessions, primaryTab]);

  const activeSession = useMemo<WorkbenchSession | null>(() => {
    if (primaryTab && primaryTab !== "diff") {
      return sessions.find((s) => s.id === primaryTab) ?? sessions[0] ?? null;
    }
    if (secondaryTab && secondaryTab !== "diff") {
      return sessions.find((s) => s.id === secondaryTab) ?? sessions[0] ?? null;
    }
    return sessions[0] ?? null;
  }, [sessions, primaryTab, secondaryTab]);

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
      if (primaryTab === sessionId) {
        const next = sessions.find((s) => s.id !== sessionId);
        setPrimaryTab(next?.id ?? null);
      }
      if (secondaryTab === sessionId) {
        setSecondaryTab("diff");
      }
    },
    [client, sessions, primaryTab, secondaryTab, refreshDesks],
  );

  const handleHandoverCreated = useCallback(
    (created: WorkbenchSession) => {
      updateSessionInState(created);
      setPrimaryTab(created.id);
      void refreshDesks();
    },
    [refreshDesks, updateSessionInState],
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
    return <AgentStructuredView session={session} onRequestHandover={() => setDrawerOpen(true)} />;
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
        onToggleSplit={() => setSplitMode((v) => !v)}
        onToggleDrawer={() => setDrawerOpen((v) => !v)}
        onAddTool={handleAddTool}
        onCloseSession={handleCloseSession}
      />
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
    </main>
  );
}
