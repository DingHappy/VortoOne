import assert from "node:assert/strict";
import { test } from "node:test";
import { QueryClient } from "@tanstack/react-query";
import { readDraftBook } from "@vortoone/client/lib/composer-drafts";
import { STORAGE_KEYS } from "../apps/web/src/lib/storage";
import { outbox } from "../packages/client/src/api/outbox";

test("existing tabs retain unsent drafts, queued messages, and explicit logout", () => {
  const now = Date.now();
  const local = new Map([
    ["agentes.signedOut", "1"],
    ["agentes.drafts.person", JSON.stringify({ "channel:work": { text: "Unsent draft", at: now } })],
  ]);
  const message = { clientId: "local-message", channelId: "work", body: "Waiting to send", author: { id: "person" } };
  const session = new Map([["agentes.outbox", JSON.stringify([{ orgId: "home", message }])]]);

  assert.equal(local.get(STORAGE_KEYS.signedOut), "1");
  const raw = local.get(`${STORAGE_KEYS.composerDrafts}.person`) ?? null;
  assert.equal(readDraftBook(raw, now)["channel:work"]?.text, "Unsent draft");
  const stop = outbox.keep(new QueryClient(), {
    read: () => session.get(STORAGE_KEYS.outbox) ?? null,
    write: (value) => session.set(STORAGE_KEYS.outbox, value),
  });
  try {
    assert.deepEqual(outbox.of("home"), [message]);
  } finally {
    stop();
    outbox.remove(message.clientId);
  }
});
