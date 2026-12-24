import { Button, Icon } from "@vortoone/ui";
import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { NewDeskDialog } from "@/components/workbench/NewDeskDialog";
import { useWorkbench } from "@/components/workbench/WorkbenchProvider";

export const Route = createFileRoute("/workbench/")({
  component: WorkbenchIndex,
});

function WorkbenchIndex() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { desks, loadingDesks } = useWorkbench();
  const [newDeskOpen, setNewDeskOpen] = useState(false);

  // Auto-open the most recently updated active desk when entering `/workbench`.
  useEffect(() => {
    if (loadingDesks) return;
    const first = desks.find((d) => d.status === "active");
    if (first) {
      void navigate({ to: "/workbench/$deskId", params: { deskId: first.id }, replace: true });
    }
  }, [desks, loadingDesks, navigate]);

  return (
    <main className="wb-main">
      <div className="wb-empty">
        <Icon name="codeBlock" size={20} />
        <h1 className="wb-empty__title">{t("workbench.tabs.emptyDeskTitle")}</h1>
        <p className="wb-empty__hint">{t("workbench.tabs.emptyDeskHint")}</p>
        <Button icon="plus" onClick={() => setNewDeskOpen(true)}>
          {t("workbench.rail.newDesk")}
        </Button>
      </div>
      <NewDeskDialog
        open={newDeskOpen}
        onOpenChange={setNewDeskOpen}
        onCreated={(deskId) => {
          void navigate({ to: "/workbench/$deskId", params: { deskId } });
        }}
      />
    </main>
  );
}
