import type { ChannelBoardItem, ChannelProjectWork } from "../api/types";

type Running = ChannelProjectWork & { agentId: string };
type Pending = {
  issueNumber: number;
  title: string;
  phase: "review";
  revision: number;
  reviewHint?: ChannelBoardItem["reviewHint"];
  unlocatedRequirements?: number;
  assigneeName?: string;
};

// A rework run supersedes the last known delivery even before the board refreshes.
// Board reads are scoped to the viewer and channel. A root message is its own topic.
export function channelWorkRows(live: Running[], board: readonly ChannelBoardItem[], thread?: string) {
  const visible = new Map<number, Pending | Running>();
  for (const row of live) visible.set(row.issueNumber, row);
  for (const row of board) {
    if (row.kind !== "assignment" || row.state !== "in_review" || !row.deliveryRevision ||
        !row.issueNumber || visible.has(row.issueNumber)) continue;
    if (thread && (row.threadId || row.messageId) !== thread) continue;
    const count = row.unlocatedRequirements;
    visible.set(row.issueNumber, {
      issueNumber: row.issueNumber, title: row.title, phase: "review",
      revision: row.deliveryRevision, assigneeName: row.assigneeName,
      ...(row.reviewHint === "yours" && count && Number.isSafeInteger(count) && count > 0
        ? { unlocatedRequirements: count } : {}),
      ...(row.reviewHint === "yours" || row.reviewHint === "updating" || row.reviewHint === "changed"
        ? { reviewHint: row.reviewHint } : {}),
    });
  }
  return [...visible.values()];
}
