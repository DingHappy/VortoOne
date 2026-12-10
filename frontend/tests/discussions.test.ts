import assert from "node:assert/strict";
import { test } from "node:test";
import type { DiscussionPlanAgent } from "../packages/client/src/api/types";
import { discussionChoices } from "../packages/client/src/lib/discussions";

const agent = (handle: string, extra: Partial<DiscussionPlanAgent> = {}): DiscussionPlanAgent => ({
  handle,
  id: `agent-${handle}`,
  name: handle,
  vendor: "Anthropic",
  role: "",
  teamTools: true,
  blocked: "",
  reason: "",
  ...extra,
});

const agents = [
  agent("helper", { vendor: "VortoOne", teamTools: false }),
  agent("pm", { role: "product" }),
  agent("gem", { vendor: "Google" }),
  agent("critic", { role: "reviewer" }),
  agent("busy", { reason: "额度用完了" }),
];
const pick = (authors: string[], critic: string, summarizer: string, question = "要不要做 Excel？") =>
  discussionChoices(agents, { authors, critic, summarizer, question });

test("a red team must be a reviewer with team tools who is not an author", () => {
  assert.deepEqual(pick(["helper", "pm"], "critic", "pm").critics.map((a) => a.handle), ["critic"]);
  assert.deepEqual(pick(["helper", "critic"], "", "pm").critics, []);
  assert.equal(pick(["helper", "pm"], "critic", "pm").ready, true);
  assert.equal(pick(["helper", "critic"], "critic", "pm").ready, false);
});

test("native agents without team tools can write drafts but cannot summarize", () => {
  const choices = pick(["helper", "pm"], "critic", "helper");
  assert.ok(choices.authors.some((a) => a.handle === "helper"));
  assert.ok(!choices.summarizers.some((a) => a.handle === "helper"));
  assert.equal(choices.ready, false);
  assert.ok(!pick(["helper", "pm"], "critic", "critic").summarizers.some((a) => a.handle === "critic"));
});

test("two or three authors, all of them able to take part, and a question", () => {
  assert.equal(pick(["helper"], "critic", "pm").ready, false);
  assert.equal(pick(["helper", "pm", "gem", "critic"], "critic", "pm").ready, false);
  assert.equal(pick(["helper", "busy"], "critic", "pm").ready, false);
  assert.ok(!pick([], "", "").authors.some((a) => a.handle === "busy"));
  assert.equal(pick(["helper", "pm"], "critic", "pm", "  ").ready, false);
  assert.equal(pick(["helper", "pm", "gem"], "critic", "pm").ready, true);
});
