import { keyOrigin, pastedModelEndpoint, setModelEndpoint } from "./model-settings-input.js";

const element = (id) => document.getElementById(id);
const invoke = (command, args) => window.__TAURI_INTERNALS__.invoke(command, args);
const presets = [
  { id: "openai", group: "cloud", label: "OpenAI", base: "https://api.openai.com/v1", aliases: "OpenAI API platform.openai.com GPT" },
  { id: "deepseek", group: "cloud", label: "DeepSeek", base: "https://api.deepseek.com/v1", aliases: "深度求索 platform.deepseek.com" },
  { id: "xiaomi-mimo", group: "cloud", label: "小米 MiMo", base: "https://api.xiaomimimo.com/v1", aliases: "Xiaomi MiMo 米莫 platform.xiaomimimo.com" },
  { id: "xiaomi-mimo-token-plan", group: "cloud", label: "小米 MiMo Token Plan", base: "https://token-plan-cn.xiaomimimo.com/v1", aliases: "Xiaomi MiMo 米莫 套餐 订阅 platform.xiaomimimo.com" },
  { id: "ollama", group: "local", label: "Ollama", base: "http://127.0.0.1:11434/v1", aliases: "ollama.com localhost" },
  { id: "lm-studio", group: "local", label: "LM Studio", base: "http://127.0.0.1:1234/v1", aliases: "lmstudio.ai localhost" },
  { id: "omlx", group: "local", label: "oMLX", base: "http://127.0.0.1:8000/v1", aliases: "MLX 苹果芯片 localhost" },
  { id: "custom", group: "custom", label: "自定义服务", base: "" },
];
const profileLimit = 20;

const form = element("model-form");
const formFooter = form.querySelector("footer");
const quickForm = element("quick-form");
const quickDefault = element("quick-default");
const quickSave = element("quick-save");
const quickAdd = element("quick-add");
const manageServices = element("manage-services");
const quickStatus = element("quick-status");
const standardMode = window.__vortooneQuickModelSettings === true;
let openDeepSeekOnLoad = window.__vortooneDeepSeekModelSettings === true;
const standardForm = element("standard-model-form");
const standardFields = element("standard-model-fields");
const standardProvider = element("standard-provider");
const standardKey = element("standard-key");
const standardModel = element("standard-model");
const standardModels = element("standard-models");
const standardFetch = element("standard-fetch");
const standardSave = element("standard-save");
const standardAdvanced = element("standard-advanced");
const standardStatus = element("standard-status");
const intro = element("intro");
const exitEditor = element("exit-editor");
const fields = { baseUrl: element("base-url"), apiKey: element("api-key") };
const clearKey = element("clear-key");
const keyState = element("key-state");
const editKey = element("edit-key");
const providers = element("providers");
const providerSearch = element("provider-search");
const useApiAddress = element("use-api-address");
const providerButtons = new Map();
const serviceFields = element("model-fields");
const serviceTitle = element("selected-service-title");
const addressDetails = element("address-details");
const fetchModels = element("fetch-models");
const modelListStatus = element("model-list-status");
const modelOptions = element("model-options");
const manualModel = element("model");
const toggleManualModel = element("toggle-manual-model");
const defaultModel = element("default-model");
const profileList = element("profiles");
const savedModels = element("saved-models");
const status = element("status");
const save = element("save");
const add = element("add");
const remove = element("remove");
const services = new Map();

let selectedId;
let defaultId;
let savedDefaultId;
let savedRevision;
let hadSavedProfiles = false;
let saving = false;
let browsing = false;
let standardBusy = false;

function selectedStandardProvider() {
  return presets.find((preset) => preset.base && preset.id === standardProvider.value);
}

function setStandardBusy(busy) {
  standardBusy = busy;
  standardFields.disabled = busy;
  standardSave.disabled = busy || !selectedStandardProvider();
  standardAdvanced.disabled = busy;
}

function writeStandardStatus(message = "", error = false) {
  standardStatus.textContent = message;
  standardStatus.dataset.error = String(error);
}

