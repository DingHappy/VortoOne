import assert from "node:assert/strict";
import test from "node:test";
import type { AppNotification, CodexOverviewWork, Issue } from "../packages/client/src/api/types";
import { channelWork, checkedBlockedReply, checkedWorkReply, currentChannelWork, followUpChoices, instructionText, prepareWorkReply, sameChannelWork, sameExecution, takeWorkReply } from "../apps/web/src/lib/codex-continuation";
import { readDraftBook, withDraft } from "../packages/client/src/lib/composer-drafts";
import { reviewReplyText } from "../apps/web/src/components/specs/delivery-review";

const agent = "alex";
const work: CodexOverviewWork = {
  id: "w", number: 4, status: "in_review", title: "Improve progress", assignee: { type: "agent", id: agent },
  channelId: "c", messageId: "m", threadId: "m",
};
const source = { type: "message", messageId: "m", channelId: "c" } as const;
const run = { state: "in_review", channelDeliveryId: "v2", authorAgentId: agent, taskId: "task", revision: 2, requirementReview: { revision: 2, deliveryMessageId: "receipt-2", items: [] }, reviewState: "pending", canAccept: true, canContinue: true } as const;
const issue = { ...work, source, channelDispatch: run } as Issue;

test("continue a local delivery at the original topic, even when the first message is its root", () => {
  assert.ok(sameChannelWork(work, issue, agent));
  assert.ok(sameChannelWork({ ...work, number: "4" }, issue, agent));
  assert.ok(sameChannelWork({ ...work, threadId: "t" }, { ...issue, source: { ...source, threadId: "t" } }, agent));
  assert.equal(channelWork(work, "other"), false);
  for (const status of ["done", "canceled", "failed", "todo"]) assert.equal(channelWork({ ...work, status }, agent), false);
  assert.equal(channelWork({ ...work, assignee: { type: "person", id: agent } }, agent), false);
  assert.equal(channelWork({ ...work, messageId: null }, agent), false);
  assert.equal(channelWork({ ...work, number: undefined }, agent), false);
});

test("reject a stale issue, private submission, changed review or unrelated assignment", () => {
  for (const change of [
    { id: "other" }, { number: 5 }, { status: "done" }, { assignee: null },
    { source: { ...source, channelId: "elsewhere" } }, { source: { ...source, messageId: "other" } },
    { source: { ...source, threadId: "other" } }, { channelDispatch: undefined },
  ]) assert.equal(sameChannelWork(work, { ...issue, ...change } as Issue, agent), false);
  for (const change of [
    { managedCodex: true }, { textDelivery: true }, { approvedSpec: {} }, { basisChanged: true },
    { reviewState: "accepted" }, { canAccept: false }, { canContinue: false }, { revision: undefined }, { pendingAdditions: true }, { peer: { state: "in_progress" } },
    { authorAgentId: "other" }, { channelDeliveryId: undefined }, { state: "in_progress" },
  ]) assert.equal(currentChannelWork({ ...issue, channelDispatch: { ...run, ...change } } as Issue, agent), undefined);
  const active = { ...issue, status: "in_progress", channelDispatch: { state: "in_progress", taskId: "task", projectWork: { phase: "checking", issueNumber: 4 } } } as Issue;
  assert.ok(sameChannelWork({ ...work, status: "in_progress" }, active, agent));
  assert.equal(sameChannelWork(work, active, agent), false);
});

test("a draft only offers matching assigned channel work and never guesses between numbers", () => {
  const other = { ...work, id: "w5", number: 5 };
  const privateTask = { ...work, id: "w6", number: 6 };
  const linked = { id: "s", title: "Direct", threadId: null, createdAt: null, updatedAt: null, work: privateTask, archived: false };
  const data = { agent: { id: agent, name: "Alex" }, sessions: [linked],
    works: [work, other, privateTask, { ...work, id: "w7", number: 7, assignee: null }] };
  assert.deepEqual(followUpChoices(data, "请修改说明"), [work, other]);
  assert.deepEqual(followUpChoices(data, "＃ 5 请修改说明"), [other]);
  for (const text of ["#6", "#7", "#999", "#4 和 #5"]) assert.deepEqual(followUpChoices(data, text), []);
  assert.equal(instructionText("@Alex #4 请继续修改说明", agent, 4), "请继续修改说明");
  assert.equal(instructionText("请检查 #4 的说明", agent, 4), "请检查 #4 的说明");
  assert.equal(instructionText("请只分析，先不要改动", agent, 4), "请只分析，先不要改动");
});

