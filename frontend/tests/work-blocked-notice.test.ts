import assert from "node:assert/strict";
import test from "node:test";
import type { AppNotification } from "../packages/client/src/api/types";
import { blockedWorkNotice, openTarget, replyTarget } from "../packages/client/src/lib/notifications";

const source = { channelId: "channel", messageId: "reply", issueId: "issue", issueNumber: 42 };
const notification = {
  id: "notice", kind: "work_blocked", source: { ...source, threadId: "topic" },
  latest: { text: "Waiting for access" }, waiting: true, count: 1,
  actors: [], readAt: "now", doneAt: null, snoozedUntil: null, createdAt: "now", updatedAt: "now",
} satisfies AppNotification;

test("a read work blocker opens the work notifications inbox from its desktop alert", () => {
  assert.deepEqual(blockedWorkNotice("home", notification), {
    title: "desktopNotice.waiting",
    body: "notifications.work.pushBlocked",
    path: "/org/home/notifications?open=notice&work=true",
  });
});

test("completed or merged work blockers do not alert on desktop", () => {
  assert.equal(blockedWorkNotice("home", { ...notification, doneAt: "now" }), null);
  assert.equal(blockedWorkNotice("home", { ...notification, count: 2 }), null);
});

test("a desktop work blocker alert needs a waiting event and a valid target", () => {
  assert.equal(blockedWorkNotice("home", { ...notification, waiting: false }), null);
  assert.equal(blockedWorkNotice("home", { ...notification, count: 0 }), null);
  assert.equal(blockedWorkNotice("home", { ...notification, source }), null);
});

test("a work blocker opens its topic at the source reply", () => {
  assert.deepEqual(openTarget(notification), {
    to: "/org/$orgId/threads/$threadId",
    params: { threadId: "topic" },
    search: { m: "reply" },
  });
});

test("a work blocker without a topic has no open target", () => {
  assert.equal(openTarget({ ...notification, source }), null);
});

test("a work blocker without a channel has no open target", () => {
  const { channelId, ...sourceWithoutChannel } = notification.source;
  assert.equal(openTarget({ ...notification, source: sourceWithoutChannel }), null);
});

test("a work blocker has no inbox reply target", () => {
  assert.equal(replyTarget(notification), null);
});
