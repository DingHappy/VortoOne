import assert from "node:assert/strict";
import test from "node:test";
import type { Message, MessageReceipts } from "../packages/client/src/api/types";
import { blockRowByRun, nextSlots, rowShows } from "../apps/web/src/chat/run-slots";
import {
  applyChannelEvent, emptyStreams, expectReply, inMainTimeline, reconcileRuns,
} from "../packages/client/src/realtime/streams";
import {
  applyReceiptEvent, receiptTicks, receiptView, seedReceipt,
} from "../packages/client/src/realtime/receipts";

const run = {
  channelId: "private", threadId: "question", triggerMessageId: "question", agentId: "assistant",
  runId: "turn-1", status: "running",
} as const;
const first = { seq: 1, text: "这里" };
const second = { seq: 2, text: "这里有七件事" };
const frame = { ...run, type: "agent.delta", assistantPreview: true, ...second } as const;
const answer: Message = {
  id: "answer", channelId: run.channelId, threadId: null, author: { type: "agent", id: run.agentId },
  mentionedAgentIds: [], body: "这里有七件事需要你复核。", agentRunId: run.runId, createdAt: "2026-01-01T00:00:02Z",
};

test("a real assistant run replaces the guess in the flat DM, channel threads remain separate", () => {
  const ids = new Set(["question"]);
  const pending = expectReply(emptyStreams, run);
  const active = applyChannelEvent(pending, { ...run, type: "agent.run" });
  assert.deepEqual(Object.keys(active.runs), [run.runId]);
  const actual = active.runs[run.runId]!;
  assert.equal(inMainTimeline(actual, ids), false);
  assert.equal(inMainTimeline(actual, ids, true), true);
  assert.equal(inMainTimeline(actual, new Set(), true), true);
  assert.equal(rowShows(actual, Date.now()), false);
  const untagged = applyChannelEvent(active, { ...frame, assistantPreview: undefined, text: "internal" });
  assert.equal(untagged.runs[run.runId]?.replyPreview, undefined);
  const streaming = applyChannelEvent(untagged, frame);
  assert.equal(rowShows(streaming.runs[run.runId]!, Date.now()), true);
  assert.deepEqual(streaming.runs[run.runId]?.replyPreview, second);
  const slots = nextSlots([], Object.values(streaming.runs), { now: 1, expected: () => false, landed: () => false });
  const posted = applyChannelEvent(streaming, {
    type: "message.created", channelId: run.channelId, messageId: answer.id, message: answer,
  });
  assert.equal(posted.runs[run.runId], undefined);
  const after = nextSlots(slots, Object.values(posted.runs), { now: 2, expected: () => true, landed: () => true });
  assert.deepEqual(after, []);
  const final = blockRowByRun([{ kind: "message", key: "answer", message: answer }], new Set());
  assert.equal(final.get(run.runId), "answer");
  assert.equal(applyChannelEvent(posted, frame), posted);
});

test("reconnection restores the latest prefix and neither replay nor a stale snapshot rolls it back", () => {
  const restored = reconcileRuns(emptyStreams, run.channelId, [{ ...run, replyPreview: first }]);
  assert.deepEqual(restored.runs[run.runId]?.replyPreview, first);
  assert.equal(restored.runs[run.runId]?.status, "running");
  const latest = applyChannelEvent(restored, frame);
  const read = reconcileRuns(latest, run.channelId, [{ ...run, replyPreview: first }]);
  assert.deepEqual(read.runs[run.runId]?.replyPreview, second);
  assert.equal(applyChannelEvent(read, { ...frame, ...first }), read);
  assert.equal(applyChannelEvent(read, { ...frame, seq: 3, text: "other" }), read);
  const ended = applyChannelEvent(latest, { ...run, type: "run.finished", status: "canceled" });
  assert.equal(applyChannelEvent(ended, frame), ended);
  const failed = applyChannelEvent(latest, { ...run, type: "run.finished", status: "failed" });
  assert.equal(applyChannelEvent(failed, frame), failed);
});

function question(status: MessageReceipts["handled"][number]["status"]): Message {
  return {
    ...answer, author: { type: "person", id: "viewer" }, id: run.threadId, body: "有事吗", agentRunId: null,
    receipts: {
      seenBy: [run.agentId], pickedBy: [run.agentId], handled: [{ agentId: run.agentId, runId: run.runId, status }],
    },
  };
}

test("a receipt advances from queued to claimed to answered, including a fresh history read", () => {
  const queued = seedReceipt({}, question("queued"));
  assert.equal(receiptTicks(queued.question), "clock");
  const running = applyReceiptEvent(queued, { ...run, type: "agent.run" });
  assert.equal(receiptTicks(running.question), "check");
  assert.equal(receiptTicks(seedReceipt({}, question("running")).question), "check");
  const done = applyReceiptEvent(running, { ...run, type: "run.finished", status: "done" });
  assert.equal(receiptTicks(done.question), "checks");
  assert.equal(receiptTicks(seedReceipt({}, question("done")).question), "checks");
  assert.equal(receiptTicks(seedReceipt(done, question("queued")).question), "checks");
  for (const status of ["canceled", "failed"] as const) {
    const fresh = seedReceipt({}, question(status));
    assert.equal(receiptView(fresh.question).status?.kind, status);
    const live = applyReceiptEvent(running, { ...run, type: "run.finished", status });
    assert.equal(receiptView(live.question).status?.kind, status);
  }
});
