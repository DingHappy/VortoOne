import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test, { type TestContext } from "node:test";
import { Window } from "happy-dom";

const page = new URL("../apps/desktop-dev/model-settings.html", import.meta.url);
const markup = await readFile(page, "utf8");
const savedProfiles = [
  { id: "mimo", baseUrl: "https://token-plan-cn.xiaomimimo.com/v1", model: "mimo-v2.6-pro", hasKey: true, isSelectable: true },
  { id: "local", baseUrl: "http://127.0.0.1:8000/v1", model: "local-model", hasKey: false, isSelectable: true },
];

async function openSettings(
  t: TestContext,
  profiles = savedProfiles,
  onCommand: (command: string) => unknown = () => undefined,
  standard = false,
  deepseek = false,
) {
  const window = new Window({ url: page.href });
  window.document.write(markup);
  Object.defineProperty(window, "__vortooneQuickModelSettings", { value: standard });
  Object.defineProperty(window, "__vortooneDeepSeekModelSettings", { value: deepseek });
  const calls: { command: string; args: unknown }[] = [];
  Object.defineProperty(window, "__TAURI_INTERNALS__", {
    value: { invoke: async (command: string, args: unknown) => {
      calls.push({ command, args });
      if (command === "model_settings_get") return { profiles, defaultId: profiles[0]?.id, revision: "fixture-revision" };
      return onCommand(command);
    } },
  });
  const previous = { window: globalThis.window, document: globalThis.document };
  Object.assign(globalThis, { window, document: window.document });
  t.after(async () => {
    Object.assign(globalThis, previous);
    await window.happyDOM.close();
  });
  await import(new URL(`model-settings.js?test=${encodeURIComponent(t.name)}`, page).href);
  const element = (id: string) => {
    const node = window.document.getElementById(id);
    assert.ok(node, id);
    return node;
  };
  return {
    calls,
    element,
    emit(id: string, type: string) {
      element(id).dispatchEvent(new window.Event(type, { cancelable: true }));
    },
    choosePreset(id: string) {
      const button = window.document.querySelector<InstanceType<typeof window.HTMLButtonElement>>(`button[data-preset="${id}"]`);
      assert.ok(button);
      button.click();
    },
    settle: () => new Promise<void>((resolve) => setImmediate(resolve)),
  };
}

test("standard model setup keeps a rejected input and retries through save and test", async (t) => {
  let attempts = 0;
  const { calls, element, emit, settle } = await openSettings(t, [], (command) => {
    if (command === "model_settings_list_models") return { models: ["test-model"] };
    if (command === "model_settings_quick_save" && ++attempts === 1) throw "测试连接失败";
  }, true);
  assert.equal(element("standard-model-form").hidden, false);
  assert.deepEqual(calls.map(({ command }) => command), ["model_settings_get"]);
  const provider = element("standard-provider") as unknown as HTMLSelectElement;
  const model = element("standard-model") as unknown as HTMLInputElement;
  provider.value = "lm-studio";
  emit("standard-provider", "change");
  element("standard-fetch").click();
  await settle();
  assert.equal(model.value, "test-model");

  emit("standard-model-form", "submit");
  await settle();
  assert.equal(element("standard-status").textContent, "测试连接失败");
  assert.equal(model.value, "test-model");
  assert.equal(provider.value, "lm-studio");
  emit("standard-model-form", "submit");
  await settle();
  assert.deepEqual(calls.filter(({ command }) => command === "model_settings_quick_save"), Array(2).fill({
    command: "model_settings_quick_save",
    args: { input: { baseUrl: "http://127.0.0.1:1234/v1", apiKey: "", model: "test-model" } },
  }));
  assert.equal(model.value, "");
});

