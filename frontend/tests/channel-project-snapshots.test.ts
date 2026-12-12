import assert from "node:assert/strict";
import test from "node:test";
import { emptyStreams, reconcileRuns } from "../packages/client/src/realtime/streams";

test("the current project phase follows server reads and is dropped on completion or detachment", () => {
  const run = { runId: "work", channelId: "team", threadId: "topic", agentId: "alex", status: "running" as const };
  const work = { issueNumber: 4, title: "Add tests", phase: "preparing" as const };
  const initial = reconcileRuns(emptyStreams, "team", [{ ...run, projectWork: work }], 1);
  assert.deepEqual(initial.runs.work?.projectWork, work);
  const edited = reconcileRuns(initial, "team", [{ ...run, projectWork: { ...work, phase: "edited" } }], 2);
  assert.equal(edited.runs.work?.projectWork?.phase, "edited");
  assert.equal(reconcileRuns(edited, "team", [run], 3).runs.work?.projectWork, undefined);
  assert.equal(reconcileRuns(edited, "team", [], 3).runs.work, undefined);
});
