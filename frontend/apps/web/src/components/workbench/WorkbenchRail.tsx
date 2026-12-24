import { useMe, type WorkbenchDesk, type WorkbenchEnterpriseWorkItem, type WorkbenchSession } from "@vortoone/client";
import { Alert, Button, Chip, Icon, Kbd, OPEN_LAYER, SearchField, shortcut } from "@vortoone/ui";
import { Link, useNavigate } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { SpaceModeSwitcher } from "@/components/SpaceModeSwitcher";
import { rememberSpace, resolveEnterpriseOrgId } from "@/lib/space-mode";
import { STORAGE_KEYS, storage } from "@/lib/storage";
import { NewDeskDialog } from "./NewDeskDialog";
import { WorkbenchTools } from "./WorkbenchTools";
import { sessionStateKey, shortPath, toolIcon } from "./tool-meta";
import { useWorkbench } from "./WorkbenchProvider";

export interface WorkbenchRailProps {
  activeDeskId?: string;
  activeSessionId?: string;
}

export function WorkbenchRail({ activeDeskId, activeSessionId }: WorkbenchRailProps) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const me = useMe().data;
  const {
    desks,
    loadingDesks,
    desksError,
    hostInfo,
    sidecarHealth,
    enterpriseWork,
    toolsByHost,
    client,
    refreshDesks,
    refreshEnterpriseWork,
    refreshSidecarHealth,
  } = useWorkbench();

  const [newDeskOpen, setNewDeskOpen] = useState(false);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [query, setQuery] = useState("");
  const search = useRef<HTMLInputElement>(null);
  const firstResult = useRef<HTMLAnchorElement>(null);
  const [showArchived, setShowArchived] = useState(false);
  const [pullingId, setPullingId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  useEffect(() => {
    const onShortcut = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.altKey || event.shiftKey ||
          !(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== "k") return;
      // The compact rail is a closed drawer. A terminal may already have consumed Ctrl+K.
      if (window.matchMedia?.("(max-width: 760px)").matches || document.querySelector(OPEN_LAYER)) return;
      event.preventDefault();
      search.current?.focus();
      search.current?.select();
    };
    // On small screens the navigation drawer also handles Escape in capture.
    // Give clearing the focused search priority, then allow a second Esc to close it.
    const clearSearch = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.isComposing || event.defaultPrevented ||
          event.target !== search.current || !search.current?.value || document.querySelector(OPEN_LAYER)) return;
      event.preventDefault();
      setQuery("");
    };
    window.addEventListener("keydown", onShortcut);
    window.addEventListener("keydown", clearSearch, true);
    return () => {
      window.removeEventListener("keydown", onShortcut);
      window.removeEventListener("keydown", clearSearch, true);
    };
  }, []);

  const keyword = query.trim().toLowerCase();
  const matches = (value?: string | null) => !!value?.toLowerCase().includes(keyword);
  const toolName = (desk: WorkbenchDesk, session: WorkbenchSession) =>
    toolsByHost[desk.execution_host].find((tool) => tool.tool_id === session.tool_id)?.name ?? session.tool_id;
  const results = desks.flatMap((desk) => {
    const matchesProject = !keyword || matches(desk.title) || matches(desk.base_branch) || matches(shortPath(desk.working_dir));
    const sessions = (desk.sessions ?? []).filter((s) =>
      matchesProject || matches(s.title) || matches(s.worktree_branch) || matches(s.tool_id) || matches(toolName(desk, s)),
    );
    return matchesProject || sessions.length ? [{ desk, sessions, matchesProject }] : [];
  });
  const activeDesks = results.filter(({ desk }) => desk.status === "active");
  const archivedDesks = results.filter(({ desk }) => desk.status === "archived");
  const first = activeDesks[0] ?? archivedDesks[0];
  const fleetAttention = desks.filter((d) => d.status === "active").reduce(
    (sum, d) =>
      sum +
      (d.sessions ?? []).filter((s) =>
        s.execution_state === "waiting_user" ||
        s.execution_state === "quota_limited" ||
        s.execution_state === "failed",
      ).length,
    0,
  );
  const orgId = resolveEnterpriseOrgId(me, storage.get(STORAGE_KEYS.lastOrg));

  const toggleArchive = async (desk: WorkbenchDesk) => {
    const nextStatus = desk.status === "archived" ? "active" : "archived";
    setActionError(null);
    try {
      await client.updateDesk(desk.id, { status: nextStatus });
      await Promise.all([refreshDesks(), refreshEnterpriseWork(orgId ?? "local")]);
      if (activeDeskId === desk.id && nextStatus === "archived") void navigate({ to: "/workbench" });
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    }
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

  const renderDeskRow = (row: (typeof results)[number]) => {
    const { desk, sessions, matchesProject } = row;
    const isActive = desk.id === activeDeskId;
    const hosted = desk.execution_host === "server_hosted";
    const subtitle = hosted ? t("workbench.host.serverHosted") : desk.base_branch || shortPath(desk.working_dir);
    const isExpanded = !!keyword || (expanded[desk.id] ?? (isActive && !!activeSessionId));
    const archiveLabel = desk.status === "archived" ? t("workbench.rail.restoreDesk") : t("workbench.rail.archiveDesk");
    const current = isActive ? activeSessionId ?? desk.sessions?.[0]?.id : undefined;
    return (
      <div className="wb-project" role="group" aria-label={desk.title} key={desk.id}>
        <div className="wb-project__row" data-active={isActive || undefined}>
          {sessions.length > 0 && !keyword ? (
            <button type="button" className="wb-project__toggle" aria-expanded={isExpanded}
              aria-label={t("workbench.rail.toggleSessions", { title: desk.title })}
              onClick={() => setExpanded((prev) => ({ ...prev, [desk.id]: !isExpanded }))}>
              <Icon name={isExpanded ? "chevronDown" : "chevronRight"} size={14} />
            </button>
          ) : (
            <span className="wb-project__toggle">{sessions.length > 0 && <Icon name="chevronDown" size={14} />}</span>
          )}
          <Link to="/workbench/$deskId" params={{ deskId: desk.id }}
            ref={row === first && matchesProject ? firstResult : undefined}
            search={current ? { sessionId: current } : {}}
            className="wb-project__link" title={[desk.title, subtitle].filter(Boolean).join(" · ")}>
            <Icon name={desk.linked_work_id ? "issues" : hosted ? "cloud" : desk.kind === "code" ? "repo" : "drive"} size={14} />
            <span className="wb-project__caption">
              <span>{desk.title}</span>
              {subtitle && subtitle !== desk.title && (hosted || isActive || (keyword && matches(subtitle))) &&
                <small>{subtitle}</small>}
            </span>
            <span className="wb-project__count" aria-label={t("workbench.rail.sessionsCount", { count: sessions.length })}>
              {sessions.length}
            </span>
          </Link>
          <span className="wb-project__actions">
            <Button variant="ghost" size="sm" iconOnly icon={desk.status === "archived" ? "unarchive" : "archiveBox"}
              aria-label={archiveLabel} title={archiveLabel + " · " + desk.title}
              onClick={() => void toggleArchive(desk)} />
            <Button variant="ghost" size="sm" iconOnly icon="trash"
              aria-label={t("workbench.rail.deleteDesk")} title={t("workbench.rail.deleteDesk") + " · " + desk.title}
              onClick={() => void handleDelete(desk)} />
          </span>
        </div>
        {isExpanded && sessions.length > 0 && (
          <div className="wb-project__sessions">
            {sessions.map((session, index) => {
              const fileSession = session.tool_id === "builtin" && !!session.worktree_path;
              const state = t(sessionStateKey(session.execution_state));
              const tool = toolName(desk, session);
              const branch = session.worktree_branch;
              const detail = keyword && !matchesProject && !matches(session.title)
                ? (matches(branch) ? branch : tool) : null;
              return (
                <Link key={session.id} to="/workbench/$deskId" params={{ deskId: desk.id }}
                  ref={row === first && !matchesProject && index === 0 ? firstResult : undefined}
                  search={{ sessionId: session.id, view: fileSession ? "files" : undefined }}
                  className="wb-project-session" data-active={current === session.id || undefined}
                  title={[session.title, tool, branch, state].filter(Boolean).join(" · ")}>
                  <Icon name={fileSession ? "file" : toolIcon(session.tool_id)} size={14}
                    label={fileSession ? t("workbench.files.tabLabel") : undefined} />
                  <span className="wb-project__caption">
                    <span>{session.title}</span>
                    {detail && <small>{detail}</small>}
                  </span>
                  <span className="wb-dot" data-status={session.execution_state} />
                  <small>{state}</small>
                </Link>
              );
            })}
          </div>
        )}
      </div>
    );
  };

  return (
    <aside className="wb-rail" aria-label={t("workbench.space.personal")}>
      <div className="wb-rail__top">
        <SpaceModeSwitcher active="workbench" />
        <Button icon="plus" variant="primary" block onClick={() => setNewDeskOpen(true)}>
          {t("workbench.rail.newDesk")}
        </Button>
        <Link to="/workbench" className="wb-overview-link" data-active={!activeDeskId || undefined}>
          <Icon name="grid" size={16} />
          <span>{t("workbench.fleet.navButton")}</span>
          {fleetAttention > 0 && <Chip tone="waiting">{t("workbench.rail.attention", { count: fleetAttention })}</Chip>}
        </Link>
        <SearchField
          ref={search}
          className="wb-rail-search"
          size="sm"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={t("filters.searchPlaceholder")}
          aria-label={t("workbench.rail.search")}
          title={t("workbench.rail.searchHint")}
          aria-keyshortcuts="Control+K Meta+K"
          shortcut={<Kbd aria-hidden="true">{shortcut("K")}</Kbd>}
          clearLabel={t("workbench.fleet.clear")}
          onClear={() => setQuery("")}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.nativeEvent.isComposing && e.keyCode !== 229 && keyword && firstResult.current) {
              e.preventDefault();
              firstResult.current.click();
              setQuery("");
            }
          }}
        />
        {actionError && <Alert tone="danger">{actionError}</Alert>}
      </div>

      <div className="wb-rail__scroll">
        <section className="wb-rail__section wb-project-list">
          <div className="wb-rail__label">
            <span>{t("workbench.rail.activeDesks")}</span>
            <span>{activeDesks.length}</span>
          </div>
          {!loadingDesks && !desksError && activeDesks.length === 0 && (!keyword || !archivedDesks.length) ? (
            <p role="status" className="wb-rail__empty">
              {keyword ? t("workbench.rail.noMatches") : t("workbench.rail.noDesks")}
            </p>
          ) : (
            activeDesks.map(renderDeskRow)
          )}
        </section>

        {archivedDesks.length > 0 && (
          <section className="wb-rail__section wb-project-list">
            <button
              type="button"
              className="wb-rail__label"
              style={{ border: "none", background: "transparent", cursor: "pointer" }}
              disabled={!!keyword}
              aria-expanded={!!keyword || showArchived}
              onClick={() => setShowArchived((v) => !v)}
            >
              <span>
                {t("workbench.rail.archivedDesks")} ({archivedDesks.length})
              </span>
              <Icon name={keyword || showArchived ? "chevronDown" : "chevronRight"} size={14} />
            </button>
            {(keyword || showArchived) && archivedDesks.map(renderDeskRow)}
          </section>
        )}

        <section className="wb-rail__card" data-empty={!enterpriseWork.length || undefined}>
          <div className="wb-rail__card-title">
            <Icon name="issues" size={14} />
            <span>{t("workbench.rail.assignedTitle")}</span>
            <span style={{ marginLeft: "auto" }}>{enterpriseWork.length}</span>
          </div>
          {enterpriseWork.length > 0 && (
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

      <WorkbenchTools />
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

      {newDeskOpen && <NewDeskDialog
        open={newDeskOpen}
        onOpenChange={setNewDeskOpen}
        onCreated={(deskId) => {
          void navigate({ to: "/workbench/$deskId", params: { deskId } });
        }}
      />}
    </aside>
  );
}
