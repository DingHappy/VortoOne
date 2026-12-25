import { Button, Icon } from "@vortoone/ui";
import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { AnnotatedDiffView } from "@/components/workbench/AnnotatedDiffView";
import { BrowserToolPane } from "@/components/workbench/BrowserToolPane";
import { DeskWorkspace } from "@/components/workbench/DeskWorkspace";
import { WorkbenchContextDrawer } from "@/components/workbench/WorkbenchContextDrawer";
import { useWorkbench } from "@/components/workbench/WorkbenchProvider";

export const Route = createFileRoute("/workbench/$deskId")({
  validateSearch: (search: Record<string, unknown>): { sessionId?: string; view?: "diff" | "files" | "chat" } => ({
    sessionId: typeof search.sessionId === "string" ? search.sessionId : undefined,
    view: search.view === "diff" || search.view === "files" || search.view === "chat" ? search.view : undefined,
  }),
  component: WorkbenchDeskRoute,
});

function WorkbenchDeskRoute() {
  const { deskId } = Route.useParams();
  const { sessionId, view } = Route.useSearch();
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { desks, loadingDesks } = useWorkbench();

  const desk = desks.find((d) => d.id === deskId);

  if (!desk || (sessionId && !desk.sessions?.some((s) => s.id === sessionId && s.desk_id === deskId))) {
    if (loadingDesks) {
      return (
        <main className="wb-main">
          <div className="wb-empty">
            <Icon name="spinner" size={20} />
          </div>
        </main>
      );
    }
    return (
      <main className="wb-main">
        <div className="wb-empty">
          <Icon name="search" size={20} />
          <h1 className="wb-empty__title">
            {t(desk ? "workbench.fleet.sessionUnavailable" : "workbench.tabs.emptyDeskTitle")}
          </h1>
          <Button variant="ghost" onClick={() => void navigate({ to: "/workbench" })}>
            {t("workbench.space.personal")}
          </Button>
        </div>
      </main>
    );
  }

  // Built-in chat cannot access a checkout. Reopening a managed file session
  // should land in its editor, while an explicit switch to chat remains linkable.
  const opensFiles = (id?: string | null) => {
    const target = id ? desk.sessions?.find((s) => s.id === id) : desk.sessions?.[0];
    return target?.tool_id === "builtin" && target.view_mode !== "terminal" && !!target.worktree_path;
  };
  return (
    <DeskWorkspace
      key={desk.id}
      desk={desk}
      selection={{ sessionId: sessionId ?? null, showDiff: view === "diff", showFiles: view === "files" || (!view && opensFiles(sessionId)) }}
      onSelectionChange={(next) => navigate({
        to: "/workbench/$deskId",
        params: { deskId },
        search: {
          sessionId: next.sessionId ?? undefined,
          view: next.showDiff ? "diff" : next.showFiles ? "files" : opensFiles(next.sessionId) ? "chat" : undefined,
        },
        replace: true,
        resetScroll: false,
      })}
      renderDiff={(session, onSwitchToSession, onEditFile, onFileCount) => (
        <AnnotatedDiffView
          key={session?.id}
          session={session}
          onSwitchToSession={onSwitchToSession}
          onEditFile={onEditFile}
          onFileCount={onFileCount}
        />
      )}
      renderBrowser={(session, agentSessions, onSwitchToSession) => (
        <BrowserToolPane
          key={session.id}
          session={session}
          agentSessions={agentSessions}
          onSwitchToSession={onSwitchToSession}
        />
      )}
      renderDrawer={(currentDesk, session, onHandoverCreated) => (
        <WorkbenchContextDrawer
          key={session?.id}
          desk={currentDesk}
          session={session}
          onHandoverCreated={onHandoverCreated}
        />
      )}
    />
  );
}
