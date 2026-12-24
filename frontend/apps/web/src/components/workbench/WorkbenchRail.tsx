import { useMe, type WorkbenchDesk, type WorkbenchEnterpriseWorkItem } from "@vortoone/client";
import { Alert, Button, Chip, Icon } from "@vortoone/ui";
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
  const {
    desks,
    loadingDesks,
    hostInfo,
    sidecarHealth,
    enterpriseWork,
    client,
    refreshDesks,
    refreshEnterpriseWork,
    refreshSidecarHealth,
  } = useWorkbench();

  const [newDeskOpen, setNewDeskOpen] = useState(false);
  const [showArchived, setShowArchived] = useState(false);
  const [pullingId, setPullingId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const activeDesks = desks.filter((d) => d.status === "active");
  const archivedDesks = desks.filter((d) => d.status === "archived");
  const fleetAttention = activeDesks.reduce(
    (sum, d) =>
      sum +
      (d.sessions ?? []).filter((s) =>
        s.execution_state === "waiting_user" ||
        s.execution_state === "quota_limited" ||
        s.execution_state === "failed" ||
        s.execution_state === "running",
      ).length,
    0,
  );
  const orgId = resolveEnterpriseOrgId(me, storage.get(STORAGE_KEYS.lastOrg));

  const toggleArchive = async (desk: WorkbenchDesk) => {
    const nextStatus = desk.status === "archived" ? "active" : "archived";
    await client.updateDesk(desk.id, { status: nextStatus });
    await Promise.all([refreshDesks(), refreshEnterpriseWork(orgId ?? "local")]);
  };

  const handleDelete = async (desk: WorkbenchDesk) => {
    if (!window.confirm(t("workbench.rail.deleteConfirm", { title: desk.title }))) return;
    setActionError(null);
    try {
      await client.deleteDesk(desk.id, { cleanupWorktrees: true, force: false });
      await Promise.all([refreshDesks(), refreshEnterpriseWork(orgId ?? "local")]);
      if (activeDeskId === desk.id) void navigate({ to: "/workbench" });
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    }
  };

  const linkedDesk = (item: WorkbenchEnterpriseWorkItem) =>
    desks.find((desk) => desk.id === item.linkedDeskId);

  const handlePullWork = async (item: WorkbenchEnterpriseWorkItem) => {
    setActionError(null);
    const existing = linkedDesk(item);
    if (existing) {
      void navigate({ to: "/workbench/$deskId", params: { deskId: existing.id } });
      return;
    }
    setPullingId(item.id);
    try {
      const pulled = await client.pullEnterpriseWork({
        workId: item.id,
        orgId: orgId ?? item.orgId ?? "local",
      });
      await Promise.all([refreshDesks(), refreshEnterpriseWork(orgId ?? "local")]);
      void navigate({ to: "/workbench/$deskId", params: { deskId: pulled.desk.id } });
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setPullingId(null);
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
            <Icon name={desk.linked_work_id ? "issues" : desk.kind === "code" ? "repo" : "layers"} size={14} />
            <span>{desk.title}</span>
          </span>
          <span className="wb-desk-row__meta">
            {desk.execution_host === "server_hosted" && (
              <Chip tone="info">{t("workbench.host.serverHosted")}</Chip>
            )}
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
        <div style={{ display: "flex", gap: 6 }}>
          <Button icon="plus" style={{ flex: 1 }} onClick={() => setNewDeskOpen(true)}>
            {t("workbench.rail.newDesk")}
          </Button>
          <Button
            variant={!activeDeskId ? "primary" : "ghost"}
            icon="grid"
            aria-label={t("workbench.fleet.navButton")}
            title={t("workbench.fleet.navButton")}
            onClick={() => void navigate({ to: "/workbench" })}
          >
            {fleetAttention > 0 ? String(fleetAttention) : undefined}
          </Button>
        </div>
        {actionError && <Alert tone="danger">{actionError}</Alert>}
      </div>

      <div className="wb-rail__scroll">
        <section className="wb-rail__section">
          <div className="wb-rail__label">
            <span>{t("workbench.rail.activeDesks")}</span>
            <span>{activeDesks.length}</span>
          </div>
          {!loadingDesks && activeDesks.length === 0 ? (
            <p className="wb-rail__empty">
              {client.localAvailable ? t("workbench.rail.noDesks") : t("workbench.host.hostedOnly")}
            </p>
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
            <span style={{ marginLeft: "auto" }}>{enterpriseWork.length}</span>
          </div>
          {enterpriseWork.length === 0 ? (
            <p className="wb-rail__card-hint">{t("workbench.drawer.noEnterpriseWork")}</p>
          ) : (
            <div className="wb-work-list">
              {enterpriseWork.slice(0, 6).map((item) => (
                <div key={item.id} className="wb-work-item">
                  <div className="wb-work-item__head">
                    <span className="wb-work-item__title" title={item.title}>
                      #{item.number} {item.title}
                    </span>
                    <Chip tone={item.status === "in_review" ? "done" : "neutral"}>
                      {item.status === "in_progress"
                        ? t("workbench.drawer.workStatusInProgress")
                        : item.status === "in_review"
                          ? t("workbench.drawer.workStatusInReview")
                          : item.status === "done"
                            ? t("workbench.drawer.workStatusDone")
                            : t("workbench.drawer.workStatusTodo")}
                    </Chip>
                  </div>
                  <Button
                    variant={linkedDesk(item) ? "ghost" : "default"}
                    size="sm"
                    icon={linkedDesk(item) ? "arrowRight" : "download"}
                    disabled={pullingId === item.id}
                    onClick={() => void handlePullWork(item)}
                  >
                    {pullingId === item.id
                      ? t("workbench.drawer.pulling")
                      : linkedDesk(item)
                        ? t("workbench.drawer.openLinkedDesk")
                        : t("workbench.drawer.pullToDesk")}
                  </Button>
                </div>
              ))}
            </div>
          )}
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
        <span className="wb-host-badge" title={sidecarHealth?.error || sidecarHealth?.localOrigin || ""}>
          <span
            className="wb-dot"
            data-status={
              !client.localAvailable
                ? "finished"
                : sidecarHealth === null
                  ? "running"
                  : sidecarHealth.reachable
                    ? "finished"
                    : "failed"
            }
          />
          <span>
            {!client.localAvailable
              ? t("workbench.host.serverHosted")
              : sidecarHealth && !sidecarHealth.reachable
                ? t("workbench.host.sidecarOffline")
                : hostInfo?.mode === "local_sidecar" && hostInfo.localOrigin === window.location.origin
                  ? `${t("workbench.host.localSidecar")}${sidecarHealth?.latencyMs != null ? ` · ${sidecarHealth.latencyMs}ms` : ""}`
                  : t("workbench.host.sameOrigin")}
          </span>
          {client.localAvailable && sidecarHealth && !sidecarHealth.reachable && (
            <Button variant="ghost" size="sm" onClick={() => void refreshSidecarHealth()}>
              {t("workbench.host.sidecarRetry")}
            </Button>
          )}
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
