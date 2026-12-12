import assert from "node:assert/strict";
import test from "node:test";
import { createHttpApi } from "../packages/client/src/api/http-client.ts";
import type { CodexEventBatch, CodexSessionEvent } from "../packages/client/src/api/types.ts";
import { codexEnterAction, codexTimeline, contiguousCodexEvents, mergeCodexEvents } from "../packages/client/src/lib/codex-session-events.ts";

const scope = { orgId: "org", agentId: "alex", sessionId: "session" };

test("private commands and stream use the exact session and the authenticated transport", async () => {
  const requests: [string, RequestInit][] = [];
  const event = { events: [{ seq: 8, type: "input", params: { text: "同一轮" } }], lastSeq: 8, reset: false };
  const output = new TextEncoder().encode(`id: 8\r\ndata: ${JSON.stringify(event)}\r\n\r\n`);
  const api = createHttpApi({
    headers: () => ({ authorization: "fixture" }),
    fetch: async (url, options) => {
      requests.push([url, options]);
      if (url.includes("/events?")) {
        return new Response(new ReadableStream({ start(stream) {
          for (let i = 0; i < output.length; i++) stream.enqueue(output.subarray(i, i + 1));
          stream.close();
        } }), { headers: { "content-type": "text/event-stream; charset=utf-8" } });
      }
      return Response.json({ commandId: "same-id", action: "steer", status: "accepted", turnId: "r" });
    },
  });
  const command = { commandId: "same-id", action: "steer", expectedControlEpoch: 4, expectedTurnId: "r",
    input: [{ type: "text", text: "同一轮" }] } as const;
  await api.agents.codexCommand(scope, { ...command, input: [...command.input] });
  await api.agents.codexCommandReceipt(scope, command.commandId);
  const batches: CodexEventBatch[] = [];
  await api.agents.streamCodexEvents(scope, 7, (batch) => batches.push(batch), new AbortController().signal);
  const session = "/api/app/organizations/org/personal-codex-agent/alex/sessions/session";
  assert.deepEqual(requests.map(([url, request]) => [url, request.method, (request.headers as Record<string, string>).authorization]), [
    [`${session}/commands`, "POST", "fixture"], [`${session}/commands/same-id`, "GET", "fixture"],
    [`${session}/events?after=7`, "GET", "fixture"],
  ]);
  assert.deepEqual(JSON.parse(requests[0]?.[1].body as string), command);
  assert.equal(requests[2]?.[1].cache, "no-store");
  assert.deepEqual(batches, [event]);
});

