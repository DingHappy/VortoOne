import type { WorkbenchExecutionHost } from "@vortoone/client";
import { Button, Chip, Icon } from "@vortoone/ui";
import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { NewDeskDialog } from "@/components/workbench/NewDeskDialog";
import { toolIcon } from "@/components/workbench/tool-meta";
import { useWorkbench } from "@/components/workbench/WorkbenchProvider";

export const Route = createFileRoute("/workbench/")({
  component: WorkbenchIndex,
});

function WorkbenchIndex() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { client, desks, loadingDesks, tools } = useWorkbench();
  const [newDeskOpen, setNewDeskOpen] = useState(false);
  const [launchHost, setLaunchHost] = useState<WorkbenchExecutionHost>(client.defaultHost);

  // Auto-open the most recently updated active desk when entering `/workbench`.
  useEffect(() => {
    if (loadingDesks) return;
    const first = desks.find((d) => d.status === "active");
    if (first) {
      void navigate({ to: "/workbench/$deskId", params: { deskId: first.id }, replace: true });
    }
  }, [desks, loadingDesks, navigate]);

  const openCreator = (host: WorkbenchExecutionHost) => {
    setLaunchHost(host);
    setNewDeskOpen(true);
  };

  return (
    <main className="wb-main">
      <div className="wb-launchpad">
        <div className="wb-launchpad__hero">
          <Icon name="codeBlock" size={20} />
          <h1 className="wb-empty__title">{t("workbench.tabs.emptyDeskTitle")}</h1>
          <p className="wb-empty__hint">
            {client.localAvailable ? t("workbench.tabs.emptyDeskHint") : t("workbench.host.hostedOnly")}
          </p>
        </div>

        <div className="wb-launchpad__cards">
          <section className="wb-launchpad__card">
            <div className="wb-drawer__title">
              <Icon name="repo" size={16} />
              <span>{t("workbench.launchpad.quickLocalTitle")}</span>
            </div>
            <p className="wb-rail__card-hint">{t("workbench.launchpad.quickLocalDesc")}</p>
            <Button
              variant="primary"
              icon="plus"
              disabled={!client.localAvailable}
              onClick={() => openCreator("local_sidecar")}
            >
              {t("workbench.launchpad.quickCreate")}
            </Button>
          </section>

          <section className="wb-launchpad__card">
            <div className="wb-drawer__title">
              <Icon name="swap" size={16} />
              <span>{t("workbench.launchpad.quickCompareTitle")}</span>
            </div>
            <p className="wb-rail__card-hint">{t("workbench.launchpad.quickCompareDesc")}</p>
            <Button
              variant="default"
              icon="swap"
              disabled={!client.localAvailable}
              onClick={() => openCreator("local_sidecar")}
            >
              {t("workbench.launchpad.quickCreate")}
            </Button>
          </section>

          <section className="wb-launchpad__card">
            <div className="wb-drawer__title">
              <Icon name="cloud" size={16} />
              <span>{t("workbench.launchpad.quickHostedTitle")}</span>
            </div>
            <p className="wb-rail__card-hint">{t("workbench.launchpad.quickHostedDesc")}</p>
            <Button
              variant={client.localAvailable ? "default" : "primary"}
              icon="plus"
              onClick={() => openCreator("server_hosted")}
            >
              {t("workbench.launchpad.quickCreate")}
            </Button>
          </section>
        </div>

        {tools.length > 0 && (
          <section className="wb-launchpad__tools">
            <div className="wb-rail__label" style={{ padding: 0 }}>
              <span>{t("workbench.launchpad.toolsStripTitle")}</span>
            </div>
            <div className="wb-launchpad__chips">
              {tools.map((tool) => (
                <Chip
                  key={tool.tool_id}
                  icon={toolIcon(tool.tool_id)}
                  tone={tool.status === "ready" && tool.policyAllowed ? "done" : "neutral"}
                >
                  {tool.name} ·{" "}
                  {tool.status === "ready" ? t("workbench.tabs.toolReady") : t("workbench.tabs.toolMissing")}
                </Chip>
              ))}
            </div>
          </section>
        )}
      </div>

      <NewDeskDialog
        key={launchHost}
        open={newDeskOpen}
        onOpenChange={setNewDeskOpen}
        defaultHost={launchHost}
        onCreated={(deskId) => {
          void navigate({ to: "/workbench/$deskId", params: { deskId } });
        }}
      />
    </main>
  );
}
