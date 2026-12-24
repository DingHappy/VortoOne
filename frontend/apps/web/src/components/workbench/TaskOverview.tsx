import type { Issue } from "@vortoone/client";
import { isOpen, STATUSES, STATUS_ICON } from "@vortoone/client/lib/issues";
import { Icon, parseYmd, useNow, ymd } from "@vortoone/ui";
import { useTranslation } from "react-i18next";
import type { TaskViewHost } from "./TaskViews";

interface Props extends Pick<TaskViewHost, "issues" | "who" | "onOpen"> {
  view: "kanban" | "agenda";
}

// Due dates are local calendar days. Parsing them as UTC instants can shift a task to yesterday.
function dueDay(issue: Issue) {
  const date = parseYmd(issue.dueDate);
  return date && ymd(date) === issue.dueDate ? issue.dueDate : null;
}

function byDueDay(issues: readonly Issue[]) {
  const groups = new Map<string | null, Issue[]>();
  for (const issue of issues) {
    const day = dueDay(issue);
    const items = groups.get(day);
    if (items) items.push(issue);
    else groups.set(day, [issue]);
  }
  return [...groups].sort(([a], [b]) => (a === null ? 1 : b === null ? -1 : a.localeCompare(b)));
}

export function TaskOverview({ view, issues, who, onOpen }: Props) {
  const { t, i18n } = useTranslation();
  const today = ymd(new Date(useNow(60_000)));
  const agenda = view === "agenda";
  const dates = new Intl.DateTimeFormat(i18n.language, {
    month: "short",
    day: "numeric",
    year: "numeric",
    weekday: "short",
  });

  function stage(status: Issue["status"]) {
    return (
      <span className="task-stage" data-stage={status}>
        <Icon name={STATUS_ICON[status]} size={16} />
        {t(`issues.status.${status}`)}
      </span>
    );
  }

  function card(issue: Issue) {
    const date = dueDay(issue);
    const late = date && date < today && isOpen(issue);
    const criteria = issue.criteria;
    const owner = who(issue.assignee);
    return (
      <button type="button" className="task-overview-item" key={issue.id} onClick={() => onOpen(issue)}>
        <span className="task-overview-key">
          {agenda && stage(issue.status)}
          <span>#{issue.number}</span>
          {issue.project && <span className="task-overview-project">{issue.project.name}</span>}
          {(issue.priority === "high" || issue.priority === "urgent") && (
            <span data-priority={issue.priority}>
              <Icon name="flag" size={14} />
              {t(`issues.priority.${issue.priority}`)}
            </span>
          )}
        </span>
        <strong>{issue.title}</strong>
        <span className="task-overview-info">
          <span className="task-overview-owner" title={owner}>
            <Icon name={issue.assignee?.type === "agent" ? "agent" : "person"} size={14} />
            <span>{owner}</span>
          </span>
          {criteria.length > 0 && (
            <span title={t("workbench.board.criteria")}>
              <Icon name="check" size={14} />
              {criteria.filter((c) => c.done).length}/{criteria.length}
            </span>
          )}
          {late && <span className="task-overview-late">{t("workbench.overview.late")}</span>}
          {!agenda && date && (
            <time dateTime={date}>
              <Icon name="calendar" size={14} />
              {date === today
                ? t("workbench.overview.today")
                : date.slice(0, 4) === today.slice(0, 4)
                  ? date.slice(5)
                  : date}
            </time>
          )}
        </span>
      </button>
    );
  }

  return (
    <div className="task-overview" data-view={view}>
      {!issues.length ? (
        <p className="task-placeholder" role="status">
          {t("workbench.board.empty")}
        </p>
      ) : agenda ? (
        byDueDay(issues).map(([day, items]) => (
          <section key={day ?? "none"} data-day={day ?? "none"}>
            <h3>
              <Icon name="calendar" size={16} />
              {day === today && <span className="task-overview-today">{t("workbench.overview.today")}</span>}
              {day ? <time dateTime={day}>{dates.format(parseYmd(day)!)}</time> : t("workbench.overview.noDue")}
              <small>{items.length}</small>
            </h3>
            {items.map(card)}
          </section>
        ))
      ) : (
        STATUSES.map((status) => {
          const items = issues.filter((issue) => issue.status === status).sort((a, b) => a.boardRank - b.boardRank);
          return (
            <section key={status} data-column={status} data-empty={!items.length}>
              <h3>
                {stage(status)}
                <small>{items.length}</small>
              </h3>
              <div className="task-overview-cards">
                {items.length ? items.map(card) : <p>{t("workbench.overview.empty")}</p>}
              </div>
            </section>
          );
        })
      )}
    </div>
  );
}
