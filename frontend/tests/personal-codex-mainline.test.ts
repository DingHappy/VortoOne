import assert from "node:assert/strict";
import test from "node:test";
import { createHttpApi } from "../packages/client/src/api/http-client";

test("the personal Codex preview requests only the selected project's baseline without changing status or review", async () => {
  const baseUrl = "https://example.test";
  const orgRoot = `${baseUrl}/api/app/organizations/home`;
  const paths: string[] = [];
  const api = createHttpApi({ baseUrl, fetch: async (url, init) => {
    assert.equal(init.method, "GET");
    paths.push(String(url));
    return Response.json(String(url).endsWith("?mainlineOnly=true") ? { mainline: "stable" } : {});
  } });
  await api.agents.personalCodexStatus("home");
  assert.deepEqual(await api.agents.personalCodexMainline("home", "my app"), { mainline: "stable" });
  await api.approvals.projectBranches("home", "my app");
  assert.deepEqual(paths, [
    `${orgRoot}/personal-codex-agent`,
    `${orgRoot}/projects/my%20app/branches?mainlineOnly=true`,
    `${orgRoot}/projects/my%20app/branches`,
  ]);
});
