import type { Actor, Issue } from "@vortoone/client";
import { STATUS_ICON } from "@vortoone/client/lib/issues";
import { Icon } from "@vortoone/ui";
import type { ComponentType, ReactNode } from "react";
import { useTranslation } from "react-i18next";
import type { Scope, TaskView } from "./layout";
import { TaskOverview } from "./TaskOverview";

// Views only receive the current result set. Navigation and detail contents belong to the host.
export interface TaskViewHost {
  readonly issues: readonly Issue[];
  readonly scope: Scope;
  readonly selectedId?: string;
  readonly who: (actor: Actor | null) => string;
  readonly onOpen: (issue: Issue) => void;
  readonly filters: ReactNode;
  readonly empty: ReactNode;
  readonly details: ReactNode;
  readonly showDetails: boolean;
}

interface ViewPlugin {
  readonly inlineDetails: boolean;
  readonly Component: ComponentType<TaskViewHost>;
}

function SplitView({ issues, scope, selectedId, who, onOpen, filters, empty, details, showDetails }: TaskViewHost) {
  const { t } = useTranslation();
  return (
    <div className="task-split" data-details={showDetails}>
      <div className="task-list">
        {filters}
        <div className="task-rows">
          {issues.map((issue) => (
            <button
              key={issue.id}
              type="button"
              className="task-row"
              aria-pressed={issue.id === selectedId}
              onClick={() => onOpen(issue)}
            >
              <span className="task-stage" data-stage={issue.status}>
                <Icon name={STATUS_ICON[issue.status]} size={16} />
              </span>
              <span>
                <strong>{issue.title}</strong>
                <small>
                  #{issue.number} · {scope === "mine" ? t(`issues.status.${issue.status}`) : who(issue.assignee)}
                  {issue.dueDate && <time dateTime={issue.dueDate}>{issue.dueDate.slice(5)}</time>}
                </small>
              </span>
            </button>
          ))}
          {!issues.length && empty}
        </div>
      </div>
      {details}
    </div>
  );
}

function overview(view: "kanban" | "agenda"): ViewPlugin {
  function OverviewView({ issues, who, onOpen, filters, empty, details, showDetails }: TaskViewHost) {
    return showDetails ? (
      <div className="task-split" data-details data-drill>
        {details}
      </div>
    ) : (
      <div className="task-overview-wrap">
        <div className="task-toolbar">{filters}</div>
        {issues.length ? <TaskOverview view={view} issues={issues} who={who} onOpen={onOpen} /> : empty}
      </div>
    );
  }
  return { inlineDetails: false, Component: OverviewView };
}

export const TASK_VIEWS: Readonly<Record<TaskView, ViewPlugin>> = Object.freeze({
  split: { inlineDetails: true, Component: SplitView },
  kanban: overview("kanban"),
  agenda: overview("agenda"),
});
