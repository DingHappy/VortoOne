import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import {
  canOpenDesktopMicrophoneSettings, desktopMetadata, openDesktopDeepSeekModelSetup, openDesktopModelSetup,
} from "../apps/web/src/lib/desktop-metadata";

for (const platform of ["mac", "windows", "linux"]) {
  test(`the native ${platform} window identifies itself to both old and new pages`, () => {
    type Appearance = {
      platform: string;
      renderer: string;
      desktopSetupModelSettings: boolean;
      desktopHomeModelSettings: boolean;
      desktopQuickModelSettings: boolean;
      desktopDeepSeekModelSettings: boolean;
      desktopMicrophoneSettings: boolean;
      personalOpenCodeHandoff: boolean;
      personalOpenCodeDesktopHandoff: boolean;
      personalCodexHandoff: boolean;
    };
    const window: { __vortooneDesktop?: Appearance; __agentesDesktop?: Appearance } = {};
    const script = readFileSync(new URL("../apps/desktop-dev/desktop-titlebar.js", import.meta.url), "utf8");
    runInNewContext(script, { window, platform, desktopOpenCode: platform === "mac" });
    assert.equal(window.__vortooneDesktop?.platform, platform);
    assert.equal(window.__vortooneDesktop?.renderer, "gpu");
    assert.equal(window.__vortooneDesktop?.desktopSetupModelSettings, true);
    assert.equal(window.__vortooneDesktop?.desktopHomeModelSettings, true);
    assert.equal(window.__vortooneDesktop?.desktopQuickModelSettings, true);
    assert.equal(window.__vortooneDesktop?.desktopDeepSeekModelSettings, true);
    assert.equal(canOpenDesktopMicrophoneSettings(window), platform === "mac");
    assert.equal(window.__vortooneDesktop?.personalCodexHandoff, platform === "mac");
    assert.equal(window.__vortooneDesktop?.personalOpenCodeHandoff, platform === "mac");
    assert.equal(window.__vortooneDesktop?.personalOpenCodeDesktopHandoff, platform === "mac");
    assert.equal(Object.isFrozen(window.__vortooneDesktop), true);
    assert.deepEqual(Object.keys(window.__vortooneDesktop!).sort(), [
      "desktopDeepSeekModelSettings", "desktopHomeModelSettings", "desktopMicrophoneSettings",
      "desktopQuickModelSettings", "desktopSetupModelSettings",
      "personalCodexHandoff", "personalOpenCodeDesktopHandoff", "personalOpenCodeHandoff", "platform", "renderer",
    ]);
    assert.equal(window.__agentesDesktop, window.__vortooneDesktop);
  });
}

test("setup opens the supported native flow and keeps older Desktop builds working", (t) => {
  const original = globalThis.window;
  const destinations: string[] = [];
  const current = {
    __vortooneDesktop: { desktopQuickModelSettings: true, desktopDeepSeekModelSettings: true },
    location: { assign: (path: string) => destinations.push(path) },
  };
  Object.assign(globalThis, { window: current });
  t.after(() => Object.assign(globalThis, { window: original }));
  openDesktopModelSetup(false);
  openDesktopModelSetup(true);
  openDesktopDeepSeekModelSetup();

  Object.assign(globalThis, { window: { location: current.location } });
  openDesktopModelSetup(false);
  openDesktopDeepSeekModelSetup();
  assert.deepEqual(destinations, [
    "/onboarding/native-quick-model-settings",
    "/onboarding/native-model-settings",
    "/settings/native-configure-deepseek",
    "/onboarding/native-model-settings",
    "/onboarding/native-model-settings",
  ]);
});

test("a new page reads an older shell's appearance and capability flags", () => {
  const legacy = { platform: "linux", renderer: "cpu", files: true, connectorReturn: true };
  assert.equal(desktopMetadata({ __agentesDesktop: legacy }), legacy);
  assert.equal(desktopMetadata({}), undefined);
  assert.equal(canOpenDesktopMicrophoneSettings({ __vortooneDesktop: { platform: "mac" } }), false);
});

test("the current marker wins when both names are present", () => {
  const legacy = { files: true };
  const current = { platform: "mac" };
  assert.equal(desktopMetadata({ __vortooneDesktop: current, __agentesDesktop: legacy }), current);
});

test("a Mac without a supported OpenCode app still offers the terminal handoff", () => {
  const window: NonNullable<Parameters<typeof desktopMetadata>[0]> = {};
  const script = readFileSync(new URL("../apps/desktop-dev/desktop-titlebar.js", import.meta.url), "utf8");
  runInNewContext(script, { window, platform: "mac", desktopOpenCode: false });
  const capabilities = desktopMetadata(window);
  assert.equal(capabilities?.personalOpenCodeHandoff, true);
  assert.equal(capabilities?.personalOpenCodeDesktopHandoff, false);
});