test("saved models open in the quick switcher and only send the chosen ID", async (t) => {
  let attempts = 0;
  const { calls, element, emit, settle } = await openSettings(t, savedProfiles, (command) => {
    if (command === "model_settings_set_default" && ++attempts === 1) throw "稍后重试";
  });
  assert.equal(element("quick-form").hidden, false);
  assert.equal(element("model-form").hidden, true);
  const picker = element("quick-default") as unknown as HTMLSelectElement;
  const save = element("quick-save") as unknown as HTMLButtonElement;
  assert.equal(picker.value, "mimo");
  assert.equal(save.disabled, true);
  assert.deepEqual(calls.map(({ command }) => command), ["model_settings_get"]);

  picker.value = "local";
  emit("quick-default", "change");
  assert.equal(save.disabled, false);
  emit("quick-form", "submit");
  await settle();
  assert.equal(element("quick-status").textContent, "稍后重试");
  assert.equal(save.disabled, false);
  assert.equal(picker.value, "local");
  emit("quick-form", "submit");
  await settle();
  assert.deepEqual(calls.slice(1), Array(2).fill({
    command: "model_settings_set_default", args: { defaultId: "local" },
  }));
});

test("existing credentials stay hidden when managing a saved service", async (t) => {
  const { calls, element, emit, settle } = await openSettings(t);
  element("manage-services").click();
  assert.equal(element("model-form").hidden, false);
  assert.equal(element("key-field").hidden, true);
  assert.equal(element("edit-key").textContent, "更换 API Key");
  element("edit-key").click();
  assert.equal(element("key-field").hidden, false);
  element("edit-key").click();
  assert.equal(element("key-field").hidden, true);
  emit("model-form", "submit");
  await settle();
  assert.deepEqual(calls[1], {
    command: "model_settings_save", args: { input: {
      services: savedProfiles.map(({ id, baseUrl, model }) => ({
        baseUrl, apiKey: "", clearKey: false, credentialProfileId: id, models: [{ id, model }],
      })),
      defaultId: "mimo",
      revision: "fixture-revision",
    } },
  });
});

test("saved custom headers require retaining or replacing the local service key", async (t) => {
  const profiles = [
    { ...savedProfiles[1], hasKey: true, hasCustomHeaders: true },
    { ...savedProfiles[1], id: "plain", hasKey: true },
  ];
  const { calls, element, emit, settle } = await openSettings(t, profiles);
  element("manage-services").click();
  element("edit-key").click();
  assert.equal(element("clear-key-label").hidden, true);
  assert.equal(element("clear-key-hint").hidden, false);
  assert.match(element("clear-key-hint").textContent ?? "", /保留或更换 API Key/);
  assert.equal((element("api-key") as unknown as HTMLInputElement).disabled, false);

  element("profiles").querySelectorAll("button")[1].click();
  element("edit-key").click();
  assert.equal(element("clear-key-label").hidden, false);
  assert.equal(element("clear-key-hint").hidden, true);
  element("clear-key").click();
  emit("model-form", "submit");
  await settle();
  assert.deepEqual(calls[1], {
    command: "model_settings_save", args: { input: {
      services: profiles.map(({ id, baseUrl, model }) => ({
        baseUrl, apiKey: "", clearKey: id === "plain", credentialProfileId: id, models: [{ id, model }],
      })),
      defaultId: "local",
      revision: "fixture-revision",
    } },
  });
});

test("first-time local preset can discover and save its only model without a key", async (t) => {
  const { calls, element, choosePreset, emit, settle } = await openSettings(t, [], (command) => {
    if (command === "model_settings_list_models") return { models: ["fixture-local"] };
  });
  assert.equal(element("quick-form").hidden, true);
  assert.equal(element("providers").hidden, false);
  choosePreset("ollama");
  assert.equal(element("key-field").hidden, true);
  assert.deepEqual(calls.map(({ command }) => command), ["model_settings_get"]);

  element("fetch-models").click();
  await settle();
  assert.match(element("model-list-status").textContent ?? "", /唯一模型/);
  emit("model-form", "submit");
  await settle();
  const saved = calls[2] as { command: string; args: { input: {
    defaultId: string;
    services: { baseUrl: string; apiKey: string; models: { id: string; model: string }[] }[];
  } } };
  const [service] = saved.args.input.services;
  assert.equal(saved.command, "model_settings_save");
  assert.equal(service.baseUrl, "http://127.0.0.1:11434/v1");
  assert.equal(service.apiKey, "");
  assert.deepEqual(service.models, [{ id: saved.args.input.defaultId, model: "fixture-local" }]);
});

