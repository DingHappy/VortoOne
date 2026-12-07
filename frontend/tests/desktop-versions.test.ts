import assert from "node:assert/strict";
import test, { type TestContext } from "node:test";
import { Window } from "happy-dom";

async function openVersions(t: TestContext, enrollment: "legacy" | "machine", failOnce = false) {
  const window = new Window();
  window.document.body.innerHTML = `
    <h1 id="version-title" tabindex="-1">版本管理</h1>
    <div id="private-version-controls"></div>
    <section id="gray-status-error" hidden>
      <button id="gray-status-retry">重试</button>
    </section>
    <div id="machine-code-controls" hidden>
      <button id="copy-machine-code">复制机器码</button>
      <input id="machine-code-value" hidden />
      <p id="machine-code-status"></p>
    </div>
  `;
  const calls: string[] = [];
  Object.defineProperty(window, "__TAURI_INTERNALS__", {
    value: {
      invoke: async (command: string) => {
        calls.push(command);
        if (command === "gray_update_status") {
          if (failOnce && calls.length === 1) throw new Error("status unavailable");
          return { supported: true, enrolled: enrollment === "legacy", machine_enrolled: enrollment === "machine" };
        }
        if (command === "gray_update_check") return "paused";
        throw new Error(`Unexpected command ${command}`);
      },
    },
  });
  const previous = { window: globalThis.window, document: globalThis.document };
  Object.assign(globalThis, { window, document: window.document });
  t.after(async () => {
    Object.assign(globalThis, previous);
    await window.happyDOM.close();
  });
  const script = new URL("../apps/desktop-dev/versions.js", import.meta.url);
  script.searchParams.set("test", `${enrollment}-${failOnce}`);
  await import(script.href);
  return { document: window.document, calls };
}

test("machine-code enrollment can check for updates from version management", async (t) => {
  const { document, calls } = await openVersions(t, "machine");
  const check = document.getElementById("gray-check");
  assert.ok(check);
  assert.equal(document.getElementById("gray-leave"), null);
  assert.equal(document.getElementById("machine-code-controls")?.hidden, false);

  check.click();
  await new Promise<void>((resolve) => setImmediate(resolve));
  assert.deepEqual(calls, ["gray_update_status", "gray_update_check"]);
  assert.match(document.querySelector("[role=status]")?.textContent ?? "", /版本已暂停/);
  assert.equal(document.querySelector(".check-time")?.hasAttribute("hidden"), false);
});

test("enrollment-code registration keeps the leave control", async (t) => {
  const { document } = await openVersions(t, "legacy");
  assert.ok(document.getElementById("gray-check"));
  assert.ok(document.getElementById("gray-leave"));
  assert.equal(document.getElementById("machine-code-controls")?.hidden, true);
});

test("a failed enrollment read shows a retry and recovers the update controls", async (t) => {
  const { document, calls } = await openVersions(t, "machine", true);
  const retry = document.getElementById("gray-status-retry");
  const error = document.getElementById("gray-status-error");
  assert.ok(retry);
  assert.equal(error?.hidden, false);
  assert.equal(document.getElementById("gray-check"), null);

  retry.click();
  await new Promise<void>((resolve) => setImmediate(resolve));
  assert.deepEqual(calls, ["gray_update_status", "gray_update_status"]);
  assert.equal(error?.hidden, true);
  assert.ok(document.getElementById("gray-check"));
});
