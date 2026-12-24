import type { Issue, IssueActivity } from "@vortoone/client";

// The wire format carries presentation only. Identities, destinations, data and
// executable capabilities always come from the host at render time.
export const PANELS = ["brief", "criteria", "discussion", "activity", "people", "channels"] as const;
export type PanelId = (typeof PANELS)[number];
export const SCOPES = ["mine", "team", "review"] as const;
export type Scope = (typeof SCOPES)[number];
export const VIEWS = ["split", "kanban", "agenda"] as const;
export type TaskView = (typeof VIEWS)[number];
export interface WorkspaceLayout {
  view?: TaskView;
  version: 1;
  title: string;
  scope: Scope;
  panels: PanelId[];
}

export const PRESETS: Record<Scope, PanelId[]> = {
  mine: ["brief", "criteria", "discussion", "activity"],
  team: ["brief", "people", "criteria", "discussion", "activity", "channels"],
  review: ["criteria", "brief", "activity", "discussion"],
};

export function parseLayout(text: string | null): WorkspaceLayout | null {
  if (!text || text.length > 2048) return null;
  try {
    const value = JSON.parse(text);
    if (
      !value ||
      value.version !== 1 ||
      Object.keys(value).some((key) => !["version", "title", "scope", "view", "panels"].includes(key)) ||
      (value.view !== undefined && !VIEWS.includes(value.view))
    )
      return null;
    const { title, scope, panels } = value;
    if (
      typeof title !== "string" ||
      !title.trim() ||
      title.length > 32 ||
      /[\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]/u.test(title) ||
      !SCOPES.includes(scope) ||
      !Array.isArray(panels) ||
      !panels.length ||
      panels.length > PANELS.length ||
      panels.some((id) => !PANELS.includes(id)) ||
      new Set(panels).size !== panels.length
    )
      return null;
    return { version: 1, title: title.trim(), scope, panels, ...(value.view ? { view: value.view } : {}) };
  } catch {
    return null;
  }
}

export function taskMatches(issue: Issue, scope: Scope, userId: string) {
  if (scope === "mine") return issue.assignee?.type === "person" && issue.assignee.id === userId;
  if (scope === "review") return issue.status === "in_review";
  return true;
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