test("add service opens provider choices and can return to the saved default", async (t) => {
  const { calls, element, choosePreset, settle } = await openSettings(t);
  element("quick-add").click();
  assert.equal(element("providers").hidden, false);
  choosePreset("deepseek");
  assert.equal(element("key-field").hidden, false);
  assert.equal(element("address-details").hasAttribute("open"), false);
  element("exit-editor").click();
  await settle();
  assert.equal(element("quick-form").hidden, false);
  assert.equal(element("model-form").hidden, true);
  assert.deepEqual(calls.map(({ command }) => command), ["model_settings_get", "model_settings_get"]);
});

test("DeepSeek Harness setup opens the DeepSeek service without changing a saved default", async (t) => {
  const { calls, element, emit, settle } = await openSettings(t, savedProfiles, (command) => {
    if (command === "model_settings_list_models") return { models: ["deepseek-flash"] };
  }, false, true);
  assert.equal(element("model-form").hidden, false);
  assert.equal(element("providers").hidden, true);
  assert.equal(element("selected-service-title").textContent, "DeepSeek");
  assert.equal(element("key-field").hidden, false);
  const picker = element("default-model") as unknown as HTMLSelectElement;
  assert.equal(picker.value, "mimo");

  (element("api-key") as unknown as HTMLInputElement).value = "fixture-key";
  emit("api-key", "input");
  element("fetch-models").click();
  await settle();
  emit("model-form", "submit");
  await settle();
  const saved = calls.at(-1) as { command: string; args: { input: {
    defaultId: string;
    revision: string;
    services: { baseUrl: string; apiKey: string; models: { id: string; model: string }[] }[];
  } } };
  assert.equal(saved.command, "model_settings_save");
  assert.equal(saved.args.input.defaultId, "mimo");
  assert.equal(saved.args.input.revision, "fixture-revision");
  const added = saved.args.input.services.at(-1);
  assert.equal(added?.baseUrl, "https://api.deepseek.com/v1");
  assert.equal(added?.apiKey, "fixture-key");
  assert.equal(added?.models[0]?.model, "deepseek-flash");
});

test("discarding DeepSeek Harness setup returns to the saved model switcher", async (t) => {
  const { calls, element, settle } = await openSettings(t, savedProfiles, undefined, false, true);
  element("exit-editor").click();
  await settle();
  assert.equal(element("model-form").hidden, true);
  assert.equal(element("quick-form").hidden, false);
  assert.deepEqual(calls.map(({ command }) => command), ["model_settings_get", "model_settings_get"]);
});

test("editing the address on the same host clears stale models and discarding restores the saved service", async (t) => {
  const pending = Promise.withResolvers<{ models: string[] }>();
  const { calls, element, emit, settle } = await openSettings(t, savedProfiles, (command) => {
    if (command === "model_settings_list_models") return pending.promise;
  });
  element("manage-services").click();
  const address = element("base-url") as unknown as HTMLInputElement;
  const manual = element("model") as unknown as HTMLInputElement;
  const editorDefault = element("default-model") as unknown as HTMLSelectElement;
  assert.equal(editorDefault.value, "mimo");
  assert.equal(element("model-options").textContent, savedProfiles[0].model);

  element("fetch-models").click();
  element("toggle-manual-model").click();
  manual.value = "unsaved-model";
  emit("model", "input");
  address.value = savedProfiles[0].baseUrl.replace("/v1", "/another-gateway/v1");
  emit("base-url", "input");

  assert.equal(manual.value, "");
  assert.equal(editorDefault.value, "local");
  assert.equal(element("key-field").hidden, true);
  assert.equal(element("model-options-field").hidden, true);
  pending.resolve({ models: ["stale-model"] });
  await settle();
  assert.equal(element("model-options").textContent, "");

  element("exit-editor").click();
  await settle();
  const quickDefault = element("quick-default") as unknown as HTMLSelectElement;
  assert.equal(element("quick-form").hidden, false);
  assert.equal(quickDefault.value, "mimo");
  element("manage-services").click();
  assert.equal(address.value, savedProfiles[0].baseUrl);
  assert.equal(element("model-options").textContent, savedProfiles[0].model);
  assert.deepEqual(calls.map(({ command }) => command), [
    "model_settings_get", "model_settings_list_models", "model_settings_get",
  ]);
});
