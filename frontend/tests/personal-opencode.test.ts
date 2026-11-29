import assert from "node:assert/strict";
import test from "node:test";
import { createHttpApi } from "../packages/client/src/api/http-client";
import type { PersonalOpenCodeSession, PersonalOpenCodeTurn } from "../packages/client/src/api/types";

test("OpenCode session creation, re-entry and messages target the owner's selected session", async () => {
  const baseUrl = "https://example.test";
  const orgId = "home";
  const id = "aa8dba88-1aa9-491f-85df-21625555cdf1";
  const otherId = "4a3b5f6a-8a56-424f-93f9-d9a102f522d1";
  const createdAt = "2026-11-29T12:00:00.000Z";
  const root = `/api/app/organizations/${orgId}/personal-opencode`;
  const path = `${root}/sessions/${id}`;
  const otherPath = `${root}/sessions/${otherId}`;
  const row: PersonalOpenCodeSession = {
    id, title: "First", createdAt, updatedAt: createdAt, running: false, nativeId: "ses_nativeOne",
  };
  const other = { ...row, id: otherId, title: "Second", nativeId: "ses_nativeTwo" };
  const first: PersonalOpenCodeTurn = {
    session: row, messages: [{ id: "1-user", role: "user", body: "first", createdAt }],
  };
  const second: PersonalOpenCodeTurn = {
    session: other, messages: [{ id: "2-user", role: "user", body: "second", createdAt }],
  };
  const followup = { body: "continue the first conversation", clientId: "first-followup" };
  const expected: [string, string, unknown, unknown][] = [
    ["GET", root, undefined, { status: "ready" }],
    ["GET", `${root}/sessions`, undefined, { sessions: [row] }],
    ["POST", `${root}/sessions`, { title: other.title }, other],
    ["GET", `${otherPath}/messages`, undefined, second],
    ["GET", `${path}/messages`, undefined, first],
    ["POST", `${path}/messages`, followup, first],
    ["GET", path, undefined, row],
    ["PATCH", path, { title: "Renamed" }, { ...row, title: "Renamed" }],
  ];
  const api = createHttpApi({ baseUrl, fetch: async (url, init) => {
    const request = expected.shift();
    assert.ok(request);
    const [method, pathname, body, response] = request;
    assert.equal(init.method, method);
    assert.equal(url, `${baseUrl}${pathname}`);
    assert.deepEqual(init.body ? JSON.parse(String(init.body)) : undefined, body);
    return Response.json(response);
  } }).personalOpenCode;

  assert.deepEqual(await api.status(orgId), { status: "ready" });
  assert.deepEqual(await api.sessions(orgId), [row]);
  assert.deepEqual(await api.create(orgId, other.title), other);
  assert.deepEqual(await api.messages(orgId, other.id), second);
  assert.deepEqual(await api.messages(orgId, row.id), first);
  assert.deepEqual(await api.send(orgId, row.id, followup), first);
  assert.deepEqual(await api.session(orgId, row.id), row);
  assert.equal((await api.rename(orgId, row.id, "Renamed")).title, "Renamed");
  assert.deepEqual(expected, []);
});