function standardOption(label, value) {
  const option = document.createElement("option");
  option.textContent = label;
  option.value = value;
  return option;
}

for (const [group, label] of [["cloud", "云端服务"], ["local", "本机服务"]]) {
  const options = document.createElement("optgroup");
  options.label = label;
  for (const preset of presets.filter((preset) => preset.group === group)) {
    options.append(standardOption(preset.label, preset.id));
  }
  standardProvider.append(options);
}

function resetStandardConnection() {
  const preset = selectedStandardProvider();
  const local = preset?.group === "local";
  standardKey.value = "";
  standardKey.required = !local;
  element("standard-key-label").textContent = local ? "API Key（可选）" : "API Key";
  standardModel.value = "";
  standardModels.replaceChildren();
  element("standard-connection").hidden = !preset;
  setStandardBusy(false);
  writeStandardStatus(local ? "请先启动这台电脑上的模型服务。" : "");
}

standardProvider.addEventListener("change", resetStandardConnection);

standardFetch.addEventListener("click", async () => {
  const preset = selectedStandardProvider();
  if (!preset || standardBusy || !standardKey.reportValidity()) return;
  const apiKey = standardKey.value.trim();
  setStandardBusy(true);
  writeStandardStatus("正在读取模型列表…");
  try {
    const { models } = await invoke("model_settings_list_models", { input: {
      id: newId(), baseUrl: preset.base, apiKey, clearKey: false,
    } });
    standardModels.replaceChildren(...models.map((model) => standardOption(model, model)));
    if (models.length === 1 && !standardModel.value) standardModel.value = models[0];
    writeStandardStatus(models.length ? "可从「默认模型」选择，也可以直接输入模型 ID。" : "没有获取到模型列表。你可以直接输入模型 ID。");
  } catch (error) {
    writeStandardStatus(typeof error === "string" ? error : "无法获取列表。你可以直接输入模型 ID。", true);
  } finally {
    setStandardBusy(false);
    standardModel.focus();
  }
});

standardForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const preset = selectedStandardProvider();
  const model = standardModel.value.trim();
  const apiKey = standardKey.value.trim();
  if (!preset || standardBusy || standardForm.hidden) return;
  if (!model || (preset.group === "cloud" && !apiKey)) {
    writeStandardStatus("请填写 API Key 和模型 ID。", true);
    (model ? standardKey : standardModel).focus();
    return;
  }
  setStandardBusy(true);
  writeStandardStatus("正在测试模型连接…");
  try {
    await invoke("model_settings_quick_save", { input: { baseUrl: preset.base, apiKey, model } });
    standardProvider.value = "";
    resetStandardConnection();
    writeStandardStatus("模型已保存并通过测试。");
  } catch (error) {
    writeStandardStatus(typeof error === "string" ? error : "无法保存并测试模型，请重试。", true);
    setStandardBusy(false);
    standardSave.focus();
  }
});

standardAdvanced.addEventListener("click", () => {
  standardForm.hidden = true;
  openEditor();
  if (browsing) providerSearch.focus();
});

