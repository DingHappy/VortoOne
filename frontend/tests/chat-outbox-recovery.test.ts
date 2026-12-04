import assert from "node:assert/strict";
import test from "node:test";
import { MutationObserver, QueryClient } from "@tanstack/react-query";
import type { ApiClient } from "../packages/client/src/api/client";
import { ApiError, NetworkError } from "../packages/client/src/api/http";
import { keys } from "../packages/client/src/api/keys";
import { browserOutbox, outbox } from "../packages/client/src/api/outbox";
import { flushOutbox, messagesQuery, postMessageMutation } from "../packages/client/src/api/queries";
import type { Message } from "../packages/client/src/api/types";

const orgId = "home";
const channelId = "work";
const key = keys.messages(orgId, channelId);
const sender = (id = "owner", role = "owner") => ({ user: { id }, organizations: [{ id: orgId, role }] });
const disconnected = new NetworkError(new Error("connection cut after write"));
const prefix = "agentes.outbox";

function disk() {
  const records = new Map<string, string>();
  const area: Storage = {
    get length() { return records.size; },
    key: (pos) => [...records.keys()][pos] ?? null,
    getItem: (key) => records.get(key) ?? null,
    setItem: (key, value) => { records.set(key, value); },
    removeItem: (key) => { records.delete(key); },
    clear: () => records.clear(),
  };
  return { records, store: browserOutbox(() => area, prefix) };
}

function pending(clientId: string, body: string, owner = "owner"): Message {
  return {
    id: `local-${clientId}`, clientId, channelId, threadId: null, body,
    author: { type: "person", id: owner }, mentionedAgentIds: [], agentRunId: null,
    createdAt: new Date().toISOString(), local: "pending", meta: {},
  };
}

test("composer reserves before POST, then a fresh window replays the exact chat request", async () => {
  const { store, records } = disk();
  const first = new QueryClient();
  const reopened = new QueryClient();
  first.setQueryData(keys.me, sender());
  first.setQueryData(keys.authConfig, { chatRequestIdempotency: true });
  reopened.setQueryData(keys.me, sender());
  const clientId = "post-then-close";
  const meta = { openThread: true, replyTo: { messageId: "quote", excerpt: "context" }, artifacts: [{ id: "file", version: 1 }] };
  const local = { ...pending(clientId, "Preserve the exact request\n😊"), threadId: "topic", meta };
  const calls: unknown[][] = [];
  let draftCleared = false;
  let permitPost!: () => void;
  let answerLost!: () => void;
  let saved: Message | undefined;
  const postStarted = new Promise<void>((done) => { permitPost = done; });
  const loseAnswer = new Promise<void>((done) => { answerLost = done; });
  const post = async (...args: Parameters<ApiClient["chat"]["post"]>) => {
    calls.push(args);
    if (calls.length === 1) {
      assert.equal(draftCleared, true);
      assert.equal(records.size, 1);
      permitPost();
      await loseAnswer;
      // The server accepted the first POST; both attempts resolve the same persisted row.
      saved = { ...local, local: undefined, id: "server-message" };
      throw disconnected;
    }
    assert.ok(saved);
    return saved;
  };
  const api = {
    chat: { post, messages: async () => [] },
    account: { me: async () => sender(), authConfig: async () => ({ chatRequestIdempotency: true }) },
  } as unknown as ApiClient;
  const stop = outbox.keep(first, store);
  let stopRestored: (() => void) | undefined;
  const observer = new MutationObserver(first, postMessageMutation(api, first, orgId, channelId, { me: { id: "owner" } }));
  try {
    const sending = observer.mutate({ ...local, onReserved: () => {
      assert.equal(records.size, 1);
      draftCleared = true;
    } });
    const rejected = assert.rejects(sending, disconnected);
    await postStarted;
    assert.equal(await flushOutbox(api, first, orgId), false);
    assert.equal(calls.length, 1);
    // Drop the original process's memory while its answer is still in flight.
    stop();
    outbox.remove(clientId);
    answerLost();
    await rejected;

    stopRestored = outbox.keep(reopened, store);
    assert.equal(outbox.wasRecovered(clientId), true);
    const visible = await reopened.fetchQuery(messagesQuery(api, orgId, channelId));
    assert.equal(visible[0]?.body, local.body);
    assert.equal(visible[0]?.clientId, clientId);
    assert.equal(await flushOutbox(api, reopened, orgId), false);
    assert.deepEqual(calls, Array(2).fill([orgId, channelId, {
      body: local.body, clientId, threadId: "topic", replyTo: "quote", attachments: ["file"], openThread: true,
    }, "owner"]));
    assert.equal(records.size, 0);
  } finally {
    answerLost();
    observer.reset();
    outbox.remove(clientId);
    stopRestored?.();
    stop();
    first.clear();
    reopened.clear();
  }
});

