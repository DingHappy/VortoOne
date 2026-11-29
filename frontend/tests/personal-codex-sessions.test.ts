import assert from "node:assert/strict";
import test from "node:test";
import { createHttpApi } from "../packages/client/src/api/http-client";
import { keys } from "../packages/client/src/api/keys";
import { draftKeyOf } from "../packages/client/src/lib/composer-drafts";
import { codexSessionSearch, personalCodexDmForChannel } from "../packages/client/src/lib/personal-codex-sessions";

const baseUrl = "https://example.test";
const orgId = "home";
const agentId = "fe780893-92bf-4cf8-aa12-76f481feacd2";
const sessionId = "aa8dba88-1aa9-491f-85df-21625555cdf1";
const channelId = `codexdm_${agentId}_${sessionId}`;
const sessionRoot = `/api/app/organizations/${orgId}/personal-codex-agent/${agentId}`;

test("Codex session routes keep explicit IDs and recognize session-scoped message links", () => {
  assert.deepEqual(codexSessionSearch(undefined), {});
  assert.deepEqual(codexSessionSearch("default"), { sessionId: "default" });
  assert.deepEqual(codexSessionSearch(sessionId), { sessionId });
  assert.deepEqual(codexSessionSearch(null), { sessionId: "invalid" });
  assert.deepEqual(codexSessionSearch("missing"), { sessionId: "missing" });
  assert.deepEqual(personalCodexDmForChannel(channelId), { agentId, sessionId });
  assert.equal(personalCodexDmForChannel(`dm_${agentId}`), undefined);
  assert.equal(personalCodexDmForChannel(`${channelId}_extra`), undefined);
  assert.notDeepEqual(keys.messages(orgId, channelId), keys.messages(orgId, `dm_${agentId}`));
  assert.notEqual(draftKeyOf(channelId), draftKeyOf(`dm_${agentId}`));
});

test("Codex management, DM, handoff and upload all use the selected session", async () => {
  const expected: [string, string, unknown][] = [
    ["GET", `${sessionRoot}/sessions`, undefined],
    ["POST", `${sessionRoot}/sessions`, { title: "An isolated chat" }],
    ["PATCH", `${sessionRoot}/sessions/${sessionId}`, { title: "Renamed" }],
    ["PATCH", `${sessionRoot}/sessions/${sessionId}`, { archived: true }],
    ["POST", `/api/app/organizations/${orgId}/dms`, { agentId, sessionId }],
    ["GET", `${sessionRoot}/session?sessionId=${sessionId}`, undefined],
    ["POST", `${sessionRoot}/attachments?sessionId=${sessionId}`, "test.txt"],
    ["POST", `/api/app/organizations/${orgId}/dms`, { agentId }],
    ["GET", `${sessionRoot}/session`, undefined],
  ];
  const summary = { id: sessionId, title: "An isolated chat", archived: false, createdAt: null, updatedAt: null,
    threadId: null, running: false };
  const api = createHttpApi({ baseUrl, fetch: async (url, init) => {
    const entry = expected.shift();
    assert.ok(entry);
    const [method, path, body] = entry;
    assert.equal(init.method, method);
    assert.equal(url, `${baseUrl}${path}`);
    if (init.body instanceof FormData) {
      const attachment = init.body.get("file");
      assert.ok(attachment instanceof File);
      assert.equal(attachment.name, body);
      return Response.json({ id: "attachment" }, { status: 201 });
    }
    assert.deepEqual(init.body ? JSON.parse(String(init.body)) : undefined, body);
    if (path.endsWith("/sessions") && method === "GET") return Response.json({ sessions: [summary] });
    if (path.endsWith("/dms")) return Response.json({ channelId });
    return Response.json(summary);
  } });
  assert.deepEqual(await api.agents.personalCodexSessions(orgId, agentId), [summary]);
  assert.deepEqual(await api.agents.createPersonalCodexSession(orgId, agentId, "An isolated chat"), summary);
  await api.agents.updatePersonalCodexSession(orgId, agentId, sessionId, { title: "Renamed" });
  await api.agents.updatePersonalCodexSession(orgId, agentId, sessionId, { archived: true });
  assert.equal((await api.dms.open(orgId, { agentId, sessionId })).channelId, channelId);
  await api.agents.personalCodexSession(orgId, agentId, sessionId);
  await api.agents.uploadPersonalCodexAttachment(orgId, agentId, new File(["fixture"], "test.txt"), sessionId);
  await api.dms.open(orgId, { agentId });
  await api.agents.personalCodexSession(orgId, agentId);
  assert.deepEqual(expected, []);
});