function keylessLocal(value) {
  const match = /^https?:\/\/(?:localhost|127\.0\.0\.1)(?::([1-9]\d{0,4}))?(?:\/[^%?#]*)?$/i.exec(value.trim());
  return keyOrigin(value) !== null && !!match && (!match[1] || Number(match[1]) <= 65535);
}

function matchingPreset(value) {
  return presets.find(({ base }) => base && base === value.trim().replace(/\/$/, "")) ?? presets.at(-1);
}

function serviceLabel(value) {
  if (!value.trim()) return "";
  const preset = matchingPreset(value);
  return preset.id === "custom" && keyOrigin(value) ? new URL(value.trim()).host : preset.label;
}

function serviceDisplayLabel(service) {
  const label = serviceLabel(service.baseUrl) || "新服务";
  const matching = [...services.values()]
    .filter((item) => (serviceLabel(item.baseUrl) || "新服务") === label)
    .sort((first, second) => first.id.localeCompare(second.id));
  return matching.length > 1 ? `配置 ${matching.indexOf(service) + 1} · ${label}` : label;
}

function writeStatus(message = "", error = false) {
  status.textContent = message;
  status.dataset.error = String(error);
}

function newId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(12)), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function createService(id = newId(), baseUrl = "", hasKey = false, credentialId = null, hasCustomHeaders = false) {
  const service = {
    id, baseUrl, apiKey: "", clearKey: false, hasKey, credentialId, hasCustomHeaders,
    originalOrigin: credentialId ? keyOrigin(baseUrl) : null,
    preset: credentialId ? matchingPreset(baseUrl).id : "",
    models: new Map(),
    editKey: false,
    manualOpen: false,
    manualValue: "",
  };
  services.set(id, service);
  return service;
}

function credentialProfileId(service) {
  return service.originalOrigin && service.originalOrigin === keyOrigin(service.baseUrl)
    ? service.credentialId : null;
}

function canKeepKey(service) {
  return service.hasKey && credentialProfileId(service) !== null;
}

function updateKeyField(service) {
  const origin = keyOrigin(service.baseUrl);
  element("address-host").textContent = origin ? new URL(origin).host : "";
  const saved = canKeepKey(service);
  const local = keylessLocal(service.baseUrl);
  const needsKey = !local && !saved;
  const canClearKey = saved && local && !service.hasCustomHeaders;
  const keyVisible = !!origin && (needsKey || service.editKey);
  element("key-field").hidden = !keyVisible;
  editKey.hidden = !origin || needsKey;
  editKey.setAttribute("aria-expanded", String(keyVisible));
  editKey.textContent = keyVisible ? "收起密钥设置" : saved ? "更换 API Key" : "添加 API Key（可选）";
  element("clear-key-label").hidden = !canClearKey;
  element("clear-key-hint").hidden = !(saved && local && service.hasCustomHeaders);
  clearKey.checked = service.clearKey;
  clearKey.disabled = saving || !canClearKey;
  fields.apiKey.disabled = saving || service.clearKey;
  fields.apiKey.setAttribute("aria-required", String(needsKey));
  fields.apiKey.placeholder = saved ? "留空保留已保存的密钥" : local ? "无需鉴权时可留空" : "填写此服务的 API Key";
  keyState.textContent = service.clearKey ? "保存时会清除此服务的密钥。"
    : service.apiKey.trim() ? "已填写 API Key。"
    : saved ? "将使用已保存的 API Key。"
    : service.hasKey ? "服务地址已变更。旧密钥不会发送到新地址。"
    : "";
}

function normalizedSearch(value) {
  return value.normalize("NFKC").toLowerCase().replace(/\s+/g, "");
}

function renderCatalog(service) {
  const query = normalizedSearch(providerSearch.value);
  const endpoint = pastedModelEndpoint(providerSearch.value);
  useApiAddress.hidden = !endpoint;
  const visibleGroups = new Set();
  for (const preset of presets) {
    const isCustom = preset.group === "custom";
    const match = isCustom
      || [preset.id, preset.label, preset.base, preset.aliases].some((part) => normalizedSearch(part).includes(query));
    const button = providerButtons.get(preset.id);
    button.hidden = !match;
    if (service.preset === preset.id) button.setAttribute("aria-current", "true");
    else button.removeAttribute("aria-current");
    if (match && !isCustom) visibleGroups.add(preset.group);
  }
  element("cloud-group").hidden = !visibleGroups.has("cloud");
  element("local-group").hidden = !visibleGroups.has("local");
  element("provider-empty").hidden = !!endpoint || visibleGroups.size !== 0;
}

function selectedModels(service) {
  return [...service.models.values()].filter((model) => model.selected);
}

function allSelectedModels() {
  return [...services.values()].flatMap((service) => selectedModels(service).map((model) => ({ service, model })));
}

function updateModelSelection(service) {
  element("model-selection-status").textContent = `已勾选 ${selectedModels(service).length} 个模型`;
  renderDefaultPicker();
  renderProfiles();
  updateAddButton();
}

function selectModel(service, model, selected) {
  if (selected && !model.selected && allSelectedModels().length >= profileLimit) {
    writeStatus(`最多可配置 ${profileLimit} 个模型，请先取消勾选其他模型。`, true);
    return false;
  }
  if (!model.id) {
    model.id = newId();
    service.models.set(model.id, model);
  }
  model.selected = selected;
  writeStatus();
  updateModelSelection(service);
  return true;
}

function renderModelOptions(service) {
  const models = [...service.models.values()];
  const known = new Set(models.map(({ model }) => model));
  for (const model of service.lookup?.models ?? []) {
    if (!known.has(model)) models.push({ model, selected: false });
  }
  element("model-options-field").hidden = models.length === 0;
  modelOptions.replaceChildren();
  for (const model of models) {
    const row = document.createElement("li");
    const label = document.createElement("label");
    const checkbox = document.createElement("input");
    const name = document.createElement("span");
    label.className = "model-option";
    checkbox.type = "checkbox";
    checkbox.checked = model.selected;
    name.textContent = model.model;
    label.append(checkbox, name);
    row.append(label);
    checkbox.addEventListener("change", () => {
      if (!selectModel(service, model, checkbox.checked)) checkbox.checked = model.selected;
    });
    modelOptions.append(row);
  }
  element("model-selection-status").textContent = `已勾选 ${selectedModels(service).length} 个模型`;
}

function renderModelPicker(service) {
  const lookup = service.lookup;
  const pending = lookup?.state === "loading";
  fetchModels.setAttribute("aria-disabled", String(saving || pending));
  fetchModels.textContent = pending ? "正在获取…" : "获取模型";
  modelListStatus.dataset.error = String(lookup?.state === "error");
  const message = lookup?.message ?? "获取服务的模型列表，或手动添加模型 ID。";
  if (modelListStatus.textContent !== message) modelListStatus.textContent = message;
  element("manual-model-field").hidden = !service.manualOpen;
  toggleManualModel.setAttribute("aria-expanded", String(service.manualOpen));
  toggleManualModel.textContent = service.manualOpen ? "收起手动添加" : "手动添加模型 ID";
  renderModelOptions(service);
}

function renderDefaultPicker() {
  const models = allSelectedModels();
  if (models.length === 1) defaultId = models[0].model.id;
  else if (!models.some(({ model }) => model.id === defaultId)) defaultId = null;
  element("default-model-field").hidden = browsing || models.length <= 1;
  defaultModel.disabled = saving;
  fillModelPicker(defaultModel, models, defaultId);
}

function fillModelPicker(picker, models, selected) {
  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = "选择默认模型";
  placeholder.disabled = true;
  picker.replaceChildren(placeholder);
  for (const { service, model } of models) {
    const option = document.createElement("option");
    option.value = model.id;
    option.textContent = `${model.model} · ${serviceDisplayLabel(service)}`;
    picker.append(option);
  }
  picker.value = models.some(({ model }) => model.id === selected) ? selected : "";
}

function updateQuickActions() {
  quickDefault.disabled = saving;
  quickSave.disabled = saving || !quickDefault.value || quickDefault.value === savedDefaultId;
  quickAdd.disabled = saving || allSelectedModels().length >= profileLimit;
  manageServices.disabled = saving;
}

function openEditor(addService = false) {
  intro.textContent = "选择服务并添加需要的模型。";
  quickForm.hidden = true;
  form.hidden = false;
  exitEditor.hidden = false;
  exitEditor.textContent = standardMode ? "放弃编辑，返回快速配置" : "放弃编辑";
  if (addService) startNewService();
  else profileList.querySelector('[aria-current="true"]')?.focus();
}

function startNewService() {
  providerSearch.value = "";
  selectService(createService().id);
  providerSearch.focus();
}

function renderProfiles() {
  savedModels.hidden = !hadSavedProfiles && services.size === 1;
  profileList.replaceChildren();
  for (const service of services.values()) {
    const row = document.createElement("li");
    const button = document.createElement("button");
    const title = document.createElement("span");
    const summary = document.createElement("span");
    const models = selectedModels(service);
    button.type = "button";
    button.className = "profile";
    button.disabled = saving;
    if (service.id === selectedId) button.setAttribute("aria-current", "true");
    title.className = "profile-name";
    title.textContent = serviceDisplayLabel(service);
    title.title = service.baseUrl;
    summary.className = "profile-default";
    summary.textContent = `${models.length} 个模型${models.some(({ id }) => id === defaultId) ? " · 含默认" : ""}`;
    button.append(title, summary);
    button.addEventListener("click", () => {
      selectService(service.id);
      profileList.querySelector('[aria-current="true"]')?.focus();
    });
    row.append(button);
    profileList.append(row);
  }
}

function updateAddButton() {
  const atLimit = allSelectedModels().length >= profileLimit;
  add.disabled = saving || browsing || atLimit;
  add.textContent = atLimit ? `最多可配置 ${profileLimit} 个模型` : "添加服务";
}

function updateControls(service) {
  providers.hidden = !browsing;
  providers.disabled = saving;
  serviceFields.hidden = browsing;
  serviceFields.disabled = saving;
  serviceTitle.textContent = presets.find((preset) => preset.id === service.preset)?.label ?? "";
  element("back-to-service").hidden = !service.preset;
  formFooter.hidden = browsing;
  element("model-actions").hidden = services.size === 1;
  remove.textContent = service.credentialId ? "移除此服务" : "取消添加";
  remove.disabled = saving;
  save.disabled = saving || browsing;
  exitEditor.disabled = saving;
  save.textContent = hadSavedProfiles ? "保存配置" : "保存模型";
  updateAddButton();
  renderCatalog(service);
  renderModelPicker(service);
  renderDefaultPicker();
  updateKeyField(service);
}

function selectService(id) {
  const previous = services.get(selectedId);
  if (selectedId !== id && previous?.lookup?.state === "loading") previous.lookup = undefined;
  selectedId = id;
  const service = services.get(id);
  browsing = !service.preset;
  addressDetails.open = matchingPreset(service.baseUrl).id === "custom";
  for (const [key, input] of Object.entries(fields)) {
    input.value = service[key];
    input.removeAttribute("aria-invalid");
  }
  manualModel.value = service.manualValue;
  manualModel.removeAttribute("aria-invalid");
  writeStatus();
  updateControls(service);
  renderProfiles();
}

function browseProviders() {
  const service = services.get(selectedId);
  if (service.lookup?.state === "loading") service.lookup = undefined;
  providerSearch.value = "";
  browsing = true;
  writeStatus();
  updateControls(service);
  providerSearch.focus();
}

function changeAddress(service, next) {
  const currentOrigin = keyOrigin(service.baseUrl);
  const changedOrigin = !currentOrigin || currentOrigin !== keyOrigin(next);
  if (changedOrigin) {
    service.apiKey = "";
    fields.apiKey.value = "";
    service.clearKey = false;
    service.editKey = false;
  }
  const clearedModels = setModelEndpoint(service, next);
  return { changedOrigin, clearedModels };
}

function connectionIssue(service) {
  if (!keyOrigin(service.baseUrl)) return [fields.baseUrl, "请填写完整的 HTTP 或 HTTPS 地址，地址不能包含账号、密码、查询参数或片段。"];
  if (!keylessLocal(service.baseUrl) && !canKeepKey(service) && !service.apiKey.trim()) {
    return [fields.apiKey, "请填写此服务的 API Key。"];
  }
  return null;
}

function showIssue([field, message]) {
  writeStatus(message, true);
  if (field === fields.baseUrl) addressDetails.open = true;
  field.setAttribute("aria-invalid", "true");
  field.focus();
}

function validate(service) {
  const models = selectedModels(service);
  const problem = !service.preset ? [providerSearch, "请选择服务。"]
    : connectionIssue(service) ?? (
      !models.length || models.some(({ model }) => !model.trim())
        ? [fetchModels, "请勾选至少一个有效模型，或手动添加模型 ID。"]
        : null
    );
  if (!problem) return true;
  if (service.id !== selectedId || (browsing && service.preset)) selectService(service.id);
  showIssue(problem);
  return false;
}

function chooseService(preset, pastedAddress) {
  const service = services.get(selectedId);
  let clearedModels = false;
  if (pastedAddress || preset.id !== service.preset) {
    ({ clearedModels } = changeAddress(service, pastedAddress ?? preset.base));
    service.preset = preset.id;
  }
  selectService(service.id);
  if (clearedModels) writeStatus("服务地址已变更，请重新选择模型。");
  if (!service.baseUrl) fields.baseUrl.focus();
  else if (!keylessLocal(service.baseUrl) && !canKeepKey(service)) fields.apiKey.focus();
  else fetchModels.focus();
}

function usePastedAddress() {
  const address = pastedModelEndpoint(providerSearch.value);
  if (address) chooseService(matchingPreset(address), address);
}

for (const preset of presets) {
  const button = document.createElement("button");
  const text = document.createElement("span");
  const hint = document.createElement("small");
  button.type = "button";
  button.className = "preset";
  button.dataset.preset = preset.id;
  text.textContent = preset.label;
  hint.id = `preset-info-${preset.id}`;
  hint.textContent = preset.base ? new URL(preset.base).host : "手动填写兼容 OpenAI 的地址";
  button.setAttribute("aria-label", preset.label);
  button.setAttribute("aria-describedby", hint.id);
  button.addEventListener("click", () => chooseService(preset));
  button.append(text, hint);
  providerButtons.set(preset.id, button);
  element(`${preset.group}-presets`).append(button);
}

providerSearch.addEventListener("input", () => renderCatalog(services.get(selectedId)));
providerSearch.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.isComposing) return;
  event.preventDefault();
  usePastedAddress();
});
useApiAddress.addEventListener("click", usePastedAddress);
editKey.addEventListener("click", () => {
  const service = services.get(selectedId);
  service.editKey = !service.editKey;
  updateKeyField(service);
  if (service.editKey) fields.apiKey.focus();
});
element("change-service").addEventListener("click", browseProviders);
element("back-to-service").addEventListener("click", () => {
  selectService(selectedId);
  element("change-service").focus();
});

