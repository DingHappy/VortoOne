import assert from "node:assert/strict";
import test from "node:test";
import { channelProgress, elapsedSeconds, milestones, progressPhase, progressRows, requestTitle } from "../packages/client/src/lib/channel-run-progress";
import { emptyStreams, reconcileRuns, runsInChannel } from "../packages/client/src/realtime/streams";

const queuedAt = "2026-12-12T16:00:00.000Z";
const started = Date.parse(queuedAt);
const run = {
  runId: "consult", channelId: "team", threadId: "topic", agentId: "alex",
  status: "running" as const, runProgress: { phase: "waiting" as const, queuedAt },
};

test("a question needs no board work, updates in place, and disappears on the next empty snapshot", () => {
  const before = reconcileRuns(emptyStreams, "team", [run], started);
  assert.equal(before.runs.consult?.runProgress?.phase, "waiting");
  const after = reconcileRuns(before, "team", [{
    ...run, runProgress: { ...run.runProgress, phase: "running", engineStartedAt: "2026-12-12T16:00:05.000Z" },
  }], started + 5000);
  const [live] = progressRows(runsInChannel(after, "team"), "team");
  assert.equal(live?.runProgress?.phase, "running");
  assert.equal(live?.projectWork, undefined);
  assert.equal(elapsedSeconds(live!.runProgress!, started + 7000), 7);
  assert.equal(reconcileRuns(after, "team", [{ ...run, runProgress: undefined }]).runs.consult?.runProgress, undefined);
  assert.deepEqual(runsInChannel(reconcileRuns(after, "team", [], started + 9000), "team"), []);
});

test("only current, authorized channel or topic rows supply the progress bar", () => {
  const runs = [run, { ...run, runId: "two", threadId: "other" }, { ...run, runId: "three", channelId: "another" },
    { ...run, runId: "four", provisional: true }, { ...run, runId: "five", status: "failed" as const }];
  assert.deepEqual(progressRows(runs, "team").map(r => r.runId), ["consult", "two"]);
  assert.deepEqual(progressRows(runs, "team", "other").map(r => r.runId), ["two"]);
});

test("receipts keep a fixed duration and only real milestones, without native identifiers or logs", () => {
  const value = { phase: "replied", queuedAt, repliedAt: "2026-12-12T16:00:39.000Z",
    sessionId: "private", prompt: "x", firstOutputAt: "not a timestamp", engineStartedAt: null };
  const receipt = channelProgress(value, true)!;
  assert.deepEqual(receipt, { phase: "replied", queuedAt, repliedAt: value.repliedAt });
  assert.deepEqual(milestones(receipt).map(t => t.key), ["queuedAt", "repliedAt"]);
  assert.equal(elapsedSeconds(receipt, started + 180_000), 39);
  assert.equal(elapsedSeconds({ phase: "failed", queuedAt }, started + 180_000), undefined);
  assert.equal(elapsedSeconds({ phase: "running", queuedAt }, started - 1000), undefined);
  assert.equal(channelProgress(value), undefined);
  assert.equal(channelProgress({ phase: "running" }, true), undefined);
  assert.equal(channelProgress({ phase: "arbitrary" }, true), undefined);
  assert.equal(channelProgress(null), undefined);
});

test("a real engine start distinguishes waiting for first output and accounts for queue time", () => {
  const running = { phase: "running" as const, queuedAt };
  assert.equal(progressPhase(running), "running");
  const started = { ...running, engineStartedAt: "2026-12-12T16:00:00.918Z" };
  assert.equal(progressPhase(started), "waitingOutput");
  const output = { ...started, firstOutputAt: "2026-12-12T16:00:10.325Z" };
  assert.equal(progressPhase(output), "running");
  assert.deepEqual(milestones(output).map(s => s.seconds), [undefined, 0.9, 10.3]);
  assert.deepEqual(milestones({ ...output, queuedAt: undefined }).map(s => s.seconds), [undefined, undefined]);
  assert.deepEqual(milestones({ ...output, queuedAt: "2026-12-12T16:00:08.000Z" }).map(s => s.seconds),
    [undefined, undefined, 2.3]);
});

test("a request link avoids repeating the same agent without rewriting other names", () => {
  assert.equal(requestTitle(" @Alex，请核对 @Sam 的消息", "alex"), "请核对 @Sam 的消息");
  assert.equal(requestTitle("@alexandra 请核对", "alex"), "@alexandra 请核对");
  assert.equal(requestTitle("@alex", "alex"), "");
  assert.equal(requestTitle("@Sam please check @alex", "alex"), "@Sam please check @alex");
});
