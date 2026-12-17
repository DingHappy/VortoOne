import { blockedReplyTarget } from "@vortoone/client/lib/blocked-reply";
import type { AppNotification, CodexAgentOverview, CodexOverviewWork, Issue } from "@vortoone/client";
import { needsAttention } from "@vortoone/client/lib/codex-focus";
import type { WorkTarget } from "@vortoone/client/lib/composer-drafts";
import { canRequestInThread } from "../components/specs/delivery-review";

type Scope = { userId: string; orgId: string; channelId: string; threadId: string };
type Reply = { userId: string; target: WorkTarget; instruction?: string; onPrepared?: () => void };

// An explicitly selected draft stays in this tab until its destination is ready.
// The URL and browser history never carry the text.
// A reload, back navigation or a second click cannot replay an already consumed intent.
let pending: (Reply & { key: string; until: number }) | undefined;

export function prepareWorkReply(key: string, reply: Reply) {
  pending = { ...reply, key, until: Date.now() + 60_000 };
}

export function takeWorkReply(key: string, scope: Scope) {
  const reply = pending;
  if (!reply || reply.key !== key || reply.userId !== scope.userId || reply.target.orgId !== scope.orgId ||
    reply.target.channelId !== scope.channelId || reply.target.threadId !== scope.threadId) return;
  pending = undefined;
  if (reply.until > Date.now()) return reply;
}

export function channelWork(work: CodexOverviewWork, agentId: string) {
  return !!work.channelId && !!work.messageId && /^[1-9]\d*$/.test(String(work.number)) &&
    work.assignee?.type === "agent" && work.assignee.id === agentId &&
    !needsAttention(work) && work.review?.reviewHint !== "updating" && work.review?.reviewHint !== "changed" &&
    (work.status === "in_review" || work.status === "in_progress");
}

/** Only an explicit choice can copy a draft. A number narrows choices, never authorizes sending. */
export function followUpChoices(data: CodexAgentOverview, draft: string) {
  const linked = new Set(data.sessions.filter(s => !s.archived).map(s => s.work?.id));
  const numbers = new Set(Array.from(draft.matchAll(/[#＃]\s*(\d+)/g), m => m[1]));
  return data.works.filter(work => !linked.has(work.id) && channelWork(work, data.agent.id) &&
    (!numbers.size || (numbers.size === 1 && numbers.has(String(work.number)))));
}

export function instructionText(text: string, handle: string, number: number) {
  const trimmed = text.trim();
  const mention = trimmed.match(/^@([a-zA-Z0-9_-]+)[\s,:，：]+/);
  const body = mention?.[1]?.toLowerCase() === handle.toLowerCase() ? trimmed.slice(mention[0].length) : trimmed;
  const prefix = body.match(/^[#＃]\s*(\d+)[\s,:，：]+/);
  return prefix?.[1] === String(number) ? body.slice(prefix[0].length) : body;
}

export function currentChannelWork(issue: Issue, agentId: string): CodexOverviewWork | undefined {
  const run = issue.channelDispatch;
  if (issue.source.type !== "message" || !run || run.state !== issue.status ||
    run.managedCodex || run.textDelivery || run.basisChanged || run.pendingAdditions ||
    run.approvedSpec || run.reviewState === "accepted" || (run.authorAgentId && run.authorAgentId !== agentId) ||
    (run.peer && !["done", "failed", "canceled"].includes(run.peer.state))) return;
  if (!run.taskId) return;
  if (run.state === "in_review") {
    const review = run.requirementReview;
    if (!canRequestInThread(run) || !review?.deliveryMessageId || review.revision !== run.revision) return;
    if (run.continuationMessageId !== undefined
      ? run.continuationMessageId !== review.deliveryMessageId : !run.canContinue) return;
  } else if (run.projectWork?.issueNumber !== issue.number) return;
  const { id, number, title, status, assignee } = issue;
  const work = { id, number, title, status, assignee, ...issue.source };
  return channelWork(work, agentId) ? work : undefined;
}

/** Recheck at send time too. A draft can stay open while another surface accepts or replaces a delivery. */
export function sameExecution(target: WorkTarget, issue: Issue) {
  if (target.status === "blocked" || !target.taskId) return false;
  const run = issue.channelDispatch;
  const fresh = currentChannelWork(issue, target.agentId);
  return !!fresh && fresh.id === target.issueId && fresh.number === target.number && fresh.status === target.status &&
    fresh.channelId === target.channelId && fresh.messageId === target.messageId &&
    (fresh.threadId || fresh.messageId) === target.threadId && !!run && run.taskId === target.taskId &&
    run.revision === target.revision && run.channelDeliveryId === target.deliveryId;
}

/** Carry only the public receipt from the freshly validated revision. An in-flight
 * addition stays a plain thread message so the active run can collect it. */
export function checkedWorkReply(target: WorkTarget, issue: Issue): { replyTo?: string } | undefined {
  if (!sameExecution(target, issue)) return;
  if (target.status === "in_progress") return {};
  const receipt = issue.channelDispatch?.requirementReview?.deliveryMessageId;
  if (receipt) return { replyTo: receipt };
}

export function sameChannelWork(work: CodexOverviewWork, issue: Issue, agentId: string) {
  const fresh = currentChannelWork(issue, agentId);
  return !!fresh && channelWork(work, agentId) && work.id === fresh.id && Number(work.number) === fresh.number &&
    (!work.review || work.review.revision === issue.channelDispatch?.revision) &&
    work.status === fresh.status && work.channelId === fresh.channelId && work.messageId === fresh.messageId &&
    (work.threadId || work.messageId) === (fresh.threadId || fresh.messageId);
}

/** A locally restored draft never authorizes a replacement receipt, agent, or attempt. */
export function checkedBlockedReply(target: WorkTarget, notice: AppNotification) {
  const live = blockedReplyTarget(target.orgId, notice);
  if (live && target.status === "blocked" && live.noticeId === target.noticeId &&
    live.issueId === target.issueId && live.number === target.number && live.agentId === target.agentId &&
    live.channelId === target.channelId && live.threadId === target.threadId && live.messageId === target.messageId) {
    return { replyTo: live.messageId };
  }
}
