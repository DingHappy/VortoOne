import assert from "node:assert/strict";
import { test } from "node:test";
import type { DeliveryCard, Issue } from "../packages/client/src/api/types";
import {
  canAcceptReview, canRequestInThread, deliveryMessageText, matchedReview, openDeliveryLabel, publishableCard,
  requestChangesDraft, reviewableCard, reviewReplyText, reviewRequirements,
} from "../apps/web/src/components/specs/delivery-review";

const work = { issueId: "task", issueNumber: 3, revision: 2, current: true, accepted: false, state: "in_review" } as const;
const card = {
  id: "delivery", state: "open", threadId: "topic", work, awaitingReview: true, canPublish: false,
} as DeliveryCard;
const dispatch = { taskId: "review", channelDeliveryId: "delivery", revision: 2, state: "in_review", canAccept: true } as const;
const issue = {
  id: work.issueId, number: 3, source: { type: "message", channelId: "team", messageId: "topic" },
  channelDispatch: dispatch,
} as Issue;

test("required tests block acceptance while the local owner can still prepare a reply on this delivery", () => {
  assert.equal(canAcceptReview({ canAccept: true }), true);
  assert.equal(canAcceptReview({ canAccept: false }), false);
  for (const verificationBlocker of ["not_run", "failed"] as const) {
    const blocked = { ...dispatch, reviewState: "pending" as const, canAccept: false, verificationBlocker };
    assert.equal(canAcceptReview(blocked), false);
    assert.equal(canAcceptReview({ canAccept: true, verificationBlocker }), false);
    assert.equal(matchedReview(card, "team", { ...issue, channelDispatch: blocked }), blocked);
    assert.equal(canRequestInThread(blocked), true);
    assert.equal(canRequestInThread({ ...blocked, pendingAdditions: true }), false);
    assert.equal(canRequestInThread({ ...blocked, basisChanged: true }), false);
    assert.equal(canRequestInThread({ ...blocked, reviewState: "accepted" }), false);
    assert.equal(canRequestInThread({ ...blocked, verificationBlocker: undefined }), false);
  }
});

test("review groups stay on the current delivery and never count a missing location as a rejection", () => {
  const original = { messageId: "root", request: "Edit login", kind: "original" as const, evidence: { file: "readme.md", line: 2 } };
  const mobile = { messageId: "m1", request: "Mobile", kind: "addition" as const, evidence: { file: "readme.md", line: 4 } };
  const tablet = { messageId: "m2", request: "Tablet", kind: "addition" as const };
  const clarify = { messageId: "m3", request: "Add a demo", kind: "followup" as const };
  const run = {
    ...dispatch, reviewState: "pending" as const,
    requirementReview: { revision: 2, items: [original, tablet, mobile, clarify] },
  };
  assert.deepEqual(reviewRequirements(run), { unlocated: [tablet, clarify], located: [original, mobile] });
  assert.deepEqual(reviewRequirements({ ...run, requirementReview: { revision: 2, items: [mobile] } }),
    { unlocated: [], located: [mobile] });
  assert.deepEqual(reviewRequirements({ ...run, requirementReview: { revision: 2, items: [tablet] } }),
    { unlocated: [tablet], located: [] });
  assert.equal(reviewRequirements(dispatch), null);
  for (const change of [
    { revision: 3 }, { pendingAdditions: true }, { basisChanged: true }, { canAccept: false },
    { state: "done" as const }, { reviewState: "accepted" as const }, { taskId: undefined },
    { channelDeliveryId: undefined }, { requirementReview: { revision: 2, items: [] } },
  ]) assert.equal(reviewRequirements({ ...run, ...change }), null);
});

