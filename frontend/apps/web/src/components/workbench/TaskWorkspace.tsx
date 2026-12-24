import { type Actor, type Issue, type OrgSummary, useIssueActivity, useIssues } from "@vortoone/client";
import { blockedText } from "@vortoone/client/lib/long-work";
import { can } from "@vortoone/client/lib/permissions";
import { STATUS_ICON } from "@vortoone/client/lib/issues";
import { Link } from "@tanstack/react-router";
import { Alert, Button, Icon, SearchField, useNow, ymd } from "@vortoone/ui";
import { type ReactNode, useState } from "react";
import { useTranslation } from "react-i18next";
import { useDirectory } from "@/hooks/useDirectory";
import { TaskHandoff } from "./TaskHandoff";
import { TASK_VIEWS } from "./TaskViews";
import { LayoutEditor } from "./LayoutEditor";
import {
  assignment,
  layoutKey,
  PRESETS,
  SCOPES,
  VIEWS,
  VIEW_ICONS,
  matchesFilters,
  taskMatches,
  type Scope,
  type WorkspaceLayout,
} from "./layout";
import { useBoardRefresh } from "./use-board-refresh";
import { saveLayout, useLayout } from "./use-layout";
import "./task-workspace.css";
import "./task-overview.css";

interface Props {
  org: OrgSummary;
  userId: string;
  surface: "team" | "personal";
  workId?: string;
  renderAction?: (issue: Issue) => ReactNode;
}

// Remount on identity or deep-link changes so stale selections and query placeholders
// from a different team cannot target a new team's task.
export function TaskWorkspace(props: Props) {
  const storageKey = layoutKey(props.userId, props.org.id, props.surface);
  const layout = useLayout(storageKey);
  return (
    <TaskBoard {...props} storageKey={storageKey} layout={layout} key={JSON.stringify([storageKey, props.workId])} />
  );
}

// A proposal is rendered with live, permission-filtered data only after Preview.
// It has no persistence target, so interacting with it cannot replace a saved view.
export function TaskPreview({ org, userId, layout }: Pick<Props, "org" | "userId"> & { layout: WorkspaceLayout }) {
  return (
    <TaskBoard
      surface="team"
      org={org}
      userId={userId}
      layout={layout}
      key={JSON.stringify([org.id, userId, layout])}
    />
  );
}

