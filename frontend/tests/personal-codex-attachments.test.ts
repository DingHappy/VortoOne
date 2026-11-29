import assert from "node:assert/strict";
import test from "node:test";
import { MutationObserver, QueryClient } from "@tanstack/react-query";
import { createHttpApi } from "../packages/client/src/api/http-client";
import { keys } from "../packages/client/src/api/keys";
import { postMessageMutation } from "../packages/client/src/api/queries";
import type { Message } from "../packages/client/src/api/types";
import { artifactRefs } from "../packages/client/src/lib/artifacts";

const baseUrl = "https://example.test";
const uploadPath = `${baseUrl}/api/app/organizations/home/personal-codex-agent/local-codex/attachments`;
const chatPath = `${baseUrl}/api/app/organizations/home/channels/codex-dm/messages`;
const file = new File(["Quarterly test fixture"], "test.txt", { type: "text/plain" });

test("a personal Codex attachment uses the private upload and can be sent with no message text", async () => {
  const calls: string[] = [];
  const ref = { id: "private-attachment", version: 1, title: file.name };
  const message: Message = {
    id: "server-message",
    channelId: "codex-dm",
    threadId: null,
    author: { type: "person", id: "owner" },
    body: "",
    mentionedAgentIds: [],
    createdAt: "2026-11-29T12:00:00Z",
    meta: { artifacts: [ref] },
  };
  const api = createHttpApi({
    baseUrl,
    fetch: async (url, init) => {
      calls.push(url);
      assert.equal(init.method, "POST");
      if (url === uploadPath) {
        assert.ok(init.body instanceof FormData);
        const uploaded = init.body.get("file");
        assert.ok(uploaded instanceof File);
        assert.equal(uploaded.name, file.name);
        assert.equal(await uploaded.text(), await file.text());
        return Response.json(ref, { status: 201 });
      }
      assert.equal(url, chatPath);
      assert.deepEqual(JSON.parse(String(init.body)), {
        body: "",
        clientId: "attachment-only",
        attachments: [ref.id],
      });
      return Response.json(message, { status: 201 });
    },
  });
  const saved = await api.agents.uploadPersonalCodexAttachment("home", "local-codex", file);
  assert.deepEqual(saved, ref);
  const qc = new QueryClient();
  const observer = new MutationObserver(
    qc,
    postMessageMutation(api, qc, "home", "codex-dm", { me: { id: "owner" } }),
  );
  try {
    await observer.mutate({ body: "", clientId: "attachment-only", meta: { artifacts: [ref] } });
    const [sent] = qc.getQueryData<Message[]>(keys.messages("home", "codex-dm")) ?? [];
    assert.equal(sent?.id, message.id);
    assert.deepEqual(artifactRefs(sent?.meta), [ref]);
    assert.deepEqual(calls, [uploadPath, chatPath]);
  } finally {
    observer.reset();
    qc.clear();
  }
});

test("unavailable private attachment upload does not send the file to Drive", async () => {
  const calls: string[] = [];
  const api = createHttpApi({
    baseUrl,
    fetch: async (url) => {
      calls.push(url);
      return Response.json({ error: { code: "not_found", message: "Unknown route" } }, { status: 404 });
    },
  });
  await assert.rejects(api.agents.uploadPersonalCodexAttachment("home", "local-codex", file), /Unknown route/);
  assert.deepEqual(calls, [uploadPath]);
});
