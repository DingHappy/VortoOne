import {
  CHANNEL_ACTIVITY_KINDS, CHANNEL_ACTIVITY_STATES, CHANNEL_BLOCKERS,
  type ChannelProjectWork, type ChannelRunActivity, type ChannelRunProgress,
} from "../api/types";
import type { LiveRun } from "../realtime/streams";

const events = [
  "queuedAt", "dispatchedAt", "engineStartedAt", "firstOutputAt",
  "engineFinishedAt", "finishedAt", "repliedAt",
] as const;

const active = new Set(["queued", "preparing", "waiting", "running", "finishing", "blocked"]);
const terminal = new Set(["replied", "failed", "cancelled", "interrupted"]);

function timestamp(value: unknown) {
  if (typeof value === "string" && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(value)
      && Number.isFinite(Date.parse(value))) return new Date(value).toISOString();
}

function recentActivities(rows: unknown[], progress: ChannelRunProgress): ChannelRunActivity[] {
  const start = progress.engineStartedAt ?? progress.dispatchedAt ?? progress.queuedAt;
  const end = progress.engineFinishedAt ?? progress.finishedAt ?? progress.repliedAt;
  const result: ChannelRunActivity[] = [];
  for (const raw of rows.slice(-5)) {
    if (!raw || typeof raw !== "object") continue;
    const row = raw as Record<string, unknown>;
    const kind = CHANNEL_ACTIVITY_KINDS.find(k => k === row.kind);
    const state = CHANNEL_ACTIVITY_STATES.find(s => s === row.state);
    const at = timestamp(row.at);
    if (!kind || !state || !at || (start && at < start) || (end && at > end)) continue;
    if (state === "active" && (end || progress.blocker || progress.phase !== "running")) continue;
    result.push({ kind, state, at });
  }
  return result.sort((a, b) => a.at.localeCompare(b.at));
}

// Only show the server's public milestones. Never interpolate arbitrary message metadata.
export function channelProgress(value: unknown, finished = false): ChannelRunProgress | undefined {
  if (!value || typeof value !== "object" || !("phase" in value) || typeof value.phase !== "string" ||
      !(finished ? terminal : active).has(value.phase)) return;
  const result: ChannelRunProgress = { phase: value.phase as ChannelRunProgress["phase"] };
  const data = value as Record<string, unknown>;
  for (const key of events) {
    const at = timestamp(data[key]);
    if (at) result[key] = at;
  }
  const blocker = CHANNEL_BLOCKERS.find(b => b === data.blocker);
  if (blocker) result.blocker = blocker;
  if (Array.isArray(data.activities)) {
    const recent = recentActivities(data.activities, result);
    if (recent.length) result.activities = recent;
  }
  return result;
}

export function milestones(progress: ChannelRunProgress) {
  const start = Date.parse(progress.queuedAt ?? "");
  // Keep ties in lifecycle order when the CLI event is also the first observed output.
  const rows: (
    | { key: (typeof events)[number]; at: string; activity?: undefined }
    | { key: string; at: string; activity: ChannelRunActivity }
  )[] = [];
  for (const key of events) {
    const at = progress[key];
    if (at) rows.push({ key, at });
    if (key === "firstOutputAt") progress.activities?.forEach((activity, i) => {
      rows.push({ key: "activity-" + i, activity, at: activity.at });
    });
  }
  return rows.sort((a, b) => Date.parse(a.at) - Date.parse(b.at)).map(row => {
    const elapsed = Date.parse(row.at) - start;
    const seconds = row.key !== "queuedAt" && elapsed >= 0 ? Math.round(elapsed / 100) / 10 : undefined;
    const label = row.activity ? activityLabel(row.activity) : `runProgress.${row.key}` as const;
    return { ...row, seconds, label };
  });
}

export function progressPhase(progress: ChannelRunProgress) {
  return progress.phase === "running" && progress.engineStartedAt && !progress.firstOutputAt
    ? "waitingOutput" : progress.phase;
}

export function activityLabel({ kind, state }: ChannelRunActivity) {
  return `runProgress.activity.${state}.${kind}` as const;
}

export function progressLabel(progress: ChannelRunProgress, phase?: ChannelProjectWork["phase"]) {
  if (progress.blocker) return `runProgress.blocker.${progress.blocker}` as const;
  if (progress.phase === "running" && (!phase || phase === "working" || phase === "edited")) {
    // An individual failed command does not mark the entire attempt as blocked.
    const latest = progress.activities?.at(-1);
    if (latest) return activityLabel(latest);
  }
  const specific = phase && (["edited", "checking", "waiting", "failed", "quota", "unchanged", "stopped", "unknown"].includes(phase)
    || (phase === "preparing" && progress.phase === "preparing"));
  return specific && progress.phase !== "blocked"
    ? `projectProgress.${phase}` as const : `runProgress.${progressPhase(progress)}` as const;
}

// The agent is already named beside the link. Keep any other mentions intact.
export function requestTitle(body?: string, handle?: string) {
  const title = body?.trim() ?? "";
  const first = /^@([a-zA-Z0-9_-]+)(?:[，,。:：\s]+|$)/.exec(title);
  return (first && first[1]?.toLowerCase() === handle?.toLowerCase()
    ? title.slice(first[0].length) : title).slice(0, 140);
}

// A saved reply must never keep counting. Missing timestamps are not inferred from other stages.
export function elapsedSeconds(progress: ChannelRunProgress, now: number) {
  const start = Date.parse(progress.queuedAt ?? "");
  const end = terminal.has(progress.phase) ? Date.parse(progress.repliedAt ?? "") : now;
  if (!Number.isFinite(end - start) || end < start) return;
  return Math.floor((end - start) / 1000);
}

export function progressRows(runs: readonly LiveRun[], channel: string, thread?: string) {
  return runs.filter(r => r.channelId === channel && (!thread || r.threadId === thread) &&
    r.runProgress && r.status !== "failed" && !r.provisional);
}
