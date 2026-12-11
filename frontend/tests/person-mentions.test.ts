import assert from "node:assert/strict";
import test from "node:test";
import { MutationObserver, QueryClient } from "@tanstack/react-query";
import { tokenizeBody } from "../apps/web/src/chat/body";
import { notificationsSearch } from "../apps/web/src/lib/push-open";
import type { ApiClient } from "../packages/client/src/api/client";
import { NetworkError } from "../packages/client/src/api/http";
import { createHttpApi } from "../packages/client/src/api/http-client";
import { keys } from "../packages/client/src/api/keys";
import { outbox } from "../packages/client/src/api/outbox";
import { flushOutbox, postMessageMutation } from "../packages/client/src/api/queries";
import type { AppNotification, Message, PersonRequestIntent } from "../packages/client/src/api/types";
import { readDraftBook, withDraft } from "../packages/client/src/lib/composer-drafts";
import { openTarget, replyTarget } from "../packages/client/src/lib/notifications";
import { personalProxyOf } from "../packages/client/src/lib/personal-proxy";

test("person request replies target the exact original and older notifications stay compatible", () => {
  const item = {
    kind: "mention", source: { channelId: "payments", threadId: "refunds", messageId: "request" },
    request: {
      id: "receipt", kind: "decision", state: "pending", revision: 1, allowedActions: ["reply"],
      source: { channelId: "payments", threadId: "refunds", messageId: "request" },
    },
  } satisfies Pick<AppNotification, "kind" | "source" | "request"> as AppNotification;
  assert.deepEqual(replyTarget(item), {
    kind: "message", channelId: "payments", threadId: "refunds", replyTo: "request",
  });
  assert.deepEqual(openTarget(item), {
    to: "/org/$orgId/threads/$threadId", params: { threadId: "refunds" }, search: { m: "request" },
  });
  assert.deepEqual(replyTarget({ ...item, request: undefined }), {
    kind: "message", channelId: "payments", threadId: "refunds",
  });
  assert.deepEqual(notificationsSearch({ request: "notice-123" }), { request: "notice-123" });
  assert.deepEqual(notificationsSearch({ request: "../private" }), {});
});

test("a request draft retains its explicit target and typed dotted names stay whole", () => {
  const intent = { personId: "p-1", handle: "alex", label: "Alex", kind: "decision", workRef: "refunds" } as const;
  const book = withDraft({}, "channel:payments", "@alex Can we commit?", 100, undefined, undefined, intent);
  assert.deepEqual(readDraftBook(JSON.stringify(book), 150)["channel:payments"]?.personRequest, intent);
  assert.deepEqual(tokenizeBody("alex@example.com @alex.Backend @alex."), [
    { type: "text", text: "alex@example.com @alex.Backend " },
    { type: "mention", handle: "alex" },
    { type: "text", text: "." },
  ]);
});

test("a member's pending request reconnects with the same typed payload and stable client id", async () => {
  const orgId = "mention-home";
  const channelId = "payments";
  const me = { user: { id: "sender" }, organizations: [{ id: orgId, role: "member" }] };
  const config = { chatRequestIdempotency: true, personMentions: true };
  const personRequests: PersonRequestIntent[] = [{ personId: "alex", kind: "help", workRef: "refunds" }];
  const calls: Parameters<ApiClient["chat"]["post"]>[] = [];
  const offline = new NetworkError(new Error("offline"));
  const api = {
    chat: {
      post: async (...args: Parameters<ApiClient["chat"]["post"]>) => {
        calls.push(args);
        if (calls.length === 1) throw offline;
        return {
          id: "posted", channelId, threadId: null, author: { type: "person", id: me.user.id },
          body: args[2].body, mentionedAgentIds: [], agentRunId: null,
          createdAt: "2026-12-11T00:00:00Z", clientId: args[2].clientId,
        } satisfies Message;
      },
    },
    account: { me: async () => me, authConfig: async () => config },
  } as unknown as ApiClient;
  const queries = new QueryClient();
  queries.setQueryData(keys.me, me);
  queries.setQueryData(keys.authConfig, config);
  const mutation = new MutationObserver(queries, postMessageMutation(api, queries, orgId, channelId, {
    me: me.user, member: true,
  }));
  const clientId = "offline-mention";
  try {
    await assert.rejects(mutation.mutate({ body: "@alex Please check the refund", clientId, personRequests }), offline);
    assert.equal(outbox.has(clientId), true);
    assert.equal(await flushOutbox(api, queries, orgId), false);
    assert.deepEqual(calls[0], calls[1]);
    assert.deepEqual(calls[1]?.[2].personRequests, personRequests);
    assert.equal(outbox.hasLocal(clientId), false);
  } finally {
    outbox.remove(clientId);
    mutation.reset();
    queries.clear();
  }
});

test("drafting and work progress use distinct authenticated requests", async () => {
  const requests: { url: string; method: string; headers: Headers; body: unknown; signal?: AbortSignal | null }[] = [];
  const api = createHttpApi({
    fetch: async (url, options) => {
      requests.push({
        url: String(url), method: options?.method ?? "GET", headers: new Headers(options?.headers),
        body: typeof options?.body === "string" ? JSON.parse(options.body) : undefined, signal: options?.signal,
      });
      return Response.json({});
    },
  });
  const controller = new AbortController();
  await api.notifications.prepareMentionReply("home", "private/id", controller.signal);
  await api.chat.setWorkProgressPolicy("home", "payments", "work/1", {
    enabled: true, expectedRevision: 2, days: 7,
  }, "alex");
  await api.chat.askWorkProgress("home", "payments", "work/1", {
    personId: "alex", clientId: "one-client-id",
  }, "mia");
  const [draft, policy, progress] = requests;
  assert.equal(draft?.url, "/api/app/organizations/home/mention-requests/private%2Fid/draft");
  assert.equal(draft?.signal, controller.signal);
  assert.equal(policy?.method, "PUT");
  assert.equal(policy?.url, "/api/app/organizations/home/channels/payments/work/work%2F1/progress-policy");
  assert.equal(policy?.headers.get("x-vortoone-expected-author-id"), "alex");
  assert.deepEqual(policy?.body, { enabled: true, expectedRevision: 2, days: 7 });
  assert.equal(progress?.url, "/api/app/organizations/home/channels/payments/work/work%2F1/progress-query");
  assert.equal(progress?.headers.get("x-vortoone-expected-author-id"), "mia");
  assert.deepEqual(progress?.body, { personId: "alex", clientId: "one-client-id" });
});

test("the proxy badge requires a structured source and its dedicated agent identity", () => {
  const personalProxy = {
    onBehalfOfUserId: "alex", onBehalfOfName: "Alex", workRef: "refunds", recordedAt: "2026-12-11T00:00:00Z",
    source: { channelId: "payments", messageId: "work-source", threadId: "refunds-thread" },
  };
  const message = {
    channelId: "payments",
    meta: { personalProxy },
    author: { type: "agent", id: "personal-proxy:alex" } as const,
  };
  assert.deepEqual(personalProxyOf(message), personalProxy);
  assert.equal(personalProxyOf({ ...message, author: { type: "person", id: "alex" } }), null);
  assert.equal(personalProxyOf({ ...message, author: { type: "agent", id: "support" } }), null);
  assert.equal(personalProxyOf({ ...message, channelId: "other" }), null);
});
