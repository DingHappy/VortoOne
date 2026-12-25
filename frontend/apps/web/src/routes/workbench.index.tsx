import { type Issue, type WorkbenchDeskKind, type WorkbenchExecutionHost, useMe } from "@vortoone/client";
import { Alert, Button, Icon, type IconName, SkyGlow } from "@vortoone/ui";
import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { TaskWorkspace } from "@/components/workbench/TaskWorkspace";
import { NewDeskDialog } from "@/components/workbench/NewDeskDialog";
import { WorkbenchFleetBoard } from "@/components/workbench/WorkbenchFleetBoard";
import { useWorkbench } from "@/components/workbench/WorkbenchProvider";

export const Route = createFileRoute("/workbench/")({
  validateSearch: (s: Record<string, unknown>): { orgId?: string; workId?: string; view?: "sessions" } => ({
    orgId: typeof s.orgId === "string" ? s.orgId : undefined,
    workId: typeof s.workId === "string" ? s.workId : undefined,
    view: s.view === "sessions" ? "sessions" : undefined,
  }),
  component: WorkbenchIndex,
});

interface StartOption {
  host: WorkbenchExecutionHost;
  kind: WorkbenchDeskKind;
  icon: IconName;
  title: string;
  hint: string;
}

function WorkbenchIndex() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { orgId, client, desks, loadingDesks, desksError, refreshDesks } = useWorkbench();
  const [start, setStart] = useState<StartOption | null>(null);
  const me = useMe().data;
  const org = me?.organizations.find(o => o.id === orgId);
  const search = Route.useSearch();
  if (search.orgId && me && org?.id !== search.orgId) {
    return <main className="wb-main"><Alert tone="danger">{t("workbench.board.unavailable")}</Alert></main>;
  }
  if (me && org && search.view !== "sessions") {
    return <main className="wb-main">
      <TaskWorkspace org={org} userId={me.user.id} surface="personal" workId={search.workId}
        renderAction={issue => <OpenDesk key={issue.id} orgId={org.id} issue={issue} />} />
    </main>;
  }
  const active = desks.some((desk) => desk.status === "active");

  const options: StartOption[] = [
    { host: "local_sidecar", kind: "code", icon: "repo",
      title: t("workbench.launchpad.quickLocalTitle"), hint: t("workbench.launchpad.quickLocalDesc") },
    { host: "local_sidecar", kind: "general", icon: "drive",
      title: t("workbench.launchpad.quickFolderTitle"), hint: t("workbench.launchpad.quickFolderDesc") },
    { host: "server_hosted", kind: "general", icon: "cloud",
      title: t("workbench.launchpad.quickHostedTitle"), hint: t("workbench.launchpad.quickHostedDesc") },
  ];

  return (
    <main className="wb-main">
      <div className="wb-launchpad">
        {desksError && (
          <div className="wb-retry">
            <Alert tone="danger">{t("workbench.launchpad.loadFailed")} {desksError}</Alert>
            <Button size="sm" icon="refresh" onClick={() => void refreshDesks()}>{t("workbench.fleet.refresh")}</Button>
          </div>
        )}
        {loadingDesks ? (
          <div className="wb-empty" role="status"><Icon name="spinner" />{t("workbench.launchpad.loading")}</div>
        ) : active ? (
          <WorkbenchFleetBoard />
        ) : !desksError && (
          <section className="wb-start">
            <SkyGlow className="wb-start__sky" surface="--pane" />
            <h1>{t("workbench.launchpad.title")}</h1>
            <p>{client.localAvailable ? t("workbench.launchpad.hint") : t("workbench.host.hostedOnly")}</p>
            <div className="wb-start__list">
              {options.filter((option) => client.localAvailable || option.host === "server_hosted").map((option) => (
                <button type="button" key={option.title} className="wb-start__action" onClick={() => setStart(option)}>
                  <span className="wb-start__icon"><Icon name={option.icon} size={20} /></span>
                  <span><strong>{option.title}</strong><small>{option.hint}</small></span>
                  <Icon name="chevronRight" size={18} />
                </button>
              ))}
            </div>
          </section>
        )}
      </div>
      {start && (
        <NewDeskDialog
          open
          defaultHost={start.host}
          defaultKind={start.kind}
          onOpenChange={(open) => { if (!open) setStart(null); }}
          onCreated={(deskId) => void navigate({ to: "/workbench/$deskId", params: { deskId } })}
        />
      )}
    </main>
  );
}

function OpenDesk({ issue, orgId }: { issue: Issue; orgId: string }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { client, desks, refreshDesks, refreshEnterpriseWork } = useWorkbench();
  const existing = desks.find(d => d.linked_work_id === issue.id && d.org_id === orgId && d.status === "active");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  async function open() {
    if (busy) return;
    setBusy(true);
    setError(false);
    try {
      const desk = existing ?? (await client.pullEnterpriseWork({ workId: issue.id, orgId })).desk;
      await Promise.all([refreshDesks(), refreshEnterpriseWork()]);
      await navigate({ to: "/workbench/$deskId", params: { deskId: desk.id } });
    } catch {
      setError(true);
    } finally {
      setBusy(false);
    }
  }
  return <>
    <Button size="sm" variant="ghost" icon="layers" disabled={busy} onClick={() => void open()}>
      {t(existing ? "workbench.board.resume" : "workbench.board.pull")}
    </Button>
    {error && <Alert tone="danger">{t("workbench.board.pullError")}</Alert>}
  </>;
}