test("local history and live control share one opaque reference without an Agent", async () => {
  const external = { orgId: "org", source: "local", ref: "opaque.history_ref" } as const;
  const requests: { path: URL; method?: string; body?: unknown; auth?: string; cache?: string }[] = [];
  const api = createHttpApi({
    headers: () => ({ authorization: "native-owner" }),
    fetch: async (url, request) => {
      requests.push({
        path: new URL(url, "http://localhost"),
        method: request.method,
        body: request.body ? JSON.parse(String(request.body)) : undefined,
        auth: (request.headers as Record<string, string>).authorization,
        cache: request.cache,
      });
      if (url.includes("/events?")) {
        return new Response('data: {"events":[],"lastSeq":8,"reset":false}\n\n',
          { headers: { "content-type": "text/event-stream" } });
      }
      return Response.json({});
    },
  });
  const { personalCodexExternal: native, agents } = api;
  await native.status("org");
  await native.connect("org");
  await native.sessions("org", { project: "Billing docs", cursor: "list+cursor" });
  await native.history(external, "history+cursor");
  await native.transition(external, "continue", { commandId: "continue-id", sourceVersion: "original-version" });
  await agents.codexRuntime(external);
  await agents.codexHistory(external, 4);
  await agents.streamCodexEvents(external, 8, () => {}, new AbortController().signal);
  const command = { action: "steer", commandId: "steer-id", expectedControlEpoch: 3, expectedTurnId: "running-turn",
    input: [{ type: "text", text: "Add a focused test" }] } as const;
  await agents.codexCommand(external, { ...command, input: [...command.input] });
  await agents.codexCommandReceipt(external, command.commandId);
  await native.transition(external, "return-to-codex", { commandId: "return-id" });

  const base = "/api/app/organizations/org/personal-codex/external";
  const session = `/sessions/${external.ref}`;
  assert.deepEqual(requests.map(({ path, method, auth }) => [path.pathname.slice(base.length), method, auth]), [
    ["", "GET", "native-owner"], ["/connect", "POST", "native-owner"], ["/sessions", "GET", "native-owner"],
    [`${session}/history`, "GET", "native-owner"], [`${session}/continue`, "POST", "native-owner"],
    [`${session}/runtime`, "GET", "native-owner"], [`${session}/control-history`, "GET", "native-owner"],
    [`${session}/events`, "GET", "native-owner"], [`${session}/commands`, "POST", "native-owner"],
    [`${session}/commands/steer-id`, "GET", "native-owner"], [`${session}/return-to-codex`, "POST", "native-owner"],
  ]);
  assert.ok(requests.every(({ path }) => path.pathname.startsWith(base)));
  assert.deepEqual(Object.fromEntries(requests[2]!.path.searchParams), { cursor: "list+cursor", project: "Billing docs" });
  assert.deepEqual(Object.fromEntries(requests[3]!.path.searchParams), { cursor: "history+cursor" });
  assert.deepEqual(requests[4]?.body, { commandId: "continue-id", sourceVersion: "original-version" });
  assert.equal(requests[7]?.cache, "no-store");
  assert.deepEqual(requests[8]?.body, command);
  assert.deepEqual(requests[10]?.body, { commandId: "return-id" });
});

test("an external Work-only link sends a private reference and no native transcript or agent", async () => {
  const external = { orgId: "org", source: "local", ref: "opaque.history_ref" } as const;
  const link = { commandId: "link-id", sourceVersion: "version", work: {
    issueId: "issue", channelId: "channel", threadId: "topic", messageId: "message",
  } };
  const path = `/api/app/organizations/org/personal-codex/external/sessions/${external.ref}/association`;
  const api = createHttpApi({ fetch: async (url, request) => {
    if (request.method === "POST") {
      assert.equal(url, path);
      assert.deepEqual(JSON.parse(String(request.body)), link);
      return Response.json({ association: { work: link.work, linkedAt: "2026-12-11T10:10:00Z" } });
    }
    assert.equal(request.method, "DELETE");
    assert.equal(url, `${path}?commandId=unlink-id`);
    assert.equal(request.body, undefined);
    return Response.json({ association: null });
  } });
  assert.deepEqual((await api.personalCodexExternal.link(external, link)).association.work, link.work);
  assert.equal((await api.personalCodexExternal.unlink(external, "unlink-id")).association, null);
});

test("event replay detects gaps and final items replace temporary output once", () => {
  const itemId = "item";
  const turnId = "turn";
  const events: CodexSessionEvent[] = [
    { seq: 3, type: "input", turnId, params: { text: "same turn" } },
    { seq: 4, type: "item/agentMessage/delta", turnId, itemId, params: { delta: "temporary text" } },
    { seq: 5, type: "item/completed", turnId, params: { item: { id: itemId, type: "agentMessage", text: "final" } } },
    { seq: 6, type: "item/agentMessage/delta", turnId, itemId, params: { delta: "late" } },
    { seq: 7, type: "item/completed", turnId, params: { item: { id: "private", type: "reasoning", text: "hidden" } } },
    { seq: 8, type: "turn/completed", turnId, params: { turn: { id: turnId, status: "interrupted" } } },
  ];
  assert.deepEqual(contiguousCodexEvents({ events, lastSeq: 8, reset: false }, 4), events.slice(2));
  assert.equal(contiguousCodexEvents({ events: events.slice(2), lastSeq: 8, reset: false }, 3), null);
  assert.equal(contiguousCodexEvents({ events, lastSeq: 8, reset: true }, 3), null);
  assert.deepEqual(codexTimeline(mergeCodexEvents(events.slice(0, 4), events)).map(({ kind, text, status }) =>
    [kind, text, status]), [["user", "same turn", undefined], ["assistant", "final", undefined], ["turn", "", "interrupted"]]);
});