test("a recovered member, old host, upgraded host with an older pending send, or interruption requires review", async () => {
  for (const [caseId, account, capability, steer, replaySafe] of [
    ["member", sender("member", "member"), true, undefined, true],
    ["legacy", sender(), undefined, undefined, true],
    ["upgraded", sender(), true, undefined, undefined],
    ["interrupt", sender(), true, "now", true],
  ] as const) {
    const { store, records } = disk();
    const qc = new QueryClient();
    const { id } = account.user;
    const message = { ...pending(caseId, "Review this send", id), local: "failed" as const };
    assert.equal(store.save?.({ orgId, message, steer, replaySafe }), true);
    qc.setQueryData(keys.me, account);
    let calls = 0;
    const api = {
      chat: { post: async () => { calls++; }, messages: async () => [] },
      account: { me: async () => account, authConfig: async () => ({ chatRequestIdempotency: capability }) },
    } as unknown as ApiClient;
    const stop = outbox.keep(qc, store);
    try {
      await qc.fetchQuery(messagesQuery(api, orgId, channelId));
      assert.equal(await flushOutbox(api, qc, orgId), false);
      assert.equal(calls, 0);
      assert.equal(qc.getQueryData<Message[]>(key)?.[0]?.sendFailure?.code, "message.send_unconfirmed");
      assert.equal(JSON.parse([...records.values()][0] ?? "null")?.refused, true);
      assert.equal(outbox.has(caseId), false);
    } finally {
      outbox.remove(caseId);
      stop();
      qc.clear();
    }
  }
});

test("a changed session cannot replay another sender's persisted draft", async () => {
  const { store, records } = disk();
  const qc = new QueryClient();
  const clientId = "other-account";
  store.save?.({ orgId, message: { ...pending(clientId, "Private text"), local: "failed" }, replaySafe: true });
  qc.setQueryData(keys.me, sender());
  const stop = outbox.keep(qc, store);
  let calls = 0;
  const api = {
    chat: { messages: async () => [], post: async () => { calls++; } },
    account: { me: async () => sender("new-account"), authConfig: async () => ({ chatRequestIdempotency: true }) },
  } as unknown as ApiClient;
  try {
    assert.equal(await flushOutbox(api, qc, orgId), false);
    assert.equal(calls, 0);
    qc.setQueryData(keys.me, sender("new-account"));
    const read = await qc.fetchQuery(messagesQuery(api, orgId, channelId));
    assert.deepEqual(read, []);
    assert.equal(records.size, 1);
  } finally {
    outbox.remove(clientId);
    stop();
    qc.clear();
  }
});

test("blocked local storage leaves the composer intact and starts no request", async () => {
  const qc = new QueryClient();
  const stop = outbox.keep(qc, browserOutbox(() => { throw new Error("storage denied"); }, prefix));
  let posted = false;
  let cleared = false;
  const api = { chat: { post: async () => { posted = true; } } } as unknown as ApiClient;
  const observer = new MutationObserver(qc, postMessageMutation(api, qc, orgId, channelId, { me: { id: "owner" } }));
  try {
    await assert.rejects(observer.mutate({ body: "Don't clear this", clientId: "no-disk", onReserved: () => { cleared = true; } }),
      (error: unknown) => error instanceof ApiError && error.code === "message.local_save_failed");
    assert.equal(cleared, false);
    assert.equal(posted, false);
    assert.equal(outbox.hasLocal("no-disk"), false);
  } finally {
    observer.reset();
    stop();
    qc.clear();
  }
});
