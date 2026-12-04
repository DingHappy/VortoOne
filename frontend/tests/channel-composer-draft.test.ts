import assert from "node:assert/strict";
import test, { type TestContext } from "node:test";
import { Window } from "happy-dom";
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";
import { readComposerDraft, useComposerDraft, writeComposerDraft } from "../apps/web/src/hooks/useComposerDraft";

async function openComposer(t: TestContext) {
  const host = new Window({ url: "https://example.test" });
  const globals = { window: host, document: host.document, localStorage: host.localStorage, IS_REACT_ACT_ENVIRONMENT: true };
  const previous = Object.entries(globals).map(([key, value]) => {
    const descriptor = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
    return [key, descriptor] as const;
  });
  let draft: ReturnType<typeof useComposerDraft>;
  function Composer() {
    draft = useComposerDraft("owner", "channel:general");
    return null;
  }
  const root = createRoot(host.document.body as unknown as HTMLElement);
  const show = async () => act(async () => root.render(createElement(Composer)));
  const leave = async () => act(async () => root.render(null));
  const reopen = async () => {
    await leave();
    await show();
  };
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
  await show();
  return { leave, show, reopen, current: () => draft };
}

test("an unsent mission reply keeps its destination on reopening, and a stale completion does not clear later work", async (t) => {
  const { reopen, current } = await openComposer(t);
  const first = { missionId: "task-a", label: "First task" };
  await act(async () => {
    current()[2].update(() => ({ text: "A response for the task", missionReply: first }));
  });
  const abandoned = current()[2];
  await reopen();
  assert.equal(current()[0], "A response for the task");
  assert.deepEqual(current()[2].value.missionReply, first);

  const submitted = current()[2].value;
  const second = { missionId: "task-b", label: "Second task" };
  await act(async () => {
    current()[1]("Newer draft");
    current()[2].update((previous) => ({ ...previous, missionReply: second }));
    current()[2].clearIfCurrent(submitted);
    abandoned.clearIfCurrent(abandoned.value);
  });
  assert.deepEqual(current()[2].value, { text: "Newer draft", missionReply: second });
  await reopen();
  assert.equal(current()[0], "Newer draft");
  assert.deepEqual(current()[2].value.missionReply, second);
});

test("a confirmed upload or send clears only the exact draft that was submitted", async (t) => {
  const { reopen, current } = await openComposer(t);
  await act(async () => {
    current()[2].update(() => ({ text: "First", missionReply: { missionId: "task", label: "Task" } }));
  });
  const submitted = current()[2].value;
  await act(async () => current()[2].clearIfCurrent(submitted));
  assert.equal(current()[0], "");
  assert.equal(current()[2].value.missionReply, undefined);
  await reopen();
  assert.equal(readComposerDraft("owner", "channel:general"), undefined);

  await act(async () => current()[1]("Long draft while converting"));
  const converting = current()[2].value;
  await act(async () => {
    current()[1]("Changed during upload");
    current()[2].clearIfCurrent(converting);
  });
  assert.equal(current()[0], "Changed during upload");
});

test("a mission confirmation after navigation clears the unchanged saved and reopened draft", async (t) => {
  const { reopen, current } = await openComposer(t);
  await act(async () => current()[2].update(() => ({
    text: "Already delivered",
    missionReply: { missionId: "task", label: "Task" },
  })));
  const sender = current()[2];
  await reopen();
  assert.equal(current()[0], "Already delivered");
  await act(async () => sender.confirmSend(sender.value));
  assert.equal(current()[0], "");
  assert.equal(current()[2].value.missionReply, undefined);
  assert.equal(readComposerDraft("owner", "channel:general"), undefined);
});

test("a confirmation from a closed composer preserves an independently saved reply", async (t) => {
  const { leave, show, current } = await openComposer(t);
  await act(async () => current()[2].update(() => ({
    text: "Original",
    missionReply: { missionId: "task-a", label: "First task" },
  })));
  const sender = current()[2];
  await leave();

  const later = { text: "Edited elsewhere", missionReply: { missionId: "task-b", label: "Second task" } };
  writeComposerDraft("owner", "channel:general", later);
  await act(async () => sender.confirmSend(sender.value));
  await show();
  assert.deepEqual(current()[2].value, later);
});

test("retrying the same mission reply after reopening uses its original send identity", async (t) => {
  const { reopen, current } = await openComposer(t);
  await act(async () => current()[2].update(() => ({
    text: "Task update",
    missionReply: { missionId: "target", label: "Task" },
  })));
  let clientId: string | undefined;
  await act(async () => {
    clientId = current()[2].prepareMissionSend().missionSendId;
  });
  assert.ok(clientId);
  assert.equal(readComposerDraft("owner", "channel:general")?.missionSendId, clientId);
  await reopen();
  await act(async () => {
    assert.equal(current()[2].prepareMissionSend().missionSendId, clientId);
    current()[1]("Edited task update");
    assert.notEqual(current()[2].prepareMissionSend().missionSendId, clientId);
  });
});
