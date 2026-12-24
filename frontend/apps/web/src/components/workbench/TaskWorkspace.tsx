import { type Actor, type Issue, type OrgSummary, useChannels, useIssueActivity, useIssues } from "@vortoone/client";
import { can } from "@vortoone/client/lib/permissions";
import { issueEventText, STATUS_ICON } from "@vortoone/client/lib/issues";
import { Link } from "@tanstack/react-router";
import { Alert, Button, Icon, SearchField, ymd } from "@vortoone/ui";
import { type ReactNode, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useDirectory } from "@/hooks/useDirectory";
import { TaskOverview } from "./TaskOverview";
import { LayoutEditor, PANEL_ICONS } from "./LayoutEditor";
import {
  assignment,
  layoutKey,
  PRESETS,
  SCOPES,
  VIEWS,
  taskMatches,
  type PanelId,
  type Scope,
  type WorkspaceLayout,
} from "./layout";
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

function TaskBoard({
  org,
  userId,
  surface,
  workId,
  renderAction,
  storageKey,
  layout,
}: Props & { storageKey: string; layout: WorkspaceLayout | null }) {
  const { t } = useTranslation();
  const issues = useIssues(org.id);
  const dir = useDirectory(org.id);
  const channels = useChannels(org.id);
  const [choice, setChoice] = useState<Scope>();
  const [filter, setFilter] = useState("");
  const [selected, select] = useState<string | null | undefined>(workId);
  const [editing, edit] = useState<"manual" | "design" | null>(null);
  const [failed, setFailed] = useState(false);
  const all = issues.isError ? [] : (issues.data ?? []);
  const initial = layout?.scope ?? (surface === "team" ? "team" : "mine");
  const target = workId && selected === workId && all.find((i) => i.id === workId);
  const scope = choice ?? (target && !taskMatches(target, initial, userId) ? "team" : initial);
  const visible = all.filter(
    (i) =>
      taskMatches(i, scope, userId) &&
      ["#" + i.number, i.title, i.project?.name, ...i.labels]
        .join(" ")
        .toLowerCase()
        .includes(filter.trim().toLowerCase()),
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
  const overview = view !== "split" && !mobileDetails;
  const issue = overview ? undefined : selected ? visible.find((i) => i.id === selected) : visible[0];
  const activity = useIssueActivity(org.id, issue?.id);
  const updates = activity.isError ? [] : (activity.data ?? []);
  const assigned = issue && activity.isSuccess && assignment(issue, updates);
  const who = (actor: Actor | null) => (actor ? dir.authorName(actor) : t("workbench.board.unassigned"));
  const channel = channels.data?.find((c) => c.id === issue?.channelId);
  const completed = issue?.criteria.filter((c) => c.done).length ?? 0;
  const params = { orgId: org.id, number: String(issue?.number) };
  // Outside /org there is no team event stream invalidating the board.
  const refresh = issues.refetch;
  const loadActivity = activity.refetch;
  const activeId = issue?.id;
  useEffect(() => {
    if (team) return;
    const timer = setInterval(() => {
      if (document.hidden) return;
      void refresh();
      if (activeId) void loadActivity();
    }, 30_000);
    return () => clearInterval(timer);
  }, [refresh, team, loadActivity, activeId]);

  function switchTo(next: Scope) {
    setChoice(next);
    setFilter("");
    select(null);
    showDetails(false);
  }
  function open(item: Issue) {
    select(item.id);
    showDetails(true);
  }
  function save(next: WorkspaceLayout | null) {
    if (!saveLayout(storageKey, next)) return false;
    setFailed(false);
    const newScope = next?.scope ?? (team ? "team" : "mine");
    const newView = next ? (next.view ?? "split") : defaultView;
    if (newScope !== initial || !next) switchTo(newScope);
    else if (newView !== view) showDetails(false);
    return true;
  }

  function panel(id: PanelId, item: Issue) {
    switch (id) {
      case "brief":
        return (
          <>
            <p className="task-text">{item.description || t("workbench.board.noBrief")}</p>
            {(item.project || channel || item.labels.length > 0) && (
              <div className="task-tags">
                {item.project && <span>{item.project.name}</span>}
                {channel && (
                  <Link to="/org/$orgId/c/$channelId" params={{ orgId: org.id, channelId: channel.id }}>
                    #{channel.name}
                  </Link>
                )}
                {item.labels.map((label) => (
                  <span key={label}>{label}</span>
                ))}
              </div>
            )}
          </>
        );
      case "criteria":
        return item.criteria.length ? (
          <>
            <progress value={completed} max={item.criteria.length} aria-label={t("workbench.board.criteria")} />
            {item.criteria.map((c) => (
              <div key={c.id} className="task-check" data-done={c.done}>
                <Icon name={c.done ? "stageDone" : "stageTodo"} size={16} />
                <span>{c.text}</span>
                {c.doneBy && <small>{who(c.doneBy)}</small>}
              </div>
            ))}
          </>
        ) : (
          <p>{t("workbench.board.noCriteria")}</p>
        );
      case "discussion":
        return (
          <div className="task-links">
            <span>
              {item.conversation?.count
                ? t("workbench.board.messages", { total: item.conversation.count })
                : t("workbench.board.noChat")}
            </span>
            {item.conversation?.participants.map(who).join(" · ")}
            <Link to="/org/$orgId/issues/$number" params={params} search={{ discussion: true }}>
              {t("workbench.board.thread")} <Icon name="arrowRight" size={14} />
            </Link>
          </div>
        );
      case "people":
        return (
          <div className="task-links">
            {[
              ...new Map(
                [
                  item.createdBy,
                  item.assignee,
                  ...item.criteria.map((c) => c.doneBy),
                  ...updates.map((a) => a.author),
                  ...(item.conversation?.participants ?? []),
                ]
                  .filter((a): a is Actor => !!a)
                  .map((a) => [a.type + a.id, a]),
              ).entries(),
            ].map(([id, actor]) => (
              <span key={id}>
                <Icon name={actor.type === "agent" ? "agent" : "person"} size={14} /> {who(actor)}
              </span>
            ))}
            <Link to="/org/$orgId/team" params={{ orgId: org.id }} search={{ workspace: false }}>
              {t("workbench.board.members")}
            </Link>
          </div>
        );
      case "channels":
        return (
          <div className="task-links">
            {channels.isError ? (
              <Button size="sm" onClick={() => void channels.refetch()}>
                {t("workbench.fleet.refresh")}
              </Button>
            ) : channels.data?.length ? (
              channels.data.map((c) => (
                <Link key={c.id} to="/org/$orgId/c/$channelId" params={{ orgId: org.id, channelId: c.id }}>
                  #{c.name}
                </Link>
              ))
            ) : (
              t(channels.isLoading ? "workbench.launchpad.loading" : "workbench.board.noChannels")
            )}
          </div>
        );
      case "activity":
        return activity.isError ? (
          <Button size="sm" onClick={() => void activity.refetch()}>
            {t("workbench.fleet.refresh")}
          </Button>
        ) : updates.length ? (
          [...updates]
            .sort((a, b) => Date.parse(b.createdAt) - Date.parse(a.createdAt))
            .slice(0, 5)
            .map((a) => (
              <p key={a.id} className="task-event">
                <b>{who(a.author)}</b>
                <span>{a.kind === "event" ? issueEventText(t, a) : a.text}</span>
                <time>{a.createdAt.slice(5, 10)}</time>
              </p>
            ))
        ) : (
          <p>{t(activity.isLoading ? "workbench.launchpad.loading" : "workbench.board.noActivity")}</p>
        );
    }
  }

  const filters = (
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
    <section className="task-workspace" data-team={team}>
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
          <Link to="/org/$orgId/issues" params={{ orgId: org.id }}>
            <Icon name="issues" size={16} />
            {t("workbench.board.board")}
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
                <Icon name={mode === "agenda" ? "calendar" : mode === "kanban" ? "grid" : "list"} size={14} />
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
      ) : overview ? (
        <div className="task-overview-wrap">
          <div className="task-toolbar">{filters}</div>
          {visible.length ? (
            <TaskOverview view={view} issues={visible} who={who} onOpen={open} />
          ) : (
            <div className="task-placeholder">
              {t(filter ? "workbench.board.noResults" : "workbench.board.empty")}
              {scope !== "team" && (
                <Button size="sm" onClick={() => switchTo("team")}>
                  {t("workbench.board.showTeam")}
                </Button>
              )}
            </div>
          )}
        </div>
      ) : (
        <div className="task-split" data-details={mobileDetails} data-drill={view !== "split"}>
          <div className="task-list">
            {filters}
            <div className="task-rows">
              {visible.map((i) => (
                <button
                  key={i.id}
                  type="button"
                  className="task-row"
                  aria-pressed={i.id === issue?.id}
                  onClick={() => open(i)}
                >
                  <span className="task-stage" data-stage={i.status}>
                    <Icon name={STATUS_ICON[i.status]} size={16} />
                  </span>
                  <span>
                    <strong>{i.title}</strong>
                    <small>
                      #{i.number} · {scope === "mine" ? t(`issues.status.${i.status}`) : who(i.assignee)}
                      {i.dueDate && <time>{i.dueDate.slice(5)}</time>}
                    </small>
                  </span>
                </button>
              ))}
              {!visible.length && (
                <div className="task-placeholder">
                  {t(filter ? "workbench.board.noResults" : "workbench.board.empty")}
                  {scope !== "team" && (
                    <Button size="sm" onClick={() => switchTo("team")}>
                      {t("workbench.board.showTeam")}
                    </Button>
                  )}
                </div>
              )}
            </div>
          </div>
          <div className="task-detail" key={issue?.id}>
            <button
              type="button"
              className="task-back"
              aria-label={t("workbench.board.back")}
              onClick={() => showDetails(false)}
            >
              <Icon name="chevronLeft" />
              {t(view === "split" ? "workbench.board.back" : `workbench.board.${view}`)}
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
                    {t(assigned ? "workbench.board.assigned" : "workbench.board.creator")}
                    <b>{who(assigned ? assigned.author : issue.createdBy)}</b>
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
                {issue.blocked && <Alert tone="neutral">{issue.blocked.text || issue.blocked.reason}</Alert>}
                <div className="task-actions">
                  {can(org, "talk_to_agents") && !org.deletion && (
                    <Link className="task-ask" to="/org/$orgId/issues/$number" params={params} search={{ talk: true }}>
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
                {current.panels.map((id) => (
                  <section className="task-panel" key={id}>
                    <h4>
                      <Icon name={PANEL_ICONS[id]} size={16} />
                      {t(`workbench.board.${id}`)}
                      {id === "criteria" && issue.criteria.length > 0 && (
                        <small>
                          {completed} / {issue.criteria.length}
                        </small>
                      )}
                    </h4>
                    {panel(id, issue)}
                  </section>
                ))}
              </>
            ) : (
              <div className="task-placeholder">
                <Icon name="issues" size={20} />
                {t(selected ? "workbench.board.unavailable" : "workbench.board.pick")}
                {selected && <Button onClick={() => switchTo("team")}>{t("workbench.board.showTeam")}</Button>}
              </div>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
