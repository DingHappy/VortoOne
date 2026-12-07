import assert from "node:assert/strict";
import test, { type TestContext } from "node:test";
import { QueryClient } from "@tanstack/react-query";
import { keys } from "../packages/client/src/api/keys";
import { applyIssueEvent, applyPersonalMuseReplyEvent } from "../packages/client/src/api/queries";
import type { ChannelEvent } from "../packages/client/src/api/types";

const org = "org";
const channel = "private-channel";
const source = "source";
const otherSource = "other-source";
const otherChannel = "other-channel";
const reviewer = "reviewer";
const personalMuse = { type: "agent", id: "external:personal-muse" } as const;
const issue = {
  id: "assigned", number: 15, source: { type: "message", channelId: channel, messageId: source },
};
const otherIssue = {
  id: "unrelated", number: 16, source: { type: "message", channelId: channel, messageId: otherSource },
};

function cache(t: TestContext) {
  const qc = new QueryClient();
  t.after(() => qc.clear());
  qc.setQueryData(keys.issueList(org, "", "project"), [issue]);
  qc.setQueryData(keys.issueList(org, "other"), [otherIssue]);
  qc.setQueryData(keys.issue(org, issue.number), issue);
  qc.setQueryData(keys.issue(org, otherIssue.number), otherIssue);
  qc.setQueryData(keys.issueActivity(org, issue.id), []);
  qc.setQueryData(keys.channelBoard(org, channel, reviewer), { items: [] });
  qc.setQueryData(keys.channelBoard(org, otherChannel, reviewer), { items: [] });
  return qc;
}

function assertScoped(qc: QueryClient) {
  assert.equal(qc.getQueryState(keys.issueList(org, "", "project"))?.isInvalidated, true);
  assert.equal(qc.getQueryState(keys.issueList(org, "other"))?.isInvalidated, false);
  assert.equal(qc.getQueryState(keys.issue(org, issue.number))?.isInvalidated, true);
  assert.equal(qc.getQueryState(keys.issue(org, otherIssue.number))?.isInvalidated, false);
  assert.equal(qc.getQueryState(keys.issueActivity(org, issue.id))?.isInvalidated, true);
  assert.equal(qc.getQueryState(keys.channelBoard(org, channel, reviewer))?.isInvalidated, true);
  assert.equal(qc.getQueryState(keys.channelBoard(org, otherChannel, reviewer))?.isInvalidated, false);
}

test("a scoped Muse reply refreshes its issue and channel board", (t) => {
  const qc = cache(t);
  const message = {
    id: "reply", channelId: channel, threadId: "thread", meta: { replyTo: source },
    author: personalMuse, body: "reply", mentionedAgentIds: [], agentRunId: null, createdAt: "2026-12-04T00:00:00Z",
  };
  const event: ChannelEvent = { type: "message.created", channelId: channel, messageId: message.id, message };
  applyPersonalMuseReplyEvent(qc, org, { ...event, message: { ...message, author: { type: "agent", id: "other" } } });
  assert.equal(qc.getQueryState(keys.issue(org, issue.number))?.isInvalidated, false);
  applyPersonalMuseReplyEvent(qc, org, event);
  assertScoped(qc);
});

test("the reviewer notice refreshes the Board even outside the source channel", (t) => {
  const qc = cache(t);
  const event = {
    type: "notification.upserted",
    notification: {
      kind: "issue_status", actors: [personalMuse], latest: { statusTo: "in_review" },
      source: { issueId: issue.id, issueNumber: issue.number, channelId: channel },
    },
  };
  applyIssueEvent(qc, org, event);
  assertScoped(qc);
});
