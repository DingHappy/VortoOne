import type { CodexAgentOverview, CodexOverviewWork } from "../api/types";

type Session = CodexAgentOverview["sessions"][number];

export type CodexFocusRow = { work: CodexOverviewWork; sessions: Session[] } | { session: Session };
export type CodexFocusGroup = "attention" | "active" | "recent" | "available";

function sessionGroup(session: Session) {
  const status = session.runtimeStatus;
  if (status === "waiting") return "attention";
  if (status === "running" || status === "stopping" || status === "reconciling" || (!status && session.running)) {
    return "active";
  }
  return null;
}

/**
 * The overview includes every work item the owner can open, including other agents' tasks.
 * Only an assignment or a non-archived session binding belongs in this agent's inbox.
 * Never match on a title, message text or issue number. An older server may omit assignee.
 */
export function codexFocus(data: Pick<CodexAgentOverview, "agent" | "works" | "sessions">) {
  const groups: Record<CodexFocusGroup, CodexFocusRow[]> = { attention: [], active: [], recent: [], available: [] };
  const buckets = new Map(data.works.map(work => [work.id, { work, sessions: [] as Session[] }]));
  const unlinked: Session[] = [];
  for (const session of data.sessions) {
    if (session.archived) continue;
    const bucket = session.work && buckets.get(session.work.id);
    if (bucket) {
      bucket.sessions.push(session);
      continue;
    }
    const group = sessionGroup(session);
    if (group) groups[group].push({ session });
    else unlinked.push(session);
  }
  const updated = (work: CodexOverviewWork) => Date.parse(work.updatedAt ?? "") || 0;
  const sorted = [...buckets.values()].sort((a, b) => updated(b.work) - updated(a.work));
  for (const row of sorted) {
    const { work, sessions } = row;
    const assigned = work.assignee ? work.assignee.type === "agent" && work.assignee.id === data.agent.id : sessions.length > 0;
    const waiting = sessions.some(session => sessionGroup(session) === "attention");
    const running = sessions.some(session => sessionGroup(session) === "active");
    if (waiting || (assigned && (work.status === "in_review" || work.status === "failed"))) groups.attention.push(row);
    else if (running || (assigned && work.status === "in_progress")) groups.active.push(row);
    else if (assigned && work.status === "done") groups.recent.push(row);
    else groups.available.push(row);
  }
  return { groups, unlinked };
}
