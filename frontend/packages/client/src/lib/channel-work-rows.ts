import type { ChannelBoardItem, ChannelProjectWork } from "../api/types";

type Running = ChannelProjectWork & { agentId: string };
type Writing = {
  issueNumber: number;
  title: string;
  phase: "queued" | "writing" | "updating" | "waiting" | "failed";
  assigneeName?: string;
};
type Pending = {
  issueNumber: number;
  title: string;
  phase: "review";
  revision: number;
  reviewHint?: ChannelBoardItem["reviewHint"];
  unlocatedRequirements?: number;
  reviewConcerns?: number;
  assigneeName?: string;
};

function validCount(count?: number) {
  return count && Number.isSafeInteger(count) && count > 0 ? count : 0;
}

export function reviewCount(row: Pick<ChannelBoardItem, "reviewHint" | "unlocatedRequirements" | "reviewConcerns" | "pendingAdditions">) {
  if (row.reviewHint !== "yours" || row.pendingAdditions) return 0;
  return validCount(validCount(row.unlocatedRequirements) + validCount(row.reviewConcerns));
}

function reportPhase(row: ChannelBoardItem): Writing["phase"] | undefined {
  if (!row.textDelivery) return;
  switch (row.state) {
    case "todo": return row.pendingAdditions ? "updating" : "queued";
    case "in_progress": return row.pendingAdditions ? "updating" : "writing";
    case "in_review": return row.pendingAdditions ? "updating" : undefined;
    case "paused": return "waiting";
    case "failed": return "failed";
  }
}

// A rework run supersedes the last known delivery even before the board refreshes.
// Board reads are scoped to the viewer and channel. A root message is its own topic.
export function channelWorkRows(live: Running[], board: readonly ChannelBoardItem[], thread?: string) {
  const visible = new Map<number, Pending | Running | Writing>();
  for (const row of live) visible.set(row.issueNumber, row);
  for (const row of board) {
    if (row.kind !== "assignment" || !row.issueNumber || visible.has(row.issueNumber)) continue;
    if (thread && (row.threadId || row.messageId) !== thread) continue;
    const phase = reportPhase(row);
    if (phase) {
      visible.set(row.issueNumber, { issueNumber: row.issueNumber, title: row.title, phase, assigneeName: row.assigneeName });
      continue;
    }
    if (row.state !== "in_review" || !row.deliveryRevision ||
        !Number.isSafeInteger(row.deliveryRevision) || row.deliveryRevision < 1) continue;
    const missing = validCount(row.unlocatedRequirements);
    const concerns = validCount(row.reviewConcerns);
    const showChecks = row.reviewHint === "yours" && !row.pendingAdditions;
    visible.set(row.issueNumber, {
      issueNumber: row.issueNumber, title: row.title, phase: "review",
      revision: row.deliveryRevision, assigneeName: row.assigneeName,
      ...(showChecks && missing ? { unlocatedRequirements: missing } : {}),
      ...(showChecks && concerns ? { reviewConcerns: concerns } : {}),
      ...(row.reviewHint === "yours" || row.reviewHint === "updating" || row.reviewHint === "changed"
        ? { reviewHint: row.reviewHint } : {}),
    });
  }
  return [...visible.values()];
}

// Text drafts have no public run. Refresh only their visible work until the next receipt.
export function channelWorkRefreshMs(board: readonly ChannelBoardItem[], thread?: string) {
  const rows = channelWorkRows([], board, thread);
  if (rows.some(row => row.phase === "queued" || row.phase === "writing" || row.phase === "updating")) return 3_000;
  return rows.some(row => row.phase === "review") ? 30_000 : false;
}