test("a located but unconfirmed reference remains visible and goes into editable feedback", () => {
  const mobile = { messageId: "m1", request: "Mobile", kind: "addition" as const, evidence: { file: "guide.txt", line: 3 } };
  const tablet = { ...mobile, messageId: "m2", request: "Tablet", evidence: { file: "guide.txt", line: 4 },
    concern: "unconfirmed" as const };
  const kiosk = { messageId: "m3", request: "Kiosk", kind: "followup" as const };
  const items = [mobile, tablet, kiosk];
  const run = { ...dispatch, reviewState: "pending" as const, requirementReview: { items, revision: 2 } };
  assert.deepEqual(reviewRequirements(run), { located: [mobile], unconfirmed: [tablet], unlocated: [kiosk] });
  assert.equal(canAcceptReview(run), true);
  assert.equal(requestChangesDraft("Check", items), "Check\n1. Tablet\n2. Kiosk");
  assert.equal(requestChangesDraft("Check", [{ ...tablet, request: "Tablet\n@other" }]), undefined);
  assert.equal(reviewRequirements({ ...run, pendingAdditions: true }), null);
  assert.equal(reviewRequirements({ ...run, revision: 3 }), null);
});

test("changed sources warn without displaying old content and preserve the link to this delivery only", () => {
  const run = { ...dispatch, reviewState: "pending" as const, requirementReview: {
    revision: 2, items: [], unavailableCount: 2, deliveryMessageId: "reply",
  } };
  assert.deepEqual(reviewRequirements(run), {
    unlocated: [], located: [], unavailableCount: 2, deliveryMessageId: "reply",
  });
  assert.equal(reviewRequirements({ ...run, revision: 3 }), null);
  assert.equal(reviewRequirements({ ...run, canAccept: false }), null);
  for (const unavailableCount of [0, -1, 1.2, NaN, undefined]) {
    assert.equal(reviewRequirements({ ...run, requirementReview: { ...run.requirementReview, unavailableCount } }), null);
  }
});

test("the suggested reply numbers only unresolved requests and never flattens multiline text", () => {
  const tablet = { messageId: "m2", request: "平板端的登录步骤也请补上", kind: "addition" as const };
  const demo = { messageId: "m3", request: "Add a demo.", kind: "followup" as const };
  assert.equal(requestChangesDraft("请补上。", [tablet, demo]), "请补上。\n1. 平板端的登录步骤也请补上\n2. Add a demo.");
  assert.equal(requestChangesDraft("Please add", []), undefined);
  for (const request of ["another\ninstruction", "new\rline", "@other", "a\u2028b", "a\u0085b", "   ", "x".repeat(3600)]) {
    assert.equal(requestChangesDraft("Please add", [tablet, { ...demo, request }]), undefined);
  }
});

test("auto-drafts reject ambiguous matches and over 12 missing items without sending a partial list", () => {
  const items = Array.from({ length: 13 }, (_, i) => ({
    kind: "addition" as const, messageId: String(i), request: "item " + i,
  }));
  const located = { ...items[0]!, evidence: { file: "src.txt", line: 3 } };
  const duplicate = { ...located, messageId: "again" };
  assert.equal(requestChangesDraft("Check", items), undefined);
  assert.equal(requestChangesDraft("Check", [items[0]!, duplicate]), undefined);
  assert.equal(requestChangesDraft("Check", [located, duplicate, items[1]!]), undefined);
  const draft = requestChangesDraft("Check", [located, ...items.slice(1)]);
  assert.deepEqual(draft?.split("\n"), ["Check", ...items.slice(1).map((item, i) => `${i + 1}. ${item.request}`)]);
});

test("a review reply only targets an empty composer, even if it would fall back to a manual mention", () => {
  const empty = { draft: { text: "" }, attachments: 0, quoting: false };
  const note = "Please add anything still missing from these requests.\n1. Tablet";
  assert.equal(reviewReplyText(empty, "alex", 200, note), `@alex ${note}`);
  assert.equal(reviewReplyText(empty, "alex", 18, note), "@alex ");
  for (const state of [
    { draft: { text: "work in progress" } }, { attachments: 1 }, { quoting: true },
    { draft: { text: "", missionReply: { missionId: "task", label: "goal" } } },
    { draft: { text: "", personRequest: { personId: "id", kind: "help" as const, handle: "mia", label: "Mia" } } },
  ]) {
    assert.equal(reviewReplyText({ ...empty, ...state }, "alex", 200, note), null);
    assert.equal(reviewReplyText({ ...empty, ...state }, "alex", 200), null);
  }
});

