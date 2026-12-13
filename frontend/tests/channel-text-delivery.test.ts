import assert from "node:assert/strict";
import test from "node:test";
import { MutationObserver, QueryClient } from "@tanstack/react-query";
import { canAcceptReview, canReadTextDraft, reportChangePrompt, reportReviewFeedback, reviewReport } from "../apps/web/src/components/specs/delivery-review";
import type { ApiClient } from "../packages/client/src/api/client";
import { keys } from "../packages/client/src/api/keys";
import { cacheMessage, postMessageMutation } from "../packages/client/src/api/queries";
import type { ChannelBoardItem, Message } from "../packages/client/src/api/types";
import { channelWorkRefreshMs, channelWorkRows } from "../packages/client/src/lib/channel-work-rows";
import {
  applyChannelEvent, emptyStreams, expectReply, reconcileRuns, retargetProvisional, runsInChannel, settleChannelReply, settleTopicReplies,
} from "../packages/client/src/realtime/streams";

const draft = {
  id: "report", kind: "assignment", title: "Weekly report", issueNumber: 8,
  updatedAt: "2026-12-12", state: "in_progress", messageId: "request", assigneeName: "Mia",
  textDelivery: true, resultPreview: "private text",
} satisfies ChannelBoardItem;

test("one scoped status follows the report through additions and review without a preview or elapsed time", () => {
  const pending = { ...draft, pendingAdditions: true };
  const review = { ...draft, state: "in_review" as const, deliveryRevision: 2, reviewHint: "yours" as const };
  const base = { issueNumber: 8, title: draft.title, assigneeName: "Mia" };
  assert.deepEqual(channelWorkRows([], [draft, draft], "request"), [{ ...base, phase: "writing" }]);
  assert.deepEqual(channelWorkRows([], [pending]), [{ ...base, phase: "updating" }]);
  assert.deepEqual(channelWorkRows([], [review]), [{ ...base, phase: "review", revision: 2, reviewHint: "yours" }]);
  assert.deepEqual(channelWorkRows([], [{ ...review, pendingAdditions: true }]), [{ ...base, phase: "updating" }]);
  assert.deepEqual(channelWorkRows([], [{ ...draft, threadId: "topic" }], "request"), []);
  assert.deepEqual(channelWorkRows([], [{ ...draft, threadId: "topic" }], "topic"), [{ ...base, phase: "writing" }]);
  assert.deepEqual(channelWorkRows([], [{ ...review, state: "done" }]), []);
  assert.deepEqual(channelWorkRows([], [{ ...review, deliveryRevision: -1 }]), []);
  assert.deepEqual(channelWorkRows([], [{ ...draft, kind: "run" }]), []);
  assert.equal(channelWorkRefreshMs([draft]), 3000);
  assert.equal(channelWorkRefreshMs([pending]), 3000);
  assert.equal(channelWorkRefreshMs([draft], "other"), false);
  assert.equal(channelWorkRefreshMs([review]), 30000);
  assert.equal(channelWorkRefreshMs([]), false);
  for (const state of ["done", "canceled", "paused", "failed"] as const)
    assert.equal(channelWorkRefreshMs([{ ...draft, state }]), false);
});

test("the owner and initiating person can read draft versions, other channel members cannot", () => {
  const author = { type: "person", id: "author" } as const;
  assert.equal(canReadTextDraft(author, "owner", true), true);
  assert.equal(canReadTextDraft(author, "author", false), true);
  assert.equal(canReadTextDraft(author, "member", false), false);
  assert.equal(canReadTextDraft({ type: "agent", id: "author" }, "author", false), false);
});

test("a private review shows only the request for this revision above the draft", () => {
  const history = [
    { revision: 1, result: "older", requestedChanges: "not current" },
    { revision: 2, result: "private", requestedChanges: "  Add the return rate  " },
  ];
  const run = { textDelivery: true, state: "in_review", revision: 3, history } as const;
  assert.equal(reportReviewFeedback(run, true), "Add the return rate");
  assert.equal(reportReviewFeedback(run, false), undefined);
  assert.equal(reportReviewFeedback({ ...run, history: history.slice(0, 1) }, true), undefined);
  assert.equal(reportReviewFeedback({ ...run, state: "done" }, true), undefined);
  assert.equal(reportReviewFeedback({ ...run, pendingAdditions: true }, true), undefined);
  assert.equal(reportReviewFeedback({ ...run, textDelivery: undefined }, true), undefined);
});