fields.baseUrl.addEventListener("input", () => {
  const service = services.get(selectedId);
  const hadTemporaryKey = !!service.apiKey;
  const { changedOrigin, clearedModels } = changeAddress(service, fields.baseUrl.value);
  fields.baseUrl.removeAttribute("aria-invalid");
  if (clearedModels) manualModel.value = service.manualValue;
  writeStatus(hadTemporaryKey && changedOrigin
    ? "服务地址已变更，请重新填写 API Key 后选择模型。"
    : clearedModels ? "服务地址已变更，请重新选择模型。" : "");
  renderDefaultPicker();
  renderProfiles();
  renderModelPicker(service);
  updateKeyField(service);
  updateAddButton();
});

function addManualModel(service) {
  const name = service.manualValue.trim();
  if (!name || new TextEncoder().encode(name).length > 256) {
    service.manualOpen = true;
    renderModelPicker(service);
    showIssue([manualModel, "请填写有效的模型 ID。"]);
    return false;
  }
  const model = [...service.models.values()].find(({ model }) => model === name)
    ?? { model: name, selected: false };
  if (!selectModel(service, model, true)) return false;
  service.manualValue = "";
  manualModel.value = "";
  manualModel.removeAttribute("aria-invalid");
  renderModelOptions(service);
  return true;
}

