import { Link } from "@tanstack/react-router";
import { type Actor, type Issue, type IssueActivity, useChannels, useIssue } from "@vortoone/client";
import { issueEventText, STATUS_ICON } from "@vortoone/client/lib/issues";
import { Button, Icon } from "@vortoone/ui";
import type { ComponentType, ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { PANEL_ICONS, type PanelId } from "./layout";

export interface TaskPanelHost {
  readonly orgId: string;
  readonly issue: Issue;
  readonly who: (actor: Actor | null) => string;
  readonly onCheck?: (criterion: Issue["criteria"][number]) => void;
  readonly pending?: boolean;
  readonly activity: {
    readonly rows: readonly IssueActivity[];
    readonly loading: boolean;
    readonly retry?: () => void;
  };
  readonly subtasks: () => readonly Pick<Issue, "id" | "number" | "status" | "title">[];
}

interface PanelPlugin {
  readonly Component: ComponentType<TaskPanelHost>;
  readonly summary?: (host: TaskPanelHost) => ReactNode;
}

function Brief({ orgId, issue }: TaskPanelHost) {
  const { t } = useTranslation();
  const channels = useChannels(orgId);
  const channel = channels.isSuccess && channels.data.find((c) => c.id === issue.channelId);
  return (
    <>
      <p className="task-text">{issue.description || t("workbench.board.noBrief")}</p>
      {(issue.project || channel || issue.labels.length > 0) && (
        <div className="task-tags">
          {issue.project && <span>{issue.project.name}</span>}
          {channel && (
            <Link to="/org/$orgId/c/$channelId" params={{ orgId, channelId: channel.id }}>
              #{channel.name}
            </Link>
          )}
          {issue.labels.map((label) => (
            <span key={label}>{label}</span>
          ))}
        </div>
      )}
    </>
  );
}

function checked(issue: Issue) {
  return issue.criteria.filter((c) => c.done).length;
}

function Criteria({ issue, who, onCheck, pending }: TaskPanelHost) {
  const { t } = useTranslation();
  if (!issue.criteria.length) return <p>{t("workbench.board.noCriteria")}</p>;
  return (
    <>
      <progress value={checked(issue)} max={issue.criteria.length} aria-label={t("workbench.board.criteria")} />
      {issue.criteria.map((c) => (
        <div key={c.id} className="task-check" data-done={c.done}>
          {onCheck ? (
            <input type="checkbox" aria-label={c.text} disabled={pending} checked={c.done} onChange={() => onCheck(c)} />
          ) : <Icon name={c.done ? "stageDone" : "stageTodo"} size={16} />}
          <span>{c.text}</span>
          {c.doneBy && <small>{who(c.doneBy)}</small>}
        </div>
      ))}
    </>
  );
}

function Discussion({ orgId, issue, who }: TaskPanelHost) {
  const { t } = useTranslation();
  return (
    <div className="task-links">
      <span>
        {issue.conversation?.count
          ? t("workbench.board.messages", { total: issue.conversation.count })
          : t("workbench.board.noChat")}
      </span>
      {issue.conversation?.participants.map(who).join(" · ")}
      <Link
        to="/org/$orgId/issues/$number"
        params={{ orgId, number: String(issue.number) }}
        search={{ discussion: true }}
      >
        {t("workbench.board.thread")} <Icon name="arrowRight" size={14} />
      </Link>
    </div>
  );
}

function People({ orgId, issue, who, activity }: TaskPanelHost) {
  const { t } = useTranslation();
  const people = new Map<string, Actor>();
  for (const actor of [
    issue.createdBy,
    issue.assignee,
    ...issue.criteria.map((c) => c.doneBy),
    ...activity.rows.map((a) => a.author),
    ...(issue.conversation?.participants ?? []),
  ]) {
    if (actor) people.set(actor.type + actor.id, actor);
  }
  return (
    <div className="task-links">
      {[...people].map(([id, actor]) => (
        <span key={id}>
          <Icon name={actor.type === "agent" ? "agent" : "person"} size={14} /> {who(actor)}
        </span>
      ))}
      <Link to="/org/$orgId/team" params={{ orgId }} search={{ workspace: false }}>
        {t("workbench.board.members")}
      </Link>
    </div>
  );
}

function Channels({ orgId }: TaskPanelHost) {
  const { t } = useTranslation();
  const channels = useChannels(orgId);
  return (
    <div className="task-links">
      {channels.isError ? (
        <Button type="button" size="sm" onClick={() => void channels.refetch()}>
          {t("workbench.fleet.refresh")}
        </Button>
      ) : channels.data?.length ? (
        channels.data.map((c) => (
          <Link key={c.id} to="/org/$orgId/c/$channelId" params={{ orgId, channelId: c.id }}>
            #{c.name}
          </Link>
        ))
      ) : (
        t(channels.isLoading ? "workbench.launchpad.loading" : "workbench.board.noChannels")
      )}
    </div>
  );
}

function Activity({ activity, who }: TaskPanelHost) {
  const { t } = useTranslation();
  if (activity.retry)
    return (
      <Button type="button" size="sm" onClick={activity.retry}>
        {t("workbench.fleet.refresh")}
      </Button>
    );
  if (!activity.rows.length)
    return <p>{t(activity.loading ? "workbench.launchpad.loading" : "workbench.board.noActivity")}</p>;
  return [...activity.rows]
    .sort((a, b) => Date.parse(b.createdAt) - Date.parse(a.createdAt))
    .slice(0, 5)
    .map((a) => (
      <p key={a.id} className="task-event">
        <b>{who(a.author)}</b>
        <span>{a.kind === "event" ? issueEventText(t, a) : a.text}</span>
        <time dateTime={a.createdAt}>{a.createdAt.slice(5, 10)}</time>
      </p>
    ));
}

function DeliverableList({ orgId, issue, who, subtasks }: TaskPanelHost) {
  const { t } = useTranslation();
  const children = subtasks();
  const files = issue.artifacts ?? [];
  const prs = issue.pullRequests ?? [];
  const dispatch = issue.channelDispatch;
  const changes = dispatch?.artifact?.files?.length;
  return (
    <div className="task-deliverables">
      {!files.length && !prs.length && !children.length && !dispatch && <p>{t("workbench.board.noDeliverables")}</p>}
      {dispatch && (
        <p className="task-delivery-status">
          {dispatch.revision && <b>v{dispatch.revision}</b>}
          {dispatch.pendingAdditions
            ? t("channelMessageTask.pendingAdditions")
            : t(`channelMessageTask.dispatch.${dispatch.state}`)}
          {!!changes && <small>{t("channelMessageTask.filesChanged", { count: changes })}</small>}
        </p>
      )}
      {files.length > 0 && (
        <>
          <b>
            {t("issues.tabs.files")} · {files.length}
          </b>
          {files.map((file) => (
            <p key={file.id}>
              <Icon name="document" size={14} />
              <span>{file.title}</span>
              <small>{who(file.createdBy)}</small>
            </p>
          ))}
        </>
      )}
      {prs.map((pr) => (
        <p key={pr.number}>
          <Icon name="pullRequest" size={14} />
          {pr.openedBy
            ? t("issues.prBy", { number: pr.number, name: who(pr.openedBy) })
            : t("issues.pr", { number: pr.number })}
        </p>
      ))}
      {children.length > 0 && (
        <>
          <b>{t("issues.subIssues", { count: children.length })}</b>
          {children.map((child) => (
            <Link key={child.id} to="/org/$orgId/issues/$number" params={{ orgId, number: String(child.number) }}>
              <span className="task-stage" data-stage={child.status}>
                <Icon name={STATUS_ICON[child.status]} size={14} />
                {t(`issues.status.${child.status}`)}
              </span>
              <span>
                #{child.number} {child.title}
              </span>
            </Link>
          ))}
        </>
      )}
      <Link
        className="task-delivery-open"
        to="/org/$orgId/issues/$number"
        params={{ orgId, number: String(issue.number) }}
      >
        {t("workbench.board.openTask")} <Icon name="arrowRight" size={14} />
      </Link>
    </div>
  );
}

// Only message-based tasks carry a dispatch on the detail endpoint. Keep drafts, histories,
// URLs and local paths out of the workspace, including while stale data is being refreshed.
function MessageDeliverables(host: TaskPanelHost) {
  const { t } = useTranslation();
  const { issue, orgId } = host;
  const detail = useIssue(orgId, issue.number);
  if (detail.isPending) return <p role="status">{t("workbench.launchpad.loading")}</p>;
  const item = detail.data;
  if (
    detail.isError ||
    !item ||
    item.id !== issue.id ||
    item.number !== issue.number ||
    item.source.type !== "message" ||
    issue.source.type !== "message" ||
    item.source.channelId !== issue.source.channelId ||
    item.source.messageId !== issue.source.messageId
  ) {
    return (
      <div className="task-links">
        <span role="alert">{t("workbench.board.loadError")}</span>
        <Button type="button" size="sm" onClick={() => void detail.refetch()}>
          {t("workbench.fleet.refresh")}
        </Button>
      </div>
    );
  }
  return <DeliverableList {...host} issue={item} />;
}

function Deliverables(host: TaskPanelHost) {
  return host.issue.source.type === "message" ? <MessageDeliverables {...host} /> : <DeliverableList {...host} />;
}

export const TASK_PANELS: Readonly<Record<PanelId, PanelPlugin>> = Object.freeze({
  brief: { Component: Brief },
  criteria: {
    Component: Criteria,
    summary: ({ issue }) => (issue.criteria.length ? `${checked(issue)} / ${issue.criteria.length}` : null),
  },
  discussion: { Component: Discussion },
  activity: { Component: Activity },
  people: { Component: People },
  channels: { Component: Channels },
  deliverables: { Component: Deliverables },
});

export function TaskPanels({ order, host }: { order: readonly PanelId[]; host: TaskPanelHost }) {
  const { t } = useTranslation();
  return order.map((id) => {
    const { Component, summary } = TASK_PANELS[id];
    const value = summary?.(host);
    return (
      <section className="task-panel" key={id} data-panel={id}>
        <h4>
          <Icon name={PANEL_ICONS[id]} size={16} />
          {t(`workbench.board.${id}`)}
          {value != null && <small>{value}</small>}
        </h4>
        <Component {...host} />
      </section>
    );
  });
}
