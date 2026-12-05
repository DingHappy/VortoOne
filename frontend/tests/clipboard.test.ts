import assert from "node:assert/strict";
import test from "node:test";
import { COPY_TEXT_FAILED, copyText } from "../apps/web/src/lib/clipboard";

test("copy confirms only a successful clipboard write and reports missing or refused access", async (t) => {
  const window = new EventTarget();
  const navigator: { clipboard?: Pick<Clipboard, "writeText"> } = {};
  for (const [key, value] of Object.entries({ window, navigator })) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { configurable: true, value });
    t.after(() => {
      if (previous) Object.defineProperty(globalThis, key, previous);
      else Reflect.deleteProperty(globalThis, key);
    });
  }
  let failures = 0;
  let confirmations = 0;
  window.addEventListener(COPY_TEXT_FAILED, () => failures++);
  const confirm = () => confirmations++;

  await copyText("a link", confirm);
  assert.equal(confirmations, 0);
  assert.equal(failures, 1);

  navigator.clipboard = {
    writeText: async () => {
      throw new Error("Clipboard refused");
    },
  };
  await copyText("a link", confirm);
  assert.equal(confirmations, 0);
  assert.equal(failures, 2);

  const copied: string[] = [];
  navigator.clipboard = {
    writeText: async (text) => {
      copied.push(text);
    },
  };
  await copyText("a link", confirm);
  assert.deepEqual(copied, ["a link"]);
  assert.equal(confirmations, 1);
  assert.equal(failures, 2);
});
