import assert from "node:assert/strict";
import test from "node:test";
import { MutationObserver, QueryClient } from "@tanstack/react-query";
import type { ApiClient } from "../packages/client/src/api/client";
import { NetworkError } from "../packages/client/src/api/http";
import { keys } from "../packages/client/src/api/keys";
import { outbox } from "../packages/client/src/api/outbox";
import { flushOutbox, postMessageMutation } from "../packages/client/src/api/queries";

for (const override of [
  { agentId: "a", model: "gpt-6.3-astra", effort: "high" },
  { agentId: "a", intent: "consult" },
  { agentId: "a", intent: "develop", model: "gpt-6.2-sol", effort: "xhigh" },
] as const) test(`unsent ${"intent" in override ? override.intent : "model"} survives reconnect only for its own message`, async () => {
  const org = "channel-codex";
  const actor = { id: "owner" };
  const me = { user: actor, organizations: [{ id: org, role: "owner" }] };
  const config = { chatRequestIdempotency: true };
  const sent: Parameters<ApiClient["chat"]["post"]>[2][] = [];
  const offline = new NetworkError(new Error("offline"));
  const api = {
    chat: { post: async (_org: string, channelId: string, input: typeof sent[number]) => {
      sent.push(input);
      if (sent.length === 1) throw offline;
      return { id: input.clientId, channelId, body: input.body, clientId: input.clientId, threadId: input.threadId,
        author: { type: "person", id: actor.id }, mentionedAgentIds: ["a"], agentRunId: null, createdAt: new Date().toISOString() };
    } },
    account: { me: async () => me, authConfig: async () => config },
  } as unknown as ApiClient;
  const qc = new QueryClient();
  qc.setQueryData(keys.me, me);
  qc.setQueryData(keys.authConfig, config);
  const mutation = new MutationObserver(qc, postMessageMutation(api, qc, org, "ch_dev", { me: actor, member: false }));
  const input = { body: "@alex fix", clientId: "once-choice", threadId: "t",
    codexOverride: override };
  try {
    await assert.rejects(mutation.mutate(input), offline);
    await flushOutbox(api, qc, org);
    assert.deepEqual(sent, [input, input]);
    await mutation.mutate({ body: "@alex next", clientId: "default-choice" });
    assert.equal("codexOverride" in sent[2]!, false);
  } finally {
    outbox.remove(input.clientId);
    outbox.remove("default-choice");
    mutation.reset();
    qc.clear();
  }
});
