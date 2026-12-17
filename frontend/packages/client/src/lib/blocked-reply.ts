import type { AppNotification } from "../api/types";

function isNonBlankId(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

export function blockedReplyTarget(orgId: string, n: AppNotification) {
  if (n.kind !== "work_blocked" || n.waiting !== true || n.count !== 1 || n.doneAt) return undefined;
  if (n.actors.length !== 1 || n.source.allowResume !== true) return undefined;

  const [actor] = n.actors;
  if (actor?.type !== "agent") return undefined;

  const { channelId, threadId, issueId, messageId, issueNumber } = n.source;
  if (
    !isNonBlankId(orgId) ||
    !isNonBlankId(channelId) ||
    !isNonBlankId(threadId) ||
    !isNonBlankId(issueId) ||
    !isNonBlankId(messageId) ||
    !isNonBlankId(actor.id) ||
    !isNonBlankId(n.id)
  ) return undefined;
  if (typeof issueNumber !== "number" || !Number.isSafeInteger(issueNumber) || issueNumber <= 0) return undefined;

  return {
    orgId,
    channelId,
    threadId,
    issueId,
    messageId,
    agentId: actor.id,
    number: issueNumber,
    status: "blocked" as const,
    noticeId: n.id,
  };
}