test("the navigation key can prepare one mention only, scoped to the owner and the original discussion", () => {
  const scope = { userId: "u", orgId: "o", channelId: "c", threadId: "m" };
  const target = { orgId: "o", channelId: "c", threadId: "m", issueId: "w", messageId: "m", status: "in_review",
    number: 4, agentId: agent, taskId: "task", revision: 2, deliveryId: "v2" };
  assert.ok(sameExecution(target, issue));
  assert.deepEqual(checkedWorkReply(target, issue), { replyTo: "receipt-2" });
  const ambiguous = { ...run, canContinue: false, continuationMessageId: "receipt-2" };
  assert.deepEqual(checkedWorkReply(target, { ...issue, channelDispatch: ambiguous }), { replyTo: "receipt-2" });
  assert.equal(checkedWorkReply(target, { ...issue, channelDispatch: {
    ...ambiguous, continuationMessageId: "receipt-other",
  } }), undefined);
  for (const requirementReview of [undefined, { revision: 2, items: [] },
    { revision: 1, items: [], deliveryMessageId: "stale-receipt" }]) {
    assert.equal(checkedWorkReply(target, { ...issue, channelDispatch: { ...run, requirementReview } }), undefined);
  }
  for (const change of [{ taskId: "replacement" }, { revision: 3 }, { channelDeliveryId: "v3" }, { canContinue: false }]) {
    assert.equal(sameExecution(target, { ...issue, channelDispatch: { ...run, ...change } }), false);
  }
  const active = { ...issue, status: "in_progress", channelDispatch: {
    state: "in_progress", taskId: "running", projectWork: { issueNumber: 4 },
  } } as Issue;
  assert.deepEqual(checkedWorkReply({ ...target, status: "in_progress", taskId: "running",
    revision: undefined, deliveryId: undefined }, active), {});
  const book = withDraft({}, "thread:m", "@alex 请修改", 1, undefined, undefined, undefined, target);
  assert.deepEqual(readDraftBook(JSON.stringify(book), 2)["thread:m"]?.workTarget, target);
  assert.deepEqual(readDraftBook(JSON.stringify({ "thread:elsewhere": book["thread:m"] }), 2), {});
  assert.deepEqual(withDraft(book, "thread:m", "", 3), {});
  prepareWorkReply("key", { userId: scope.userId, target });
  assert.equal(takeWorkReply("arbitrary", scope), undefined);
  for (const field of Object.keys(scope)) assert.equal(takeWorkReply("key", { ...scope, [field]: "other" }), undefined);
  const intent = takeWorkReply("key", scope);
  assert.equal(intent?.target.agentId, agent);
  assert.equal(takeWorkReply("key", scope), undefined);
  const composer = { draft: { text: "" }, attachments: 0, quoting: false };
  assert.equal(reviewReplyText(composer, agent, 2000), "@alex ");
  assert.equal(reviewReplyText({ ...composer, draft: { text: "private draft" } }, agent, 2000), null);
  assert.equal(reviewReplyText({ ...composer, attachments: 1 }, agent, 2000), null);
  assert.equal(reviewReplyText({ ...composer, quoting: true }, agent, 2000), null);
});

test("a changed review, stale version or blocked execution cannot start a continuation", () => {
  for (const reviewHint of ["updating", "changed"] as const) {
    assert.equal(channelWork({ ...work, review: { revision: 2, reviewHint } }, agent), false);
  }
  assert.equal(sameChannelWork({ ...work, review: { revision: 1, reviewHint: "yours" } }, issue, agent), false);
  assert.equal(sameChannelWork({ ...work, review: { revision: 2, reviewHint: "yours" } }, issue, agent), true);
  assert.equal(channelWork({ ...work, phase: "quota", status: "in_progress" }, agent), false);
});

test("only the current stop in the selected thread can receive a restored supplement", () => {
  const ref = { orgId: "workspace", issueId: "w", number: 4, channelId: "c", threadId: "m",
    messageId: "stopped", status: "blocked", agentId: "alex", noticeId: "notice" };
  const notice: AppNotification = {
    kind: "work_blocked", id: "notice", count: 1, waiting: true, actors: [{ type: "agent", id: "alex" }],
    source: { channelId: "c", threadId: "m", messageId: "stopped", issueId: "w", issueNumber: 4, allowResume: true },
    latest: {}, readAt: null, doneAt: null, createdAt: "", updatedAt: "", snoozedUntil: null,
  };
  const book = withDraft({}, "thread:m", "@alex 恢复 #4，按原范围修复", 1, undefined, undefined, undefined, ref);
  assert.deepEqual(readDraftBook(JSON.stringify(book), 2)["thread:m"]?.workTarget, ref);
  assert.deepEqual(checkedBlockedReply(ref, notice), { replyTo: "stopped" });
  for (const key of ["noticeId", "issueId", "messageId", "threadId", "channelId", "agentId"]) {
    assert.equal(checkedBlockedReply({ ...ref, [key]: "replaced" }, notice), undefined);
  }
  assert.equal(checkedBlockedReply({ ...ref, number: 5 }, notice), undefined);
  assert.equal(checkedBlockedReply(ref, { ...notice, doneAt: "now" }), undefined);
  for (const noticeId of [undefined, ""]) {
    const draft = { ...book["thread:m"], workTarget: { ...ref, noticeId } };
    assert.deepEqual(readDraftBook(JSON.stringify({ "thread:m": draft }), 2), {});
  }
});