test("only the current private review can show source figures, and only its requester can prepare changes", () => {
  const total = { kind: "total" as const, label: "Total", expected: 12, actual: 99 };
  const category = { kind: "category" as const, label: "@other [text](https://example.org)", expected: 3, actual: null };
  const reportReview = { revision: 2, sourceMessageId: "original", sourceThreadId: "thread", items: [total, category] };
  const run = { textDelivery: true as const, state: "in_review" as const, revision: 2, taskId: "report",
    canAccept: true, canRequestChanges: true, result: "99", reportReview };
  assert.equal(reviewReport(run, true), reportReview);
  assert.equal(canAcceptReview(run), true);
  assert.equal(reportChangePrompt(run, true), "channelMessageTask.checkFigures");
  assert.equal(reportChangePrompt({ ...run, canRequestChanges: false }, true), undefined);
  assert.equal(reportChangePrompt({ ...run, reportReview: { ...reportReview, items: [total] } }, true),
    "channelMessageTask.checkTotal");
  const categories = { ...reportReview, sourceThreadId: undefined, items: [category, { ...category, actual: 0 }] };
  const other = { ...run, reportReview: categories };
  assert.equal(reportChangePrompt(other, true), "channelMessageTask.checkCategories");
  assert.equal(reviewReport(other, true)?.items[0]?.actual, null);
  assert.equal(reviewReport(other, true)?.items[1]?.actual, 0);
  assert.equal(reviewReport(run, false), undefined);
  assert.equal(reportChangePrompt(run, false), undefined);
  for (const change of [
    { textDelivery: undefined }, { result: undefined }, { taskId: undefined }, { revision: 3 },
    { reviewState: "accepted" as const }, { state: "done" as const }, { pendingAdditions: true },
    { basisChanged: true }, { reportReview: undefined }, { reportReview: { ...reportReview, items: [] } },
    { reportReview: { ...reportReview, sourceMessageId: "" } },
  ]) {
    assert.equal(reviewReport({ ...run, ...change }, true), undefined);
    assert.equal(reportChangePrompt({ ...run, ...change }, true), undefined);
  }
});

const channelId = "ch_work";
const receipt = {
  id: "receipt", channelId, threadId: "topic", author: { type: "agent", id: "mia" },
  meta: { replyTo: "add" }, body: "Received", mentionedAgentIds: [], agentRunId: null, createdAt: draft.updatedAt,
} satisfies Message;

test("a private reply acknowledges only the matching channel, agent and message, even after a cached read", () => {
  const trigger = { channelId, threadId: "topic", messageId: "local", agentId: "mia" };
  const local = expectReply(expectReply(emptyStreams, trigger), { ...trigger, agentId: "alex" });
  const waiting = retargetProvisional(local, "local", "add");
  assert.equal(settleChannelReply(waiting, { ...receipt, channelId: "ch_other" }), waiting);
  assert.equal(settleChannelReply(waiting, { ...receipt, meta: { replyTo: "older" } }), waiting);
  assert.equal(settleChannelReply(waiting, { ...receipt, author: { type: "person", id: "mia" } }), waiting);
  const cached = settleChannelReply(waiting, receipt);
  assert.deepEqual(runsInChannel(cached, channelId).map(run => run.agentId), ["alex"]);
  const pushed = applyChannelEvent(waiting, {
    type: "message.created", channelId, messageId: receipt.id,
    message: { ...receipt, meta: { replyTo: { messageId: "add", excerpt: "Add a summary" } } },
  });
  assert.deepEqual(pushed, cached);
  const live = reconcileRuns(emptyStreams, channelId, [{
    agentId: "mia", runId: "run", threadId: "topic", status: "running", triggerMessageId: "add",
  }], 1);
  assert.equal(settleChannelReply(live, receipt), live);
});

test("a topic preview retires a guessed root response without opening it or touching a newer addition", () => {
  const topic = { channelId, id: "request", latestAgentReply: { authorId: "mia", text: "Received", truncated: false } };
  const root = { channelId, threadId: topic.id, agentId: "mia" };
  const waiting = retargetProvisional(expectReply(emptyStreams, { ...root, threadId: "local" }), "local", topic.id);
  const newer = expectReply(emptyStreams, { ...root, messageId: "more" });
  assert.equal(settleTopicReplies(newer, [topic]), newer);
  assert.equal(settleTopicReplies(waiting, [{ ...topic, channelId: "ch_elsewhere" }]), waiting);
  assert.deepEqual(settleTopicReplies(waiting, [topic]), emptyStreams);
});

test("an ordinary @mention refreshes only the sender's board and source list, and receipts refresh the viewer's board", async () => {
  const org = "team";
  const me = { id: "owner" };
  const qc = new QueryClient();
  qc.setQueryData(keys.me, { user: me });
  const board = keys.channelBoard(org, channelId, me.id);
  const other = keys.channelBoard(org, channelId, "another");
  const list = keys.messages(org, channelId);
  const topics = keys.channelThreads(org, channelId, "all");
  for (const key of [board, other, list, topics]) qc.setQueryData(key, []);
  const input = { clientId: "report-test", body: "@mia Write this week's report" };
  const api = { chat: { post: async (_org: string, _channelId: string, body: unknown) => {
    assert.deepEqual(body, input);
    return { ...input, id: "request", channelId, author: { type: "person", id: me.id },
      threadId: null, agentRunId: null, mentionedAgentIds: [], createdAt: draft.updatedAt };
  } } } as unknown as ApiClient;
  const send = new MutationObserver(qc, postMessageMutation(api, qc, org, channelId, { me }));
  try {
    await send.mutate(input);
    assert.equal(qc.getQueryState(board)?.isInvalidated, true);
    assert.equal(qc.getQueryState(list)?.isInvalidated, true);
    assert.equal(qc.getQueryState(topics)?.isInvalidated, true);
    qc.setQueryData(board, []);
    cacheMessage(qc, org, receipt);
    assert.equal(qc.getQueryState(board)?.isInvalidated, true);
    assert.equal(qc.getQueryState(other)?.isInvalidated, false);
  } finally {
    send.reset();
    qc.clear();
  }
});
