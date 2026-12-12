import assert from "node:assert/strict";
import test from "node:test";
import { createHttpApi } from "../packages/client/src/api/http-client";

test("previewing the delivery is read-only and both publication paths send the exact confirmation", async () => {
  const root = "https://example.test/api/app/organizations/home";
  const branch = "vorto/team-example";
  const confirmation = "6".repeat(64);
  const calls: unknown[] = [];
  const api = createHttpApi({
    baseUrl: "https://example.test",
    fetch: async (url, init) => {
      calls.push([init.method, String(url), init.body ? JSON.parse(String(init.body)) : null]);
      return Response.json({ branch, mode: "local_merge", base: "dev", head: "a".repeat(40), confirmation });
    },
  });
  const plan = await api.approvals.deliveryPlan("home", "my app", branch);
  assert.equal(plan.mode, "local_merge");
  assert.equal(calls.length, 1);
  await api.approvals.mergeProjectBranch("home", "my app", branch, plan.confirmation);
  await api.artifacts.publishDelivery("home", "room", "card", plan.confirmation);
  assert.deepEqual(calls, [
    ["GET", `${root}/projects/my%20app/branches?deliveryBranch=vorto%2Fteam-example`, null],
    ["POST", `${root}/projects/my%20app/merge`, { branch, confirmation }],
    ["POST", `${root}/channels/room/delivery-cards/card/publish`, { confirmation }],
  ]);
});
