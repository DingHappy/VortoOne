import assert from "node:assert/strict";
import test from "node:test";
import { createHttpApi } from "../packages/client/src/api/http-client";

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