manualModel.addEventListener("input", () => {
  services.get(selectedId).manualValue = manualModel.value;
  manualModel.removeAttribute("aria-invalid");
});
manualModel.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.isComposing) return;
  event.preventDefault();
  if (!saving) addManualModel(services.get(selectedId));
});
element("add-manual-model").addEventListener("click", () => {
  if (addManualModel(services.get(selectedId))) manualModel.focus();
});
toggleManualModel.addEventListener("click", () => {
  const service = services.get(selectedId);
  service.manualOpen = !service.manualOpen;
  renderModelPicker(service);
  if (service.manualOpen) manualModel.focus();
});
defaultModel.addEventListener("change", () => {
  defaultId = defaultModel.value || null;
  defaultModel.removeAttribute("aria-invalid");
  writeStatus();
  renderProfiles();
});

fields.apiKey.addEventListener("input", () => {
  const service = services.get(selectedId);
  service.apiKey = fields.apiKey.value;
  service.lookup = undefined;
  renderModelPicker(service);
  updateKeyField(service);
  fields.apiKey.removeAttribute("aria-invalid");
  writeStatus();
});
clearKey.addEventListener("change", () => {
  const service = services.get(selectedId);
  service.clearKey = clearKey.checked;
  service.apiKey = "";
  fields.apiKey.value = "";
  service.lookup = undefined;
  renderModelPicker(service);
  updateKeyField(service);
});

