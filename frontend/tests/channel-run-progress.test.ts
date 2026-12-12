import assert from "node:assert/strict";
import test from "node:test";
import { CHANNEL_BLOCKERS } from "../packages/client/src/api/types";
import {
  channelProgress, elapsedSeconds, milestones, progressLabel, progressPhase, progressRows, requestTitle,
} from "../packages/client/src/lib/channel-run-progress";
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

const at = (n: number) => new Date(started + n * 1_000).toISOString();

test("live activity replaces generic waiting without inventing a first output or a successful check", () => {
  const reading = { kind: "reading", state: "active", at: at(2) };
  const value = { phase: "running", queuedAt, engineStartedAt: at(1), activities: [reading] };
  const snapshot = reconcileRuns(emptyStreams, "team", [{ ...run, runProgress: channelProgress(value) }]);
  const progress = snapshot.runs.consult!.runProgress!;
  assert.equal(progressLabel(progress), "runProgress.activity.active.reading");
  assert.equal(progress.firstOutputAt, undefined);
  const tried = channelProgress({ ...value, activities: [{ kind: "testing", state: "failed", at: at(3) }] })!;
  assert.equal(progressLabel(tried, "edited"), "runProgress.activity.failed.testing");
  assert.equal(tried.blocker, undefined);
  assert.equal(tried.phase, "running");
  assert.equal(progressLabel(tried, "checking"), "projectProgress.checking");
  assert.equal(progressLabel({ ...tried, phase: "finishing" }), "runProgress.finishing");
});

test("only bounded, typed events from this execution enter the public timeline", () => {
  const value = { phase: "running", queuedAt, engineStartedAt: at(1), blocker: "constructor",
    activities: [
      { kind: "reading", state: "completed", at: at(2) },
      { kind: "command", state: "completed", at: queuedAt },
      { kind: "constructor", state: "completed", at: at(4) },
      { kind: "testing", state: "unknown", at: at(5) },
      { kind: "editing", state: "completed", at: "fake" },
      { kind: "tool", state: "completed", at: at(6), path: "/private", command: "private", sessionId: "private" },
    ] };
  const cleaned = channelProgress(value)!;
  assert.equal(cleaned.blocker, undefined);
  assert.deepEqual(cleaned.activities, [{ kind: "tool", state: "completed", at: at(6) }]);
  assert.equal(JSON.stringify(cleaned).includes("private"), false);
  assert.equal(channelProgress({ ...value, activities: [null, {}, false, ["raw"]] })?.activities, undefined);
});

test("a reply keeps observations in chronological order and never reports a live action", () => {
  const activities = [
    { kind: "editing", state: "completed", at: at(4) },
    { kind: "reading", state: "completed", at: at(2) },
    { kind: "command", state: "active", at: at(5) },
    { kind: "command", state: "failed", at: at(8) },
  ];
  const reply = channelProgress({
    phase: "replied", activities, queuedAt, firstOutputAt: at(2), engineFinishedAt: at(6), repliedAt: at(7),
  }, true)!;
  assert.equal(progressLabel(reply), "runProgress.replied");
  assert.deepEqual(milestones(reply).map(s => [s.activity?.kind ?? s.key, s.seconds]), [
    ["queuedAt", undefined], ["firstOutputAt", 2], ["reading", 2], ["editing", 4], ["engineFinishedAt", 6], ["repliedAt", 7],
  ]);
});

test("blockers take precedence while present and disappear with the next snapshot", () => {
  for (const blocker of CHANNEL_BLOCKERS) {
    const pending = channelProgress({ phase: "blocked", blocker, queuedAt,
      activities: [{ kind: "reading", state: "active", at: at(2) }] })!;
    assert.equal(pending.activities, undefined);
    assert.equal(progressLabel(pending, "edited"), "runProgress.blocker." + blocker);
    const blocked = reconcileRuns(emptyStreams, "team", [{ ...run, runProgress: pending }]);
    const next = reconcileRuns(blocked, "team", [run]);
    assert.equal(next.runs.consult?.runProgress?.blocker, undefined);
  }
  assert.equal(progressLabel(channelProgress({ phase: "failed", blocker: "login" }, true)!), "runProgress.blocker.login");
});
