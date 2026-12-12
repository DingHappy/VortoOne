import assert from "node:assert/strict";
import { test } from "node:test";
import type { DeliveryCard, Issue } from "../packages/client/src/api/types";
import { deliveryMessageText, matchedReview, openDeliveryLabel, publishableCard, reviewableCard } from "../apps/web/src/components/specs/delivery-review";

const work = { issueId: "task", issueNumber: 3, revision: 2, current: true, accepted: false, state: "in_review" } as const;
const card = {
  id: "delivery", state: "open", threadId: "topic", work, awaitingReview: true, canPublish: false,
} as DeliveryCard;
const dispatch = { taskId: "review", channelDeliveryId: "delivery", revision: 2, state: "in_review", canAccept: true } as const;
const issue = {
  id: work.issueId, number: 3, source: { type: "message", channelId: "team", messageId: "topic" },
  channelDispatch: dispatch,
} as Issue;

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
