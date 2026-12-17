import assert from "node:assert/strict";
import test from "node:test";
import type { AppNotification } from "../packages/client/src/api/types";
import { blockedReplyTarget } from "../packages/client/src/lib/blocked-reply";

const notification = {
  id: "notice",
  kind: "work_blocked",
  waiting: true,
  count: 1,
  actors: [{ type: "agent", id: "blocked-agent" }],
  source: {
    channelId: "channel",
    threadId: "thread",
    issueId: "issue",
    messageId: "message",
    issueNumber: 42,
    agentId: "source-agent",
    allowResume: true,
  },
  latest: {},
  readAt: "now",
  doneAt: null,
  snoozedUntil: null,
  createdAt: "now",
  updatedAt: "now",
} satisfies AppNotification;

test("returns the resume target for a waiting work blocker from one agent", () => {
  assert.deepEqual(blockedReplyTarget("org", notification), {
    orgId: "org",
    channelId: "channel",
    threadId: "thread",
    issueId: "issue",
    messageId: "message",
    agentId: "blocked-agent",
    number: 42,
    status: "blocked",
    noticeId: "notice",
  });
});

test("requires a single unfinished waiting work blocker from one agent", () => {
  const cases: [string, Partial<AppNotification>][] = [
    ["another notification kind", { kind: "work_review" }],
    ["no longer waiting", { waiting: false }],
    ["zero events", { count: 0 }],
    ["merged events", { count: 2 }],
    ["finished", { doneAt: "now" }],
    ["missing actor", { actors: [] }],
    ["human actor", { actors: [{ type: "user", id: "human" }] }],
    ["multiple actors", { actors: [...notification.actors, { type: "agent", id: "other-agent" }] }],
  ];
  for (const [label, overrides] of cases) {
    assert.equal(blockedReplyTarget("org", { ...notification, ...overrides }), undefined, label);
  }
});

test("requires explicit permission to resume from the source", () => {
  const sourceWithoutPermission: AppNotification["source"] = { ...notification.source };
  delete sourceWithoutPermission.allowResume;
  assert.equal(blockedReplyTarget("org", { ...notification, source: sourceWithoutPermission }), undefined);
  const source = { ...notification.source, allowResume: false };
  assert.equal(blockedReplyTarget("org", { ...notification, source }), undefined);
});

test("requires non-blank organization, notification, and agent IDs", () => {
  for (const id of ["", " \t\n"]) {
    assert.equal(blockedReplyTarget(id, notification), undefined, "orgId");
    assert.equal(blockedReplyTarget("org", { ...notification, id }), undefined, "noticeId");
    const actors: AppNotification["actors"] = [{ type: "agent", id }];
    assert.equal(blockedReplyTarget("org", { ...notification, actors }), undefined, "agentId");
  }
});

test("requires each source ID to be present and non-blank", () => {
  for (const key of ["channelId", "threadId", "issueId", "messageId"] as const) {
    const source: AppNotification["source"] = { ...notification.source };
    delete source[key];
    assert.equal(blockedReplyTarget("org", { ...notification, source }), undefined, `${key} missing`);
    for (const id of ["", " \t\n"]) {
      const sourceWithBlankId = { ...notification.source, [key]: id };
      assert.equal(blockedReplyTarget("org", { ...notification, source: sourceWithBlankId }), undefined, `${key} blank`);
    }
  }
});

test("requires a positive safe integer issue number", () => {
  const sourceWithoutNumber: AppNotification["source"] = { ...notification.source };
  delete sourceWithoutNumber.issueNumber;
  assert.equal(blockedReplyTarget("org", { ...notification, source: sourceWithoutNumber }), undefined);

  for (const issueNumber of [0, -1, 1.5, NaN, Infinity, Number.MAX_SAFE_INTEGER + 1]) {
    const source = { ...notification.source, issueNumber };
    assert.equal(blockedReplyTarget("org", { ...notification, source }), undefined, String(issueNumber));
  }
  for (const issueNumber of [1, Number.MAX_SAFE_INTEGER]) {
    const source = { ...notification.source, issueNumber };
    assert.equal(blockedReplyTarget("org", { ...notification, source })?.number, issueNumber);
  }
});
