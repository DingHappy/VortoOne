import assert from "node:assert/strict";
import test from "node:test";
import type { Message } from "../packages/client/src/api/types";
import {
  applyChannelEvent,
  createChannelRunSnapshots,
  emptyStreams,
  reconcileRuns,
  shouldRefreshChannelRuns,
} from "../packages/client/src/realtime/streams";

test("a replayed completion and late output leave the newer assistant turn active", () => {
  const location = { channelId: "assistant", threadId: "thread", agentId: "agent" };
  const oldTurn = { ...location, runId: "old-turn" };
  const newTurn = { ...location, runId: "new-turn" };
  const completion = {
    ...oldTurn,
    type: "run.finished",
    status: "done",
  } as const;

  let state = applyChannelEvent(emptyStreams, { ...oldTurn, type: "agent.typing" });
  state = applyChannelEvent(state, completion);
  state = applyChannelEvent(state, { ...newTurn, type: "agent.typing" });

  state = applyChannelEvent(state, completion);
  state = applyChannelEvent(state, {
    ...oldTurn,
    type: "agent.delta",
    text: "Queued before the earlier turn finished",
    seq: 2,
  });

  assert.deepEqual(Object.keys(state.runs), [newTurn.runId]);
  assert.equal(state.runs[newTurn.runId]?.status, "running");
});


test("a channel reply without a run ID refreshes one finished agent while another keeps running", () => {
  const channelId = "team";
  const threadId = "topic";
  const a = { channelId, threadId, runId: "run-a", agentId: "a", status: "running" } as const;
  const b = { ...a, runId: "run-b", agentId: "b" };
  const beforeReply = reconcileRuns(emptyStreams, channelId, [a, b], 100);
  const message: Message = {
    id: "answer",
    channelId,
    threadId,
    author: { type: "agent", id: a.agentId },
    body: "The answer",
    mentionedAgentIds: [],
    agentRunId: null,
    createdAt: "2026-01-01T00:00:00Z",
  };
  const event = { type: "message.created", channelId, messageId: message.id, message } as const;
  assert.equal(shouldRefreshChannelRuns(beforeReply, event), true);
  assert.equal(shouldRefreshChannelRuns(beforeReply, { ...event, message: { ...event.message, agentRunId: a.runId } }), false);
  assert.equal(shouldRefreshChannelRuns(beforeReply, { ...event, message: { ...event.message, threadId: "elsewhere" } }), false);
  assert.equal(shouldRefreshChannelRuns(beforeReply, { ...event, message: {
    ...event.message, author: { type: "person", id: "member" },
  } }), false);

  const snapshots = createChannelRunSnapshots();
  const older = snapshots.request(channelId);
  const resynced = snapshots.request(channelId);
  assert.equal(resynced(true), true);
  const state = reconcileRuns(beforeReply, channelId, [b], 130, 120);
  const missed = { ...a, runId: "entirely-missed-run" };
  const final = older(true) ? reconcileRuns(state, channelId, [missed, b], 140, 110) : state;
  assert.deepEqual(Object.keys(final.runs), [b.runId]);
});

test("an interrupted refresh and access loss do not consume another channel's run snapshot", () => {
  const snapshots = createChannelRunSnapshots();
  const first = snapshots.request("team");
  snapshots.request("team"); // The network failed; there is no snapshot to accept.
  assert.equal(first(true), true);
  const forbidden = snapshots.request("team");
  const other = snapshots.request("other");
  snapshots.invalidate("team");
  assert.equal(forbidden(true), false);
  assert.equal(other(true), true);
  assert.equal(snapshots.request("team")(true), true);
});