function TaskBoard({
  org,
  userId,
  surface,
  workId,
  renderAction,
  storageKey,
  layout,
}: Props & { storageKey?: string; layout: WorkspaceLayout | null }) {
  const preview = !storageKey;
  const { t } = useTranslation();
  const issues = useIssues(org.id);
  const dir = useDirectory(org.id);
  const [choice, setChoice] = useState<Scope>();
  const [filter, setFilter] = useState("");
  const [selected, setSelected] = useState<string | null | undefined>(workId);
  const [editing, edit] = useState<"manual" | "design" | null>(null);
  const [failed, setFailed] = useState(false);
  const today = ymd(new Date(useNow(layout?.filters?.length ? 60_000 : false)));
  const authorized = issues.isError || issues.isPlaceholderData ? [] : (issues.data ?? []);
  const all = layout?.filters?.length ? authorized.filter((i) => matchesFilters(i, layout.filters, today)) : authorized;
  const initial = layout?.scope ?? (surface === "team" ? "team" : "mine");
  // An explicit link may fall outside the saved filters. Only resolve it against the
  // current team's authorized list, leaving filtered counts and search results intact.
  const target = workId && selected === workId ? authorized.find((i) => i.id === workId) : undefined;
  const scope = choice ?? (target && !taskMatches(target, initial, userId) ? "team" : initial);
  const search = filter.trim().toLowerCase();
  const visible = all.filter(
    (i) =>
      taskMatches(i, scope, userId) &&
      (!search || ["#" + i.number, i.title, i.project?.name, ...i.labels].join(" ").toLowerCase().includes(search)),
  );
  const team = surface === "team";
  const defaultView = team ? "kanban" : "split";
  const [mobileDetails, showDetails] = useState(!!workId);
  const current: WorkspaceLayout = layout ?? {
    version: 1,
    title: t(`workbench.board.preset.${initial}`),
    scope: initial,
    panels: PRESETS[initial],
    view: defaultView,
  };
  const view = current.view ?? "split";
  const { Component: View, inlineDetails } = TASK_VIEWS[view];
  const issue =
    inlineDetails || mobileDetails
      ? (target ?? (selected ? visible.find((i) => i.id === selected) : visible[0]))
      : undefined;
  const activity = useIssueActivity(org.id, issue?.id);
  const updates = activity.isError || activity.isPlaceholderData ? [] : (activity.data ?? []);
  const assigned = issue && activity.isSuccess && assignment(issue, updates);
  const who = (actor: Actor | null) => (actor ? dir.authorName(actor) : t("workbench.board.unassigned"));
  const params = { orgId: org.id, number: String(issue?.number) };
  function refresh() {
    void issues.refetch({ cancelRefetch: false });
    if (issue) void activity.refetch({ cancelRefetch: false });
  }
  useBoardRefresh(!preview, refresh);

  function switchTo(next: Scope) {
    setChoice(next);
    setFilter("");
    setSelected(null);
    showDetails(false);
  }
  function select(id: string | null) {
    // Keep the scope shown when following a teammate's link, even after
    // searching or selecting a different task clears the linked selection.
    if (target) setChoice(scope);
    setSelected(id);
  }
  function open(item: Issue) {
    select(item.id);
    showDetails(true);
  }
  function save(next: WorkspaceLayout | null) {
    if (!storageKey || !saveLayout(storageKey, next)) return false;
    setFailed(false);
    const newScope = next?.scope ?? (team ? "team" : "mine");
    const newView = next ? (next.view ?? "split") : defaultView;
    const filtersChanged = (current.filters ?? []).join() !== (next?.filters ?? []).join();
    if (filtersChanged) void issues.refetch();
    if (newScope !== initial || !next) switchTo(newScope);
    else if (filtersChanged) {
      select(null);
      showDetails(false);
    } else if (newView !== view) showDetails(false);
    return true;
  }

  const filters = preview ? (
    <strong>
      {t(`workbench.board.${scope}`)} · {visible.length}
    </strong>
  ) : (
    <>
      <div className="task-tabs">
        {SCOPES.map((s) => (
          <button type="button" key={s} aria-pressed={scope === s} onClick={() => switchTo(s)}>
            {t(`workbench.board.${s}`)} <small>{all.filter((i) => taskMatches(i, s, userId)).length}</small>
          </button>
        ))}
      </div>
      <SearchField
        size="sm"
        value={filter}
        onChange={(e) => {
          setFilter(e.target.value);
          select(null);
        }}
        placeholder={t("workbench.board.search")}
        aria-label={t("workbench.board.search")}
        onClear={() => {
          setFilter("");
          select(null);
        }}
        clearLabel={t("workbench.fleet.clear")}
      />
    </>
  );
  return (
    <section className="task-workspace" data-team={team} data-preview={preview || undefined}>
      {!preview && (
        <header>
          <div>
            {!team && (
              <Link className="task-org" to="/org/$orgId/home" params={{ orgId: org.id }}>
                <Icon name="members" size={16} />
                {org.name}
                <Icon name="chevronRight" size={14} />
              </Link>
            )}
            <h2>{current.title}</h2>
          </div>
          <div className="task-controls">
            <Button className="task-refresh" size="sm" variant="ghost" icon="refresh"
              aria-label={t("workbench.board.refresh")} title={t("workbench.board.refresh")}
              loading={issues.isFetching || activity.isFetching} onClick={refresh} />
            <Link
              to="/org/$orgId/issues"
              params={{ orgId: org.id }}
              aria-label={t("workbench.board.board")}
              title={t("workbench.board.board")}
            >
              <Icon name="issues" size={16} />
              <span>{t("workbench.board.board")}</span>
            </Link>
            <div className="task-views" role="group" aria-label={t("workbench.board.form")}>
              {VIEWS.map((mode) => (
                <button
                  key={mode}
                  type="button"
                  aria-pressed={view === mode}
                  onClick={() => {
                    if (mode !== view && !save({ ...current, view: mode })) setFailed(true);
                  }}
                >
                  <Icon name={VIEW_ICONS[mode]} size={14} />
                  {t(`workbench.board.${mode}`)}
                </button>
              ))}
            </div>
            <Button size="sm" icon="preference" onClick={() => edit("manual")}>
              {t("workbench.board.customize")}
            </Button>
            <Button size="sm" icon="agent" variant="agent" onClick={() => edit("design")}>
              {t("workbench.board.design")}
            </Button>
          </div>
        </header>
      )}
      {!preview && !!current.filters?.length && (
        <div className="task-applied-filters">
          {current.filters.map((id) => (
            <span key={id}>{t(`workbench.board.${id}`)}</span>
          ))}
          {target && issue && !all.includes(target) && <small>+ #{target.number}</small>}
        </div>
      )}
      {failed && <Alert tone="danger">{t("workbench.board.saveError")}</Alert>}
      {editing && (
        <LayoutEditor
          orgId={org.id}
          current={current}
          startDesign={editing === "design"}
          close={() => edit(null)}
          save={save}
        />
      )}
      {issues.isError ? (
        <div className="task-placeholder">
          <Alert tone="danger">{t("workbench.board.loadError")}</Alert>
          <Button onClick={() => void issues.refetch()}>{t("workbench.fleet.refresh")}</Button>
        </div>
      ) : issues.isPending ? (
        <p role="status">{t("workbench.launchpad.loading")}</p>
      ) : (
        <View
          issues={visible}
          scope={scope}
          selectedId={issue?.id}
          who={who}
          onOpen={open}
          filters={filters}
          showDetails={mobileDetails}
          empty={
            <div className="task-placeholder">
              {t(search || current.filters?.length ? "workbench.board.noResults" : "workbench.board.empty")}
              {!preview && scope !== "team" && (
                <Button size="sm" onClick={() => switchTo("team")}>
                  {t("workbench.board.showTeam")}
                </Button>
              )}
            </div>
          }
          details={
            <div className="task-detail" key={issue?.id}>
              <button
                type="button"
                className="task-back"
                aria-label={t("workbench.board.back")}
                onClick={() => showDetails(false)}
              >
                <Icon name="chevronLeft" />
                {t(inlineDetails ? "workbench.board.back" : `workbench.board.${view}`)}
              </button>
              {issue ? (
                <>
                  <div className="task-meta">
                    <Link to="/org/$orgId/issues/$number" params={params}>
                      #{issue.number} <Icon name="external" size={14} />
                    </Link>
                    <span className="task-stage" data-stage={issue.status}>
                      <Icon name={STATUS_ICON[issue.status]} size={16} />
                      {t(`issues.status.${issue.status}`)}
                    </span>
                    <span data-priority={issue.priority}>
                      <Icon name="flag" size={14} />
                      {t(`issues.priority.${issue.priority}`)}
                    </span>
                  </div>
                  <h3>{issue.title}</h3>
                  <div className="task-facts">
                    <span>
                      {t(issue.assignedBy || assigned ? "workbench.board.assigned" : "workbench.board.creator")}
                      <b>{who(issue.assignedBy ?? (assigned ? assigned.author : issue.createdBy))}</b>
                    </span>
                    {assigned && (
                      <span>
                        {t("workbench.board.when")}
                        <b>
                          <time dateTime={assigned.createdAt}>{ymd(new Date(assigned.createdAt))}</time>
                        </b>
                      </span>
                    )}
                    <span>
                      {t("workbench.board.owner")}
                      <b>{who(issue.assignee)}</b>
                    </span>
                    <span>
                      {t("workbench.board.due")}
                      <b>{issue.dueDate ?? "—"}</b>
                    </span>
                  </div>
                  {issue.blocked && <Alert tone="neutral">{blockedText(t, issue.blocked)}</Alert>}
                  {!preview && (
                    <div className="task-actions">
                      {can(org, "talk_to_agents") && !org.deletion && (
                        <Link
                          className="task-ask"
                          to="/org/$orgId/issues/$number"
                          params={params}
                          search={{ talk: true }}
                        >
                          <Icon name="agent" size={16} />
                          {t("workbench.board.talk")}
                        </Link>
                      )}
                      <Link to="/org/$orgId/issues/$number" params={params} search={{ discussion: true }}>
                        <Icon name="message" size={16} />
                        {t("workbench.board.thread")}
                      </Link>
                      {renderAction ? (
                        renderAction(issue)
                      ) : (
                        <Link to="/workbench" search={{ orgId: org.id, workId: issue.id }}>
                          <Icon name="grid" size={16} />
                          {t("workbench.space.personal")}
                        </Link>
                      )}
                    </div>
                  )}
                  <TaskHandoff
                    enabled={!preview && !org.deletion}
                    onTransition={(next) => {
                      if (!taskMatches(next, scope, userId) || !matchesFilters(next, current.filters, today)) {
                        select(null);
                        showDetails(false);
                      }
                    }}
                    order={current.panels}
                    host={{
                      orgId: org.id,
                      issue,
                      who,
                      activity: {
                        rows: updates,
                        loading: activity.isLoading,
                        retry: activity.isError ? () => void activity.refetch() : undefined,
                      },
                      subtasks: () =>
                        authorized.filter((child) => child.parentIssueId === issue.id && child.id !== issue.id),
                    }}
                  />
                </>
              ) : (
                <div className="task-placeholder">
                  <Icon name="issues" size={20} />
                  {t(selected ? "workbench.board.unavailable" : "workbench.board.pick")}
                  {selected && <Button onClick={() => switchTo("team")}>{t("workbench.board.showTeam")}</Button>}
                </div>
              )}
            </div>
          }
        />
      )}
    </section>
  );
}
