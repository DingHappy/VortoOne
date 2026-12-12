import type { DeliveryCard, Issue, Message } from "@vortoone/client";

export function openDeliveryLabel({ work, awaitingReview }: DeliveryCard) {
  if (work?.pendingAdditions) return "channelMessageTask.pendingAdditions";
  if (work && !work.current) return "channelMessageTask.replaced";
  if (work?.accepted) return "channelMessageTask.acceptedLocally";
  if (!awaitingReview) return "channelMessageTask.pendingPush";
  return work ? "channelMessageTask.pendingReview" : "channelMessageTask.linkingReview";
}

/** A card can outlive several revisions in the same topic. Never attach the latest
 * issue's controls to an older card, even for one render during a cache refresh. */
export function reviewableCard(card: DeliveryCard) {
  return card.state === "open" && !!card.awaitingReview && !!card.work?.current &&
    !card.work.pendingAdditions && !card.work.accepted && card.work.state === "in_review";
}

export function matchedReview(card: DeliveryCard, channelId: string, issue: Issue) {
  const { work } = card;
  const { source, channelDispatch: run } = issue;
  if (!work || !reviewableCard(card) || issue.id !== work.issueId || issue.number !== work.issueNumber ||
    source.type !== "message" || source.channelId !== channelId ||
    (source.threadId || source.messageId) !== card.threadId ||
    run?.channelDeliveryId !== card.id || run.revision !== work.revision || run.state !== "in_review") {
    return null;
  }
  return run;
}

/** Non-Codex project deliveries without a review task still follow the server's publish policy. */
export function publishableCard(card: DeliveryCard) {
  return card.canPublish && card.state === "open" && !card.awaitingReview &&
    (!card.work || (!card.work.pendingAdditions && card.work.current && card.work.accepted));
}

/** Existing channel messages append team_delivery.describe() to the agent's
 * own reply. Fold only its recognizable Codex suffix; never rewrite history. */
export function deliveryMessageText(message: Pick<Message, "author" | "meta" | "local">, body: string) {
  const card = message.meta?.specCard;
  if (message.local || message.author.type !== "agent" || !card || typeof card !== "object" ||
    !("kind" in card) || card.kind !== "delivery" || !("id" in card) || typeof card.id !== "string" || !card.id) {
    return body;
  }
  const at = body.lastIndexOf("\n\n【交付】分支 vorto/team-task-channel-");
  if (at <= 0) return body;
  const lines = body.slice(at + 2).split("\n");
  if (!/^【交付】分支 vorto\/team-task-channel-[0-9a-f]{32}-r\d+（.+ 仓库的本地分支，未推送、未合并）$/.test(lines[0]!) ||
    !/^副本起点 [0-9a-f]{12}$/.test(lines[1] ?? "") || !/^提交 (?:[0-9a-f]{40}|[0-9a-f]{64})$/.test(lines[2] ?? "")) {
    return body;
  }
  const files = lines[3]?.startsWith("接着上一件的分支 ") ? 4 : 3;
  if (!/^改动文件（\d+）：/.test(lines[files] ?? "") || !/^验证：(通过|没通过|没跑)/.test(lines[files + 1] ?? "") ||
    (lines.length > files + 2 && lines[files + 2] !== "验证输出（末尾）：")) return body;
  return body.slice(0, at);
}
