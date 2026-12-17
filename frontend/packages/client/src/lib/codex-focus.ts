import type { CodexAgentOverview, CodexOverviewWork } from "../api/types";

type Session = CodexAgentOverview["sessions"][number];

export type CodexFocusRow = { work: CodexOverviewWork; sessions: Session[] } | { session: Session };
export type CodexFocusGroup = "attention" | "active" | "recent" | "available";

export function focusTitle(title: string): string {
  // Require whitespace or the end of the title after ASCII sentence punctuation to keep dots in filenames.
  const [summary = ""] = title.split(/[\r\n\u2028\u2029。！？]|[.!?]+(?=\s|$)/, 1);
  const subject = summary.trim() || title.trim();
  const codePoints = Array.from(subject);
  return codePoints.length > 56 ? `${codePoints.slice(0, 55).join("")}…` : subject;
}

/** Only identify the work attached to the exact topic root. This is a display hint, never a continuation. */
export function topicRoots(works: CodexOverviewWork[]) {
  const roots = new Map<string, CodexOverviewWork | null>();
  for (const work of works) {
    if (!work.channelId || !work.messageId || !work.number || (work.threadId && work.threadId !== work.messageId)) continue;
    const key = JSON.stringify([work.channelId, work.messageId]);
    roots.set(key, roots.has(key) ? null : work);
  }
  return (work: CodexOverviewWork) => {
    if (!work.threadId || work.threadId === work.messageId) return;
    return roots.get(JSON.stringify([work.channelId, work.threadId])) ?? undefined;
  };
}

export function needsAttention(work: CodexOverviewWork) {
  if (work.status === "done" || work.status === "canceled") return false;
  return work.status === "failed" || work.status === "paused" ||
    ["waiting", "unknown", "unchanged", "stopped", "quota", "failed", "verification", "dependencies", "not_run"]
      .includes(work.phase ?? "");
}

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
    if (waiting || (assigned && (needsAttention(work) || work.status === "in_review"))) groups.attention.push(row);
    else if (running || (assigned && (work.status === "in_progress" || work.phase === "queued"))) groups.active.push(row);
    else if (assigned && work.status === "done") groups.recent.push(row);
    else groups.available.push(row);
  }
  // A question or execution problem needs a response before routine delivery checks.
  const urgent = (row: CodexFocusRow) => "session" in row || needsAttention(row.work) ||
    row.sessions.some(s => s.runtimeStatus === "waiting");
  groups.attention.sort((a, b) => Number(urgent(b)) - Number(urgent(a)));
  return { groups, unlinked };
}
