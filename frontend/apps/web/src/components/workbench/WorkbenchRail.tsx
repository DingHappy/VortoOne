import { useMe, type WorkbenchDesk } from "@vortoone/client";
import { Button, Icon } from "@vortoone/ui";
import { Link, useNavigate } from "@tanstack/react-router";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { SpaceModeSwitcher } from "@/components/SpaceModeSwitcher";
import { rememberSpace, resolveEnterpriseOrgId } from "@/lib/space-mode";
import { STORAGE_KEYS, storage } from "@/lib/storage";
import { NewDeskDialog } from "./NewDeskDialog";
import { shortPath } from "./tool-meta";
import { useWorkbench } from "./WorkbenchProvider";

export interface WorkbenchRailProps {
  activeDeskId?: string;
}

export function WorkbenchRail({ activeDeskId }: WorkbenchRailProps) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const me = useMe().data;
  const { desks, loadingDesks, hostInfo, client, refreshDesks } = useWorkbench();

  const [newDeskOpen, setNewDeskOpen] = useState(false);
  const [showArchived, setShowArchived] = useState(false);

  const activeDesks = desks.filter((d) => d.status === "active");
  const archivedDesks = desks.filter((d) => d.status === "archived");
  const orgId = resolveEnterpriseOrgId(me, storage.get(STORAGE_KEYS.lastOrg));

  const toggleArchive = async (desk: WorkbenchDesk) => {
    const nextStatus = desk.status === "archived" ? "active" : "archived";
    await client.updateDesk(desk.id, { status: nextStatus });
    await refreshDesks();
  };

  const handleDelete = async (desk: WorkbenchDesk) => {
    if (typeof window !== "undefined" && !window.confirm(t("workbench.rail.deleteConfirm"))) return;
    await client.deleteDesk(desk.id, { cleanupWorktrees: true, force: true });
    await refreshDesks();
    if (activeDeskId === desk.id) {
      void navigate({ to: "/workbench" });
    }
  };

  const renderDeskRow = (desk: WorkbenchDesk) => {
    const isActive = desk.id === activeDeskId;
    const sessions = desk.sessions ?? [];
    const subtitle =
      desk.base_branch || shortPath(desk.working_dir) || t("workbench.rail.sessionsCount", { count: sessions.length });
    return (
      <div key={desk.id} className="wb-desk-row" data-active={isActive || undefined}>
        <Link to="/workbench/$deskId" params={{ deskId: desk.id }} className="wb-desk-row__main">
          <span className="wb-desk-row__title">
            <Icon name={desk.kind === "code" ? "repo" : "layers"} size={14} />
            <span>{desk.title}</span>
          </span>
          <span className="wb-desk-row__meta">
            <span>{subtitle}</span>
            {sessions.length > 0 && (
              <span
                className="wb-desk-row__dots"
                aria-label={t("workbench.rail.sessionsCount", { count: sessions.length })}
              >
                {sessions.slice(0, 5).map((s) => (
                  <span
                    key={s.id}
                    className="wb-dot"
                    data-status={s.execution_state}
                    title={`${s.title} (${s.execution_state})`}
                  />
                ))}
              </span>
            )}
          </span>
        </Link>
        <span className="wb-desk-row__acts">
          <Button
            variant="ghost"
            size="sm"
            iconOnly
            icon={desk.status === "archived" ? "unarchive" : "archiveBox"}
            aria-label={desk.status === "archived" ? t("workbench.rail.restoreDesk") : t("workbench.rail.archiveDesk")}
            title={desk.status === "archived" ? t("workbench.rail.restoreDesk") : t("workbench.rail.archiveDesk")}
            onClick={() => void toggleArchive(desk)}
          />
          <Button
            variant="ghost"
            size="sm"
            iconOnly
            icon="trash"
            aria-label={t("workbench.rail.deleteDesk")}
            title={t("workbench.rail.deleteDesk")}
            onClick={() => void handleDelete(desk)}
          />
        </span>
      </div>
    );
  };

  return (
    <aside className="wb-rail" aria-label={t("workbench.space.personal")}>
      <div className="wb-rail__top">
        <SpaceModeSwitcher active="workbench" />
        <Button icon="plus" block onClick={() => setNewDeskOpen(true)}>
          {t("workbench.rail.newDesk")}
        </Button>
      </div>

      <div className="wb-rail__scroll">
        <section className="wb-rail__section">
          <div className="wb-rail__label">
            <span>{t("workbench.rail.activeDesks")}</span>
            <span>{activeDesks.length}</span>
          </div>
          {!loadingDesks && activeDesks.length === 0 ? (
            <p className="wb-rail__empty">{t("workbench.rail.noDesks")}</p>
          ) : (
            activeDesks.map(renderDeskRow)
          )}
        </section>

        {archivedDesks.length > 0 && (
          <section className="wb-rail__section">
            <button
              type="button"
              className="wb-rail__label"
              style={{ border: "none", background: "transparent", cursor: "pointer" }}
              onClick={() => setShowArchived((v) => !v)}
            >
              <span>
                {t("workbench.rail.archivedDesks")} ({archivedDesks.length})
              </span>
              <Icon name={showArchived ? "chevronDown" : "chevronRight"} size={14} />
            </button>
            {showArchived && archivedDesks.map(renderDeskRow)}
          </section>
        )}

        <section className="wb-rail__card">
          <div className="wb-rail__card-title">
            <Icon name="issues" size={14} />
            <span>{t("workbench.rail.assignedTitle")}</span>
          </div>
          <p className="wb-rail__card-hint">{t("workbench.rail.assignedHint")}</p>
          {orgId && (
            <Button
              variant="ghost"
              size="sm"
              icon="arrowRight"
              onClick={() => {
                rememberSpace("enterprise");
                void navigate({ to: "/org/$orgId/issues", params: { orgId } });
              }}
            >
              {t("workbench.rail.openEnterpriseTasks")}
            </Button>
          )}
        </section>
      </div>

      <footer className="wb-rail__foot">
        <span className="wb-host-badge">
          <span className="wb-dot" data-status="finished" />
          <span>
            {hostInfo?.mode === "local_sidecar"
              ? t("workbench.host.localSidecar")
              : t("workbench.host.sameOrigin")}
          </span>
        </span>
        {me?.user.name && <span>{me.user.name}</span>}
      </footer>

      <NewDeskDialog
        open={newDeskOpen}
        onOpenChange={setNewDeskOpen}
        onCreated={(deskId) => {
          void navigate({ to: "/workbench/$deskId", params: { deskId } });
        }}
      />
    </aside>
  );
}
