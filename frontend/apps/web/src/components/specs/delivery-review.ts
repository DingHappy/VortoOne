import type { ChannelMessageTaskDispatch, ChannelRequirement, DeliveryCard, Issue, Message } from "@vortoone/client";
import type { ComposerDraftValue } from "@vortoone/client/lib/composer-drafts";

/** The server redacts private content. Keep stale drafts out of another member's view as well. */
export function canReadTextDraft(author: Issue["createdBy"], userId: string, owner: boolean) {
  return owner || (author.type === "person" && author.id === userId);
}

/** A review compares this draft with the request that led to it. Never substitute an older note. */
export function reportReviewFeedback(run: ChannelMessageTaskDispatch, canReadDraft: boolean) {
  const { revision } = run;
  if (!canReadDraft || !run.textDelivery || run.state !== "in_review" || run.pendingAdditions ||
      !revision || revision < 2) return;
  return run.history?.find(item => item.revision === revision - 1)?.requestedChanges?.trim() || undefined;
}

/** Keep private figures on the exact draft under review, including during cache refreshes. */
export function reviewReport(run: ChannelMessageTaskDispatch, canReadDraft: boolean) {
  const review = run.reportReview;
  if (!canReadDraft || !run.textDelivery || !run.taskId || !run.result || run.state !== "in_review" ||
      (run.reviewState && run.reviewState !== "pending") || run.pendingAdditions || run.basisChanged ||
      !run.revision || run.revision < 1 || !Number.isSafeInteger(run.revision) ||
      review?.revision !== run.revision || !review.items.length || !review.sourceMessageId) return;
  return review;
}

/** Only fixed, localized prompts go into the editable note. Source labels are untrusted data. */
export function reportChangePrompt(run: ChannelMessageTaskDispatch, canReadDraft: boolean) {
  if (!run.canRequestChanges) return;
  const review = reviewReport(run, canReadDraft);
  if (!review) return;
  const total = review.items.some(item => item.kind === "total");
  const categories = review.items.some(item => item.kind === "category");
  if (total && categories) return "channelMessageTask.checkFigures";
  if (total) return "channelMessageTask.checkTotal";
  if (categories) return "channelMessageTask.checkCategories";
}

/** Never override a server refusal, including when cached action flags disagree. */
export function canAcceptReview(review: Pick<ChannelMessageTaskDispatch, "canAccept" | "verificationBlocker">) {
  return !!review.canAccept && !review.verificationBlocker;
}

/** Requesting a revision only prepares a reply to the current delivery. */
export function canRequestInThread(run: ChannelMessageTaskDispatch) {
  return !!run.channelDeliveryId && !!run.taskId && !!run.revision && run.state === "in_review" &&
    run.reviewState === "pending" && !run.pendingAdditions && !run.basisChanged &&
    !!(run.canAccept || run.verificationBlocker);
}

/** Only show references attached to this review. A missing location calls for a human check. */
export function reviewRequirements(run: ChannelMessageTaskDispatch) {
  const review = run.requirementReview;
  if (!canRequestInThread(run) || !review || review.revision !== run.revision) return null;
  const count = review.unavailableCount ?? 0;
  const unavailableCount = Number.isSafeInteger(count) && count > 0 ? count : 0;
  if (!review.items.length && !unavailableCount) return null;
  const unconfirmed = review.items.filter(item => item.evidence && item.concern === "unconfirmed");
  return {
    unlocated: review.items.filter(item => !item.evidence),
    ...(unconfirmed.length ? { unconfirmed } : {}),
    located: review.items.filter(item => item.evidence && !item.concern),
    ...(unavailableCount ? { unavailableCount } : {}),
    ...(review.deliveryMessageId ? { deliveryMessageId: review.deliveryMessageId } : {}),
  };
}

/** Only propose a draft when each numbered request can be quoted verbatim on one line. */
export function requestChangesDraft(intro: string, items: ChannelRequirement[]) {
  const missing = items.filter(item => !item.evidence || item.concern === "unconfirmed");
  if (!missing.length || missing.length > 12 ||
      new Set(items.map(item => item.request)).size !== items.length ||
      missing.some(({ request }) => !request || request !== request.trim() ||
        /[@\u0000-\u001f\u007f-\u009f\u2028\u2029]/.test(request))) return;
  const text = [intro, ...missing.map(({ request }, i) => `${i + 1}. ${request}`)].join("\n");
  // Leave room in the worker's 4,000-character assignment for its handle and instructions.
  return text.length <= 3500 ? text : undefined;
}

/** Guard both the message text and the reply target. Never reuse another draft for a review. */
export function reviewReplyText(
  composer: { draft: ComposerDraftValue; attachments: number; quoting: boolean },
  handle: string, limit: number, suggestion?: string,
) {
  const { draft, attachments, quoting } = composer;
  if (draft.text || draft.missionReply || draft.personRequest || quoting || attachments) return null;
  const mention = `@${handle} `;
  if (mention.length > limit) return null;
  return suggestion && (mention.length + suggestion.length <= limit) ? mention + suggestion : mention;
}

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
