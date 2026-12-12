import type { ChannelRunProgress } from "../api/types";
import type { LiveRun } from "../realtime/streams";

const events = [
  "queuedAt", "dispatchedAt", "engineStartedAt", "firstOutputAt",
  "engineFinishedAt", "finishedAt", "repliedAt",
] as const;

const active = new Set(["queued", "preparing", "waiting", "running", "finishing", "blocked"]);
const terminal = new Set(["replied", "failed", "cancelled", "interrupted"]);

// Only show the server's public milestones. Never interpolate arbitrary message metadata.
export function channelProgress(value: unknown, finished = false): ChannelRunProgress | undefined {
  if (!value || typeof value !== "object" || !("phase" in value) || typeof value.phase !== "string" ||
      !(finished ? terminal : active).has(value.phase)) return;
  const result: ChannelRunProgress = { phase: value.phase as ChannelRunProgress["phase"] };
  for (const key of events) {
    const iso = (value as Record<string, unknown>)[key];
    if (typeof iso === "string" && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(iso) && Number.isFinite(Date.parse(iso))) {
      result[key] = new Date(iso).toISOString();
    }
  }
  return result;
}

export function milestones(progress: ChannelRunProgress) {
  const start = Date.parse(progress.queuedAt ?? "");
  return events.flatMap(key => {
    const at = progress[key];
    if (!at) return [];
    const elapsed = Date.parse(at) - start;
    const seconds = key !== "queuedAt" && elapsed >= 0 ? Math.round(elapsed / 100) / 10 : undefined;
    return [{ key, at, seconds }];
  });
}

export function progressPhase(progress: ChannelRunProgress) {
  return progress.phase === "running" && progress.engineStartedAt && !progress.firstOutputAt
    ? "waitingOutput" : progress.phase;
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
