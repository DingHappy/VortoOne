import type { WorkbenchDeskKind, WorkbenchExecutionHost } from "@vortoone/client";
import { Alert, Button, Icon, type IconName, SkyGlow } from "@vortoone/ui";
import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { NewDeskDialog } from "@/components/workbench/NewDeskDialog";
import { WorkbenchFleetBoard } from "@/components/workbench/WorkbenchFleetBoard";
import { useWorkbench } from "@/components/workbench/WorkbenchProvider";

export const Route = createFileRoute("/workbench/")({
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
  const { client, desks, loadingDesks, desksError, refreshDesks } = useWorkbench();
  const [start, setStart] = useState<StartOption | null>(null);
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