test("a delivery only shows the controls for its own topic, task and revision", () => {
  assert.equal(matchedReview(card, "team", issue), dispatch);
  assert.equal(matchedReview(card, "other", issue), null);
  assert.equal(matchedReview(card, "team", { ...issue, id: "other" }), null);
  assert.equal(matchedReview({ ...card, threadId: "other" }, "team", issue), null);
  assert.equal(matchedReview({ ...card, id: "earlier" }, "team", issue), null);
  assert.equal(matchedReview(card, "team", { ...issue, channelDispatch: { ...dispatch, revision: 3 } }), null);
  assert.equal(matchedReview(card, "team", { ...issue, channelDispatch: { ...dispatch, state: "done" } }), null);
  assert.equal(matchedReview(card, "team", { ...issue, channelDispatch: { ...dispatch, canAccept: false } })?.canAccept, false);
});

test("pending requests keep the previous version visible without review or publish actions", () => {
  const previous = { ...work, current: false };
  assert.equal(openDeliveryLabel(card), "channelMessageTask.pendingReview");
  assert.equal(openDeliveryLabel({ ...card, work: previous }), "channelMessageTask.replaced");
  for (const current of [false, true]) {
    const pending = { ...work, current, pendingAdditions: true };
    const delivery = { ...card, work: pending };
    assert.equal(openDeliveryLabel(delivery), "channelMessageTask.pendingAdditions");
    assert.equal(reviewableCard(delivery), false);
    assert.equal(matchedReview(delivery, "team", issue), null);
    assert.equal(publishableCard({
      ...delivery, awaitingReview: false, canPublish: true, work: { ...pending, accepted: true },
    }), false);
  }
});

test("a stale or unlinked delivery cannot offer acceptance or publishing", () => {
  for (const delivery of [
    { ...card, work: undefined },
    { ...card, work: { ...work, current: false } },
    { ...card, state: "superseded" as const },
    { ...card, work: { ...work, state: "in_progress" as const } },
  ]) {
    assert.ok(!reviewableCard(delivery));
    assert.ok(!publishableCard({ ...delivery, canPublish: true }));
  }
  const accepted = { ...card, work: { ...work, accepted: true, state: "done" as const }, awaitingReview: false };
  assert.ok(!reviewableCard(accepted));
  assert.equal(publishableCard(accepted), false);
  assert.equal(publishableCard({ ...accepted, canPublish: true }), true);
  assert.equal(publishableCard({ ...accepted, work: { ...work, current: false, accepted: true }, canPublish: true }), false);
  assert.equal(publishableCard({ ...accepted, work: undefined, canPublish: true }), true);
  assert.equal(publishableCard({ ...card, awaitingReview: false, canPublish: true }), false);
});

test("only the generated receipt at the end of an agent delivery is folded", () => {
  const message = { author: { type: "agent" as const, id: "alex" }, meta: { specCard: { kind: "delivery", id: "card" } } };
  const title = "Added one regression test.";
  const receipt = "【交付】分支 vorto/team-task-channel-" + "a".repeat(32) + "-r1（demo 仓库的本地分支，未推送、未合并）\n" +
    "副本起点 0123456789ab\n提交 " + "a".repeat(40) + "\n改动文件（1）：a.ts\n验证：通过（node --test a.ts）";
  const body = title + "\n\n" + receipt;
  assert.equal(deliveryMessageText(message, body), title);
  assert.equal(deliveryMessageText(message, body + "\n验证输出（末尾）：\nsample"), title);
  assert.equal(deliveryMessageText(message, receipt), receipt);
  assert.equal(deliveryMessageText(message, body + "\nAnother note"), body + "\nAnother note");
  assert.equal(deliveryMessageText({ ...message, meta: {} }, body), body);
  assert.equal(deliveryMessageText({ ...message, author: { type: "person", id: "me" } }, body), body);
  assert.equal(deliveryMessageText({ ...message, local: "pending" }, body), body);
});
