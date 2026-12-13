import assert from "node:assert/strict";
import test from "node:test";
import { recommendationRecovery } from "../apps/web/src/components/recommendation-recovery";
import { en } from "../packages/i18n/src/en";
import zh from "../packages/i18n/src/locales/zh-Hans.json";
import { errorCode } from "../packages/client/src/lib/errors";
import { QueryClient } from "@tanstack/react-query";
import { createHttpApi } from "../packages/client/src/api/http-client";
import { keys } from "../packages/client/src/api/keys";
import { applyNotificationEvent } from "../packages/client/src/api/queries";
import type { AppNotification } from "../packages/client/src/api/types";
import { allItems, openTarget, replyTarget, type NotificationPages } from "../packages/client/src/lib/notifications";

test("a changed scope requires a rewritten draft instead of retrying the old confirmation", async () => {
  const api = createHttpApi({
    fetch: async () => Response.json({ error: { code: "recommendation.scope_changed", message: "Scope changed" } },
      { status: 409 }),
  });
  await assert.rejects(api.chat.confirmRecommendation("workspace", "team", "old-token"), (error: unknown) => {
    assert.equal(recommendationRecovery(errorCode(error)), "rewrite");
    return true;
  });
  assert.equal(recommendationRecovery("recommendation.changed"), "regenerate");
  assert.equal(recommendationRecovery("recommendation.expired"), "regenerate");
  assert.equal(recommendationRecovery(undefined), "retry");
  for (const messages of [en, zh]) {
    const blockers = messages.channelMessageTask.verificationBlocker;
    assert.match(blockers.not_run, /not run|尚未运行/);
    assert.match(blockers.failed, /did not pass|未通过/);
    assert.match(messages.channel.recommendation.dispatch.scopeChanged, /update the draft|修改草稿/);
  }
});

test("channel boards return the shared background without exposing owner settings", async () => {
  const shared = { background: "Small teams", memories: ["Offline first"] };
  const api = createHttpApi({
    fetch: async (url, init) => {
      if (url === "/api/app/organizations/workspace/settings") {
        assert.equal(init.method, "PATCH");
        assert.deepEqual(JSON.parse(String(init.body)), { context: shared.background, shareChannelContext: true });
        return Response.json({ context: shared.background, shareChannelContext: true });
      }
      assert.equal(url, "/api/app/organizations/workspace/channels/team/board");
      return Response.json({ items: [], hasMore: false, context: shared });
    },
  });
  const settings = await api.orgs.updateSettings("workspace", { context: shared.background, shareChannelContext: true });
  assert.equal(settings.shareChannelContext, true);
  const board = await api.chat.board("workspace", "team");
  assert.deepEqual(board.context, shared);
  assert.equal("shareChannelContext" in board, false);
});

test("reopening a dismissed decision uses its current revision and promotion only creates a proposal", async () => {
  const source = { messageId: "a+b", threadId: "thread", scope: "suggestion", text: "Support CSV", revision: 3 };
  const api = createHttpApi({
    fetch: async (url, init) => {
      const path = "/api/app/organizations/workspace/channels/team/consensus";
      if (init.method === "POST") {
        assert.equal(url, path);
        assert.deepEqual(JSON.parse(String(init.body)), { ...source, scope: "workspace" });
        return Response.json({ proposalId: "pending" });
      }
      assert.equal(url, path + "?messageId=a%2Bb");
      return Response.json(source);
    },
  });
  const current = await api.chat.messageAgreement("workspace", "team", source.messageId);
  const result = await api.chat.decideAgreement("workspace", "team", { ...current, scope: "workspace" });
  assert.deepEqual(result, { proposalId: "pending" });
});

test("channel review uses the displayed task revision and never resends agent output from the client", async () => {
  const calls: unknown[] = [];
  const api = createHttpApi({
    fetch: async (url, init) => {
      assert.equal(url, "/api/app/organizations/workspace/issues/card/review");
      assert.equal(init.method, "POST");
      calls.push(JSON.parse(String(init.body)));
      return Response.json({ id: "card", status: "in_review" });
    },
  });
  const review = api.issues.reviewChannelWork;
  const target = { taskId: "task-1", revision: 1 };
  await review("workspace", "card", { ...target, action: "peer", agentId: "other" });
  await review("workspace", "card", { ...target, action: "rework", note: "Recheck sample size" });
  await review("workspace", "card", { ...target, revision: 2, action: "accept" });
  assert.deepEqual(calls, [
    { taskId: "task-1", revision: 1, action: "peer", agentId: "other" },
    { taskId: "task-1", revision: 1, action: "rework", note: "Recheck sample size" },
    { taskId: "task-1", revision: 2, action: "accept" },
  ]);
});

test("a live delivery replaces a decision with the same badge count only in its recipient's inbox", () => {
  const qc = new QueryClient();
  const org = "workspace";
  const stamp = "2026-12-11T12:00:00Z";
  const decision: AppNotification = {
    id: "decision", kind: "mission_decision", waiting: true, actors: [], count: 1,
    source: { channelId: "refunds", threadId: "goal", messageId: "original-decision" }, latest: {},
    createdAt: stamp, updatedAt: stamp, readAt: stamp, doneAt: null, snoozedUntil: null,
  };
  const delivery: AppNotification = {
    ...decision, id: "delivery", kind: "mission_delivery",
    source: { ...decision.source, messageId: "original-delivery" },
  };
  const alex = keys.notificationList(org, "waiting", "alex");
  const mia = keys.notificationList(org, "waiting", "mia");
  const page = { items: [decision], counts: { all: 1, mentions: 0, waiting: 1, unread: 0, reactions: 0 }, nextCursor: null };
  qc.setQueryData(keys.me, { user: { id: "alex" } });
  qc.setQueryData(alex, { pages: [page], pageParams: [""] });
  qc.setQueryData(mia, { pages: [page], pageParams: [""] });
  qc.setQueryData(keys.notificationCount(org, "alex"), { unread: 0, waiting: 1 });

  applyNotificationEvent(qc, org, { type: "notification.upserted", notification: delivery, alert: false });
  applyNotificationEvent(qc, org, { type: "notification.removed", id: decision.id });

  assert.deepEqual(allItems(qc.getQueryData<NotificationPages>(alex)), [delivery]);
  assert.deepEqual(allItems(qc.getQueryData<NotificationPages>(mia)), [decision]);
  assert.deepEqual(qc.getQueryData(keys.notificationCount(org, "alex")), { unread: 0, waiting: 1 });
  assert.deepEqual(openTarget(delivery), {
    to: "/org/$orgId/threads/$threadId", params: { threadId: "goal" }, search: { m: "original-delivery" },
  });
  assert.equal(replyTarget(delivery), null);
  qc.clear();
});