fetchModels.addEventListener("click", async () => {
  const service = services.get(selectedId);
  if (saving || browsing || service.lookup?.state === "loading") return;
  const problem = connectionIssue(service);
  if (problem) {
    showIssue(problem);
    return;
  }
  writeStatus();
  const pending = { state: "loading", message: "正在读取服务的模型列表…", models: service.lookup?.models };
  service.lookup = pending;
  renderModelPicker(service);
  let lookup;
  try {
    const { models } = await invoke("model_settings_list_models", { input: {
      id: credentialProfileId(service) ?? service.id,
      baseUrl: service.baseUrl.trim(),
      apiKey: service.apiKey,
      clearKey: service.clearKey,
    } });
    lookup = {
      state: "ready", models,
      message: models.length ? `已获取 ${models.length} 个模型。` : "服务没有返回模型。你可以手动添加模型 ID。",
    };
  } catch (error) {
    lookup = {
      state: "error", models: pending.models,
      message: typeof error === "string" ? error : "无法获取模型列表。你可以重试或手动添加模型 ID。",
    };
  }
  if (selectedId !== service.id || service.lookup !== pending) return;
  service.lookup = lookup;
  if (lookup.state === "ready" && lookup.models.length === 1 && !pending.models && !service.credentialId &&
      selectedModels(service).length === 0 && selectModel(service, { model: lookup.models[0], selected: false }, true)) {
    lookup.message = "已勾选这个服务返回的唯一模型。";
  }
  if (!lookup.models?.length) service.manualOpen = true;
  renderModelPicker(service);
  if (lookup.state === "ready" && lookup.models.length && document.activeElement === fetchModels) {
    element("model-options-title").scrollIntoView({ block: "nearest" });
  }
});

