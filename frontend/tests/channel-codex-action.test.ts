import assert from "node:assert/strict";
import test, { type TestContext } from "node:test";
import { Window } from "happy-dom";
import i18next from "i18next";
import React, { act, createElement } from "react";
import { createRoot } from "react-dom/client";
import { I18nextProvider } from "react-i18next";
import { ChannelCodexAction, useChannelCodexChoice } from "../apps/web/src/components/ChannelCodexAction";
import type { Agent, Message } from "../packages/client/src/api/types";
import { en } from "../packages/i18n/src/en";

const alex = { id: "a", name: "Alex", handle: "alex", personalCodex: true, writesCode: true } as Agent;
const lee = { ...alex, id: "b", name: "Lee", handle: "lee" };
const tutor = { ...alex, id: "c", name: "Tutor", handle: "tutor", writesCode: false };
const message = { author: { type: "agent", id: alex.id }, channelId: "dev", threadId: "t", id: "card" } as Message;

async function composer(t: TestContext) {
  const host = new Window({ url: "https://example.test" });
  const globals = { React, window: host, document: host.document, IS_REACT_ACT_ENVIRONMENT: true };
  const previous = Object.entries(globals).map(([key, value]) => {
    const before = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { configurable: true, value });
    return [key, before] as const;
  });
  const root = createRoot(host.document.body as unknown as HTMLElement);
  t.after(async () => {
    try {
      await act(async () => root.unmount());
      await host.happyDOM.close();
    } finally {
      for (const [key, descriptor] of previous) {
        if (descriptor) Object.defineProperty(globalThis, key, descriptor);
        else Reflect.deleteProperty(globalThis, key);
      }
    }
  });
  const i18n = i18next.createInstance();
  await i18n.init({ lng: "en", resources: { en: { translation: en } } });
  const scope: Parameters<typeof useChannelCodexChoice>[0] = {
    enabled: true, single: true, channelId: "dev", orgId: "org", threadId: "t", userId: "owner",
    draft: "@Alex fix this", agents: [alex, lee, tutor], people: [],
  };
  let saved: ReturnType<typeof useChannelCodexChoice>;
  function Header() {
    saved = useChannelCodexChoice(scope);
    return createElement(ChannelCodexAction, { choice: saved });
  }
  const update = (changes: Partial<typeof scope>, before?: () => void) => act(async () => {
    before?.();
    Object.assign(scope, changes);
    root.render(createElement(I18nextProvider, { i18n, children: createElement(Header) }));
  });
  await update({});
  const buttons = () => [...host.document.querySelectorAll("button")];
  return {
    update, choice: () => saved, buttons,
    click: (index: number) => act(async () => buttons()[index]!.click()),
  };
}

test("a project question stays read-only even when it says fix, and model selection is independent", async (t) => {
  const { choice, buttons, click, update } = await composer(t);
  const consult = { agentId: "a", intent: "consult" };
  assert.deepEqual(choice().override, consult);
  assert.deepEqual(buttons().map(b => [b.textContent, b.getAttribute("aria-pressed")]), [["Ask", "true"], ["Develop", "false"]]);
  await click(1);
  assert.equal(buttons()[1]?.getAttribute("aria-pressed"), "true");
  assert.deepEqual(choice().override, { agentId: "a", intent: "develop" });
  const model = { model: "gpt-6.2-sol", effort: "xhigh" };
  await act(async () => choice().setModel(model));
  await click(0);
  assert.deepEqual(choice().override, { ...consult, ...model });
  await act(async () => choice().setModel());
  assert.deepEqual(choice().override, consult);
  await click(1);
  await update({ threadId: "other" });
  assert.deepEqual(choice().override, consult);
  await click(1);
  await update({ draft: "@lee" });
  assert.deepEqual(choice().override, { agentId: "b", intent: "consult" });
  await click(1);
  await act(async () => choice().reset());
  assert.equal(choice().intent, "consult");
  await update({ draft: "@tutor" });
  assert.equal(choice().override, undefined);
  assert.equal(buttons().length, 0);
  await act(async () => choice().setModel(model));
  assert.deepEqual(choice().override, { agentId: "c", ...model });
  await update({ draft: "@alex", enabled: false });
  assert.equal(choice().override, undefined);
  assert.equal(buttons().length, 0);
});

test("requesting changes preselects development only for a new draft quoting the same delivery", async (t) => {
  const { choice, update } = await composer(t);
  const prepare = () => choice().prepareRevision("alex", message);
  await update({ draft: "" });
  await update({ draft: "@alex ", quoteId: "card" }, prepare);
  assert.equal(choice().intent, "develop");
  await update({ draft: "@alex please fix" });
  assert.equal(choice().intent, "develop");
  await update({ quoteId: undefined });
  assert.equal(choice().intent, "consult");
  await update({ quoteId: "card" }, prepare);
  assert.equal(choice().intent, "consult");
  await update({ draft: "", quoteId: undefined });
  await update({ draft: "@alex ", quoteId: "other-card" }, prepare);
  assert.equal(choice().intent, "consult");
});

test("a second recipient cannot silently turn a consultation into a write-enabled assignment", async (t) => {
  const { choice, update, click, buttons } = await composer(t);
  await update({ draft: "@alex @lee discuss" });
  assert.equal(choice().override, undefined);
  assert.equal(choice().blocked, true);
  assert.equal(buttons().length, 1);
  await click(0);
  assert.equal(choice().blocked, false);
  await update({ draft: "@alex @tutor discuss" });
  assert.equal(choice().blocked, true);
  await update({ draft: "@alex discuss" });
  assert.equal(choice().blocked, false);
  assert.equal(choice().intent, "consult");
  await update({ draft: "@tutor @user" });
  assert.equal(choice().blocked, false);
  assert.equal(buttons().length, 0);
});

test("only live local mentions wait for the first roster request and recover when it settles", async (t) => {
  const { choice, update } = await composer(t);
  await update({ loadingRoster: true, agents: [] });
  assert.equal(choice().blocked, true);
  for (const draft of ["Hello", "email@alex", "`@alex`"]) {
    await update({ draft });
    assert.equal(choice().blocked, false);
  }
  await update({ draft: "@alex look", enabled: false });
  assert.equal(choice().blocked, false);
  await update({ enabled: true, loadingRoster: false, agents: [alex] });
  assert.deepEqual(choice().override, { agentId: "a", intent: "consult" });
  assert.equal(choice().blocked, false);
});
