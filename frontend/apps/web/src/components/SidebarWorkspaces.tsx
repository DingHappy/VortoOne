import type { IconName } from "@vortoone/ui";
import { Icon } from "@vortoone/ui";
import { Link, useRouterState } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { LocalCodexRow } from "./LocalCodexRow";
import { useOrg } from "./org-context";

type Workspace = "home" | "issues" | "calendar" | "routines" | "wiki";

/**
 * Each workspace's page, icon and name, and the pages reached from it that keep its row lit: what waits on you from
 * the overview (decisions 3, 6), Topics from the work board's header (decision 5), Drive in the Knowledge base
 * (decision 7). Calendar and Routines stay standalone top-level entries.
 */
const WORKSPACES = {
  home: { to: "/org/$orgId/home", icon: "home", name: "shell.home", also: ["waiting", "approvals", "proposals"] },
  issues: { to: "/org/$orgId/team", icon: "grid", name: "home.summary.board", also: ["issues", "threads"] },
  calendar: { to: "/org/$orgId/calendar", icon: "calendar", name: "shell.calendar", also: [] },
  routines: { to: "/org/$orgId/routines", icon: "routines", name: "shell.routines", also: [] },
  wiki: { to: "/org/$orgId/wiki", icon: "book", name: "shell.knowledge", also: ["drive"] },
} as const satisfies Record<Workspace, { to: string; icon: IconName; name: string; also: readonly string[] }>;

/**
 * The top-level workspaces (UI 2.0): Overview, Work board, Calendar, Routines, Local Codex and Knowledge, in this order
 * in every workspace, personal ones too; none can be hidden or moved. Local Codex shows only where it works (the owner,
 * in the desktop app on this Mac). `badges`: a row's count (what waits on you, a task's mention of you). `lead`: a row
 * before them (a personal workspace's Go to…).
 */
export function SidebarWorkspaces({
  rail,
  localCodex,
  unreadTasks,
  badges,
  lead,
}: {
  rail: boolean;
  localCodex: boolean;
  unreadTasks: boolean;
  badges: Partial<Record<Workspace, ReactNode>>;
  lead?: ReactNode;
}) {
  const { t } = useTranslation();
  const { org } = useOrg();
  // The page after the workspace's id: `/org/<id>/<page>/…`.
  const page = useRouterState({ select: (s) => s.location.pathname.split("/")[3] ?? "" });
  const row = (id: Workspace) => {
    const w = WORKSPACES[id];
    const name = t(w.name);
    return (
      <Link
        key={id}
        to={w.to}
        search={id === "issues" ? { workspace: true } : undefined}
        params={{ orgId: org.id }}
        className="sidebar__item"
        // The name is on the row: only the rail, which hides it, says it on hover.
        title={rail ? name : undefined}
        data-unread={id === "issues" && unreadTasks}
        inactiveProps={(w.also as readonly string[]).includes(page) ? { "data-status": "active" } : undefined}
      >
        <Icon name={w.icon} />
        <span className="sidebar__item-label">{name}</span>
        {badges[id]}
      </Link>
    );
  };
  return (
    <div className="sidebar__group sidebar__tools">
      {lead}
      {row("home")}
      {row("issues")}
      {row("calendar")}
      {row("routines")}
      {localCodex && <LocalCodexRow />}
      {row("wiki")}
    </div>
  );
}