test("dismissal sends only the selected Work request and revision to its private session", async () => {
  const version = "a".repeat(64);
  const api = createHttpApi({ fetch: async (url, request) => {
    assert.equal(url, "/api/app/organizations/org/personal-codex-agent/alex/sessions/session/work-requests/origin/dismiss");
    assert.equal(request.method, "POST");
    assert.deepEqual(JSON.parse(request.body as string), { workVersion: version });
    return new Response(null, { status: 204 });
  } });
  await api.agents.dismissCodexWorkRequest(scope, "origin", version);
});

test("Work submission sends the explicit summary and frozen revision using the private Session endpoint", async () => {
  const path = "/api/app/organizations/org/personal-codex-agent/alex/sessions/session/work-submission";
  const work = { id: "work-42", number: 42, title: "Refund fixes", version: "a".repeat(64) };
  const delivery = { id: "delivery-2", branch: "local/private-run", head: "b".repeat(40), files: ["refund.py"] };
  const current = { taskId: "public-review", revision: 1, state: "rework_requested", requestedChanges: "Cover retries" };
  const receipt = { issueId: work.id, issueNumber: work.number, taskId: current.taskId, revision: 2, state: "in_review" };
  const api = createHttpApi({
    headers: () => ({ authorization: "owner-proof" }),
    fetch: async (url, request) => {
      assert.equal(url, path);
      assert.equal((request.headers as Record<string, string>).authorization, "owner-proof");
      if (request.method === "GET") {
        assert.equal(request.body, undefined);
        return Response.json({ work, delivery, current, canSubmit: true });
      }
      assert.equal(request.method, "POST");
      assert.deepEqual(JSON.parse(String(request.body)), {
        commandId: "owner-confirmation", workVersion: work.version, expectedTaskId: current.taskId,
        expectedRevision: current.revision, deliveryId: delivery.id, summary: "Added retry coverage",
      });
      return Response.json(receipt);
    },
  });
  const preview = await api.agents.codexWorkSubmission(scope);
  assert.equal(preview.current?.requestedChanges, "Cover retries");
  assert.equal(preview.delivery?.branch, "local/private-run");
  assert.deepEqual(await api.agents.submitCodexWork(scope, {
    commandId: "owner-confirmation", workVersion: preview.work.version, expectedTaskId: preview.current!.taskId,
    expectedRevision: preview.current!.revision, deliveryId: preview.delivery!.id, summary: "Added retry coverage",
  }), receipt);
});

test("the composer honors IME, Shift Enter, and the exact current turn", () => {
  const key = { key: "Enter", keyCode: 13, shiftKey: false, isComposing: false, ctrlKey: false, metaKey: false };
  assert.equal(codexEnterAction(key, "idle"), "send");
  assert.equal(codexEnterAction(key, "running"), "enqueue");
  assert.equal(codexEnterAction({ ...key, metaKey: true }, "running"), "steer");
  assert.equal(codexEnterAction({ ...key, ctrlKey: true }, "waiting"), null);
  assert.equal(codexEnterAction({ ...key, shiftKey: true }, "running"), null);
  assert.equal(codexEnterAction({ ...key, isComposing: true }, "running"), null);
  assert.equal(codexEnterAction({ ...key, keyCode: 229 }, "running"), null);
  assert.equal(codexEnterAction(key, "offline"), null);
});
