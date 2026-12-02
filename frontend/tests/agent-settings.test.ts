import assert from "node:assert/strict";
import test from "node:test";
import { createHttpApi } from "../packages/client/src/api/http-client";
import { canEditAgentGroups } from "../packages/client/src/lib/agent-groups";
import { agentOnKey } from "../packages/client/src/lib/right-hand";
import type { Credential } from "../packages/client/src/api/types";

test("direct department editing requires both server support and permission", () => {
  const owner = { id: "workspace", name: "Workspace", role: "owner", permissions: ["manage_agents"] } as const;
  assert.equal(canEditAgentGroups({ ...owner, permissions: [...owner.permissions] }), false);
  assert.equal(canEditAgentGroups({ ...owner, permissions: [], directAgentGroupEdits: true }), false);
  assert.equal(canEditAgentGroups({ ...owner, permissions: [...owner.permissions], directAgentGroupEdits: true }), true);
});

test("connecting an endpoint selects its model through the supported Agent update", async () => {
  const calls: Array<{ url: string; method?: string; patch: unknown }> = [];
  const api = createHttpApi({
    fetch: async (url, init) => {
      calls.push({ url, method: init.method, patch: JSON.parse(String(init.body)) });
      return Response.json({});
    },
  });
  const key = {
    id: "cred-new",
    provider: "custom",
    endpoint: { style: "openai", baseURL: "https://endpoint.example", models: [{ id: "selected-model" }] },
  } satisfies Pick<Credential, "id" | "provider" | "endpoint">;

  await agentOnKey(api, "workspace", { id: "agent", brain: "model", model: "custom:cred-old:old-model" }, key, []);

  assert.deepEqual(calls, [{
    url: "/api/app/organizations/workspace/agents/agent",
    method: "PATCH",
    patch: { model: "custom:cred-new:selected-model" },
  }]);
});
