import { Button, Icon } from "@vortoone/ui";
import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { AnnotatedDiffView } from "@/components/workbench/AnnotatedDiffView";
import { BrowserToolPane } from "@/components/workbench/BrowserToolPane";
import { DeskWorkspace } from "@/components/workbench/DeskWorkspace";
import { WorkbenchContextDrawer } from "@/components/workbench/WorkbenchContextDrawer";
import { useWorkbench } from "@/components/workbench/WorkbenchProvider";

export const Route = createFileRoute("/workbench/$deskId")({
  component: WorkbenchDeskRoute,
});

function WorkbenchDeskRoute() {
  const { deskId } = Route.useParams();
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { desks, loadingDesks } = useWorkbench();

  const desk = desks.find((d) => d.id === deskId);

  if (!desk) {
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
          <h1 className="wb-empty__title">{t("workbench.tabs.emptyDeskTitle")}</h1>
          <Button variant="ghost" onClick={() => void navigate({ to: "/workbench" })}>
            {t("workbench.space.personal")}
          </Button>
        </div>
      </main>
    );
  }

  return (
    <DeskWorkspace
      key={desk.id}
      desk={desk}
      renderDiff={(session, onSwitchToSession, onEditFile) => (
        <AnnotatedDiffView
          key={session?.id}
          session={session}
          onSwitchToSession={onSwitchToSession}
          onEditFile={onEditFile}
        />
      )}
      renderBrowser={(session, agentSessions, onSwitchToSession) => (
        <BrowserToolPane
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
