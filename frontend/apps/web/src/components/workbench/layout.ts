import type { Issue, IssueActivity } from "@vortoone/client";
import type { IconName } from "@vortoone/ui";
import manifest from "../../../../../../src/workflow/workbench_space/layout_plugins.json" with { type: "json" };

// Only the bundled manifest contributes IDs. Neither the server response nor a
// model message can register a component, a filter predicate, or a data source.
function ids<T extends object>(entries: T) {
  return Object.keys(entries) as (keyof T & string)[];
}
function icons<T extends Record<string, { icon: string }>>(entries: T) {
  return Object.fromEntries(ids(entries).map((id) => [id, entries[id]!.icon])) as Record<keyof T, IconName>;
}
export const PANELS = ids(manifest.panels);
export const SCOPES = ids(manifest.scopes);
export const VIEWS = ids(manifest.views);
export const FILTERS = ids(manifest.filters);
export const PANEL_ICONS = icons(manifest.panels);
export const VIEW_ICONS = icons(manifest.views);
export type PanelId = keyof typeof manifest.panels;
export type Scope = keyof typeof manifest.scopes;
export type TaskView = keyof typeof manifest.views;
export type FilterId = keyof typeof manifest.filters;

export interface WorkspaceLayout {
  view?: TaskView;
  filters?: FilterId[];
  version: 1;
  title: string;
  scope: Scope;
  panels: PanelId[];
}

export const PRESETS: Record<Scope, PanelId[]> = {
  mine: ["brief", "criteria", "discussion", "activity"],
  team: ["brief", "people", "criteria", "discussion", "activity", "channels"],
  review: ["criteria", "deliverables", "brief", "activity", "discussion"],
};

function validIds<T extends string>(items: unknown, available: T[]): items is T[] {
  return (
    Array.isArray(items) &&
    items.length <= available.length &&
    items.every((id) => available.includes(id)) &&
    new Set(items).size === items.length
  );
}

export function parseLayout(text: string | null): WorkspaceLayout | null {
  if (!text || text.length > 2048) return null;
  try {
    const value = JSON.parse(text);
    if (
      !value ||
      value.version !== 1 ||
      value.version !== manifest.version ||
      Object.keys(value).some((key) => !["version", "title", "scope", "view", "filters", "panels"].includes(key)) ||
      (value.view !== undefined && !VIEWS.includes(value.view))
    )
      return null;
    const { title, scope, panels, filters } = value;
    if (
      typeof title !== "string" ||
      !title.trim() ||
      title.length > 32 ||
      /[\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]/u.test(title) ||
      !SCOPES.includes(scope) ||
      !validIds(panels, PANELS) ||
      !panels.length ||
      (filters !== undefined && !validIds(filters, FILTERS)) ||
      (filters?.includes("overdue") && filters.includes("dueToday"))
    )
      return null;
    return {
      version: 1,
      title: title.trim(),
      scope,
      panels,
      ...(value.view ? { view: value.view } : {}),
      ...(filters?.length ? { filters } : {}),
    };
  } catch {
    return null;
  }
}

const scopes: Record<Scope, (issue: Issue, userId: string) => boolean> = {
  mine: (issue, userId) => issue.assignee?.type === "person" && issue.assignee.id === userId,
  review: (issue) => issue.status === "in_review",
  team: () => true,
};

const isActive = (issue: Issue) => issue.status !== "done" && issue.status !== "canceled";
const predicates: Record<FilterId, (issue: Issue, today: string) => boolean> = {
  openOnly: isActive,
  overdue: (issue, today) => isActive(issue) && !!issue.dueDate && issue.dueDate < today,
  dueToday: (issue, today) => issue.dueDate === today,
  highPriority: (issue) => issue.priority === "urgent" || issue.priority === "high",
  blocked: (issue) => !!issue.blocked,
};

export function matchesFilters(issue: Issue, filters: FilterId[] | undefined, today: string) {
  return !filters || filters.every((id) => predicates[id](issue, today));
}

export function taskMatches(issue: Issue, scope: Scope, userId: string) {
  return scopes[scope](issue, userId);
}

/** Home counts direct assignments, regardless of the saved layout's filters. */
export function openAssignments(issues: Issue[], userId: string) {
  return issues.filter((issue) => taskMatches(issue, "mine", userId) && isActive(issue)).length;
}

export function assignment(issue: Issue, activity: IssueActivity[]) {
  if (!issue.assignee) return null;
  const last = activity
    .filter((a) => a.event === "assigned" || a.event === "unassigned")
    .sort((a, b) => Date.parse(b.createdAt) - Date.parse(a.createdAt))[0];
  if (!last) return { author: issue.createdBy, createdAt: issue.createdAt };
  return last.textParams?.type === issue.assignee.type && last.textParams.id === issue.assignee.id ? last : null;
}

export function layoutKey(userId: string, orgId: string, surface: "team" | "personal") {
  return "agentes.workbench.layout." + JSON.stringify([userId, orgId, surface]);
}