add.addEventListener("click", () => {
  const service = services.get(selectedId);
  if (service.manualValue.trim() && !addManualModel(service)) return;
  if (!validate(service)) return;
  startNewService();
});

remove.addEventListener("click", () => {
  if (services.size === 1) return;
  const stored = services.get(selectedId).credentialId;
  services.delete(selectedId);
  const fallback = allSelectedModels().find(({ model }) => model.id === defaultId)?.service ?? services.values().next().value;
  selectService(fallback.id);
  profileList.querySelector('[aria-current="true"]')?.focus();
  writeStatus(stored ? "已移除此服务，保存后生效。" : "已取消添加服务。");
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (saving || browsing) return;
  const selected = services.get(selectedId);
  if (selected.manualValue.trim() && !addManualModel(selected)) return;
  for (const service of services.values()) {
    if (!validate(service)) return;
    if (service.manualValue.trim()) {
      selectService(service.id);
      service.manualOpen = true;
      renderModelPicker(service);
      showIssue([manualModel, "请添加已填写的模型 ID，或清空后再保存。"]);
      return;
    }
  }
  if (!defaultId) {
    showIssue([defaultModel, "请选择一个本机默认模型。"]);
    return;
  }

  saving = true;
  if (selected.lookup?.state === "loading") selected.lookup = undefined;
  renderProfiles();
  updateControls(selected);
  writeStatus("正在保存模型配置…");
  try {
    await invoke("model_settings_save", { input: {
      services: [...services.values()].map((service) => ({
        baseUrl: service.baseUrl.trim(),
        apiKey: service.apiKey,
        clearKey: service.clearKey,
        credentialProfileId: credentialProfileId(service),
        models: selectedModels(service).map(({ id, model }) => ({ id, model: model.trim() })),
      })),
      defaultId, revision: savedRevision,
    } });
  } catch (error) {
    saving = false;
    updateControls(selected);
    renderProfiles();
    writeStatus(typeof error === "string" ? error : "保存失败，请重试。", true);
    save.focus();
  }
});

