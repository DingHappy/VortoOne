import assert from "node:assert/strict";
import test from "node:test";
import type { ChannelBoardItem } from "../packages/client/src/api/types";
import { channelWorkRows, reviewCount } from "../packages/client/src/lib/channel-work-rows";
import { addMention, codexMention, withCodexHandle } from "../apps/web/src/chat/codex-mention";

const row = {
  id: "a", state: "in_review", title: "Cover the progress row", kind: "assignment",
  issueNumber: 3, deliveryRevision: 2, updatedAt: "2026-12-12", messageId: "m", assigneeName: "Alex",
} satisfies ChannelBoardItem;
const active = { issueNumber: 3, title: row.title, agentId: "alex", phase: "working" as const };

test("rework keeps one row and replaces the previous review immediately", () => {
  assert.deepEqual(channelWorkRows([active], [row]), [active]);
  assert.deepEqual(channelWorkRows([], [row]), [
    { issueNumber: 3, phase: "review", revision: 2, title: row.title, assigneeName: "Alex" },
  ]);
  for (const state of ["done","canceled","in_progress","paused","todo","failed"] as const) {
    assert.deepEqual(channelWorkRows([], [{ ...row, state }]), []);
  }
  assert.deepEqual(channelWorkRows([], [{ ...row, deliveryRevision: undefined }]), []);
});

test("the current review hint belongs to this board item and disappears during rework", () => {
  for (const reviewHint of ["yours", "updating", "changed"] as const) {
    const pending = { ...row, reviewHint };
    const [item] = channelWorkRows([], [pending]);
    assert.equal(item?.phase === "review" && item.reviewHint, reviewHint);
    assert.deepEqual(channelWorkRows([active], [pending]), [active]);
  }
  assert.deepEqual(channelWorkRows([], [{ ...row, reviewHint: "unknown" as never }]), channelWorkRows([], [row]));
});

test("the channel count is only shown for the current viewer's pending decision", () => {
  const pending = { ...row, reviewHint: "yours" as const, unlocatedRequirements: 2 };
  const [item] = channelWorkRows([], [pending]);
  assert.equal(item?.phase === "review" && item.unlocatedRequirements, 2);
  assert.deepEqual(channelWorkRows([active], [pending]), [active]);
  for (const reviewHint of ["changed", "updating", undefined] as const) {
    assert.deepEqual(channelWorkRows([], [{ ...pending, reviewHint }]), channelWorkRows([], [{ ...row, reviewHint }]));
  }
  for (const count of [-1, 0, 1.5, Infinity, NaN]) {
    assert.deepEqual(channelWorkRows([], [{ ...pending, unlocatedRequirements: count }]),
      channelWorkRows([], [{ ...row, reviewHint: "yours" }]));
  }
});

test("only the reviewer sees an aggregate check count, never private figures or stale versions", () => {
  const pending = { ...row, reviewHint: "yours" as const, reviewConcerns: 2, unlocatedRequirements: 1 };
  const [current] = channelWorkRows([], [pending]);
  assert.ok(current?.phase === "review");
  assert.equal(reviewCount(current), 3);
  const text = { ...pending, textDelivery: true as const, unlocatedRequirements: undefined,
    resultPreview: "hidden", reportReview: { expected: 60 } };
  const [report] = channelWorkRows([], [text]);
  assert.ok(report?.phase === "review");
  assert.equal(reviewCount(report), 2);
  assert.equal("reportReview" in report || "resultPreview" in report, false);
  for (const reviewHint of ["changed", "updating", undefined] as const) {
    assert.equal(reviewCount({ ...pending, reviewHint }), 0);
    assert.deepEqual(channelWorkRows([], [{ ...pending, reviewHint }]), channelWorkRows([], [{ ...row, reviewHint }]));
  }
  assert.equal(reviewCount({ ...pending, pendingAdditions: true }), 0);
  for (const reviewConcerns of [-1, 0, NaN, 1.5, Infinity]) {
    assert.equal(reviewCount({ ...pending, reviewConcerns }), 1);
  }
});

test("topics show only deliveries for their own root or replies", () => {
  assert.equal(channelWorkRows([], [row], "m").length, 1);
  assert.equal(channelWorkRows([], [{ ...row, threadId: "t" }], "t").length, 1);
  assert.equal(channelWorkRows([], [{ ...row, threadId: "t" }], "m").length, 0);
  assert.equal(channelWorkRows([], [row], "other").length, 0);
});

const alex = { handle: "alex", id: "agent-alex", personalCodex: true };
test("the channel picker follows a single unambiguous Codex recipient", () => {
  for (const text of ["@Alex fix", "fix @alex", "@Alex @alex"]) assert.equal(codexMention(text, [alex], []), alex);
  for (const text of ["email@alex", "@Alex.Work", "@alex @qa", "`@alex`", ""]){
    assert.equal(codexMention(text, [alex], []), undefined);
  }
  assert.equal(codexMention("@alex", [alex], [{ handle: "alex" }]), undefined);
  assert.equal(codexMention("@alex", [{ ...alex, canTalk: false }], []), undefined);
  assert.equal(codexMention("@alex", [{ ...alex, personalCodex: false }], []), undefined);
  assert.equal(codexMention("@alex", [alex, { ...alex, id: "ambiguous" }], []), undefined);
});

test("rework preserves drafts, literal code, addresses and existing mentions", () => {
  const text = "Review @AlEx and `@Alex`, x@Alex, @Alex.Repo\n```js\n@Alex\n```";
  assert.equal(withCodexHandle(text, alex), text.replace("@AlEx", "@alex"));
  assert.equal(addMention(text, "alex"), text);
  assert.equal(addMention("Please check\n", "alex"), "Please check\n@alex ");
  assert.equal(addMention("", "alex"), "@alex ");
});
