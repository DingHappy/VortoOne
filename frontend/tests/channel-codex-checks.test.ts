import assert from "node:assert/strict";
import { after, test } from "node:test";
import type { ChannelCodexReceipt } from "../packages/client/src/api/types";
import { en } from "../packages/i18n/src/en";
import i18next from "i18next";
import React, { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { I18nextProvider } from "react-i18next";

// The root test runner transpiles web JSX with the classic transform.
const previous = Object.getOwnPropertyDescriptor(globalThis, "React");
Object.defineProperty(globalThis, "React", { configurable: true, value: React });
after(() => {
  if (previous) Object.defineProperty(globalThis, "React", previous);
  else Reflect.deleteProperty(globalThis, "React");
});
const { ChannelCodexChecks } = await import("../apps/web/src/components/ChannelCodexChecks");
const i18n = i18next.createInstance();
await i18n.init({ lng: "en", resources: { en: { translation: en } } });

function render(fields: Partial<ChannelCodexReceipt>) {
  const receipt: ChannelCodexReceipt = {
    threadId: "private-session", head: "abcdef", base: "123456",
    model: "private-model", reasoningEffort: "high", patch: "", truncated: false, verified: null,
    ...fields,
  };
  return renderToStaticMarkup(createElement(I18nextProvider, {
    i18n, children: createElement(ChannelCodexChecks, { receipt }),
  }));
}

test("the collapsed summary shows the scope and hunk totals without the private session or patch", () => {
  const html = render({
    verified: true, verifyCommand: "node --test sample.test.ts", verifyOutput: "3 passed, 1 skipped",
    files: ["sample.test.ts"],
    patch: "diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1 +1,2 @@\n-secret\n+++secret\n+deleted file mode 100644",
  });
  assert.match(html, /Selected checks passed/);
  assert.match(html, /node --test sample.test.ts/);
  assert.match(html, /3 passed, 1 skipped/);
  assert.match(html, /1 file changed/);
  assert.match(html, /\+2 −1/);
  assert.doesNotMatch(html, /secret|private-|deletes files/);
});

test("failed checks and partial previews show actionable warnings and no misleading line totals", () => {
  const html = render({
    verified: false, verifyOutput: "<bad>", truncated: true, files: ["a", "b", "c"],
    patch: "diff --git a/a b/a\ndeleted file mode 100644\n@@ -1 +0 @@\n-a\ndiff --git a/b b/b\n" +
      "Binary files a/b and b/b differ\ndiff --git a/c b/c\nold mode 100644\nnew mode 100755",
  });
  assert.match(html, /Checks failed/);
  assert.match(html, /&lt;bad&gt;/);
  assert.match(html, /3 files changed/);
  assert.match(html, /deletes files/);
  assert.match(html, /binary files/);
  assert.match(html, /permissions or types/);
  assert.match(html, /full commit/);
  assert.doesNotMatch(html, /−1|checks passed/);
});

test("a legacy receipt lacking check details cannot imply that tests ran", () => {
  const html = render({});
  assert.match(html, /No automatic checks ran/);
  assert.doesNotMatch(html, /checks passed|failed|file changed|Check command/);
});