quickDefault.addEventListener("change", () => {
  quickStatus.textContent = "";
  updateQuickActions();
});
quickAdd.addEventListener("click", () => openEditor(true));
manageServices.addEventListener("click", () => openEditor());
exitEditor.addEventListener("click", async () => {
  await load();
  if (!standardForm.hidden) standardProvider.focus();
  else if (!quickForm.hidden) quickDefault.focus();
});
quickForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (quickSave.disabled || quickForm.hidden) return;
  saving = true;
  updateQuickActions();
  quickStatus.dataset.error = "false";
  quickStatus.textContent = "正在切换默认模型…";
  try {
    await invoke("model_settings_set_default", { defaultId: quickDefault.value });
  } catch (error) {
    saving = false;
    updateQuickActions();
    quickStatus.dataset.error = "true";
    quickStatus.textContent = typeof error === "string" ? error : "切换失败，请重试。";
    quickSave.focus();
  }
});

async function load() {
  const loading = element("loading");
  const retry = element("retry");
  retry.hidden = true;
  form.hidden = true;
  quickForm.hidden = true;
  standardForm.hidden = true;
  loading.hidden = false;
  loading.textContent = "正在读取模型配置…";
  try {
    const current = await invoke("model_settings_get");
    services.clear();
    hadSavedProfiles = current.profiles.length > 0;
    savedDefaultId = defaultId = current.defaultId;
    savedRevision = current.revision;
    for (const { id, serviceId = id, baseUrl, model, hasKey, hasCustomHeaders, isSelectable } of current.profiles) {
      const service = services.get(serviceId) ?? createService(serviceId, baseUrl, hasKey, serviceId, hasCustomHeaders);
      if (model.trim()) service.models.set(id, { id, model, selected: true, isSelectable });
    }
    const first = allSelectedModels().find(({ model }) => model.id === defaultId)?.service
      ?? services.get(defaultId) ?? services.values().next().value ?? createService();
    selectService(first.id);
    const usable = allSelectedModels().filter(({ model }) => model.isSelectable);
    fillModelPicker(quickDefault, usable, savedDefaultId);
    quickStatus.textContent = "";
    updateQuickActions();
    intro.textContent = standardMode ? "为主助理连接一个默认模型。" : usable.length
      ? "切换本机默认模型，或添加其他模型服务。" : "选择一个服务，为 VortoOne 添加模型。";
    loading.hidden = true;
    standardForm.hidden = !standardMode;
    quickForm.hidden = standardMode || usable.length === 0;
    form.hidden = standardMode || usable.length > 0;
    exitEditor.hidden = true;
    if (openDeepSeekOnLoad) {
      openDeepSeekOnLoad = false;
      const atLimit = allSelectedModels().length >= profileLimit;
      openEditor(hadSavedProfiles && !atLimit);
      if (atLimit) {
        writeStatus("已达模型配置上限。请先取消勾选其他模型，再添加 DeepSeek。", true);
      } else {
        chooseService(presets.find(({ id }) => id === "deepseek"));
        intro.textContent = usable.some(({ model }) => model.id === savedDefaultId)
          ? "填写 DeepSeek API Key 并添加一个模型。你可以保留当前的默认模型。"
          : "填写 DeepSeek API Key 并添加一个模型，供 DeepSeek Harness 使用。";
      }
    }
  } catch {
    loading.textContent = "暂时无法读取模型配置。";
    retry.hidden = false;
  }
}

element("retry").addEventListener("click", load);
await load();
