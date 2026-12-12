import assert from "node:assert/strict";
import test from "node:test";
import { channelProjectRows } from "../packages/client/src/lib/channel-project-progress";

const projectWork = { issueNumber: 8, title: "Add tests", phase: "working" as const };
const run = { channelId: "team", threadId: "topic", agentId: "alex", projectWork };

test("a channel shows only its own admitted work, and a topic hides unrelated work", () => {
  const other = { ...run, threadId: "other", projectWork: { ...projectWork, issueNumber: 9 } };
  const runs = [run, other, { ...other, channelId: "private", agentId: "different" }, { ...run, projectWork: undefined }];
  assert.deepEqual(channelProjectRows(runs, "team").map(r => [r.issueNumber, r.agentId]), [[8, "alex"], [9, "alex"]]);
  assert.deepEqual(channelProjectRows(runs, "team", "topic"), [{ ...projectWork, agentId: "alex" }]);
  assert.deepEqual(channelProjectRows([], "team"), []);
});
