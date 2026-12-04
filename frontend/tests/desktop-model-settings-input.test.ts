import assert from "node:assert/strict";
import test from "node:test";
import { pastedModelEndpoint, setModelEndpoint } from "../apps/desktop-dev/model-settings-input.js";

test("pasted API URLs retain the gateway prefix and omit the final operation", () => {
  assert.equal(pastedModelEndpoint(" https://gateway.example/team/v1/chat/completions "), "https://gateway.example/team/v1");
  assert.equal(pastedModelEndpoint("https://gateway.example/team/v1/responses/"), "https://gateway.example/team/v1");
  assert.equal(pastedModelEndpoint("http://127.0.0.1:1234/v1/models"), "http://127.0.0.1:1234/v1");
  assert.equal(pastedModelEndpoint("https://gateway.example/api/models/v1/"), "https://gateway.example/api/models/v1");
  assert.equal(pastedModelEndpoint("https://models"), "https://models");
});

test("quick model setup rejects unsupported schemes and URLs containing credentials", () => {
  for (const input of [
    "vortoone://connect?server=https://gateway.example",
    "https://user:key@gateway.example/v1/models",
    "https://gateway.example/v1?key=secret",
    "https://gateway.example/v1#key=secret",
    "https://gateway.example\\@other.example/v1",
  ]) assert.equal(pastedModelEndpoint(input), null);
});

test("a different model gateway on the same host requires a new model selection", () => {
  const service = {
    baseUrl: "https://gateway.example/team-a/v1",
    apiKey: "fixture-key",
    models: new Map([["saved", { model: "old-model", selected: true }]]),
    manualValue: "draft-model",
    lookup: { state: "loading" },
  };
  assert.equal(setModelEndpoint(service, " https://gateway.example/team-a/v1/ "), false);
  assert.equal(service.models.size, 1);
  assert.ok(service.lookup);

  assert.equal(setModelEndpoint(service, "https://gateway.example/team-b/v1"), true);
  assert.equal(service.baseUrl, "https://gateway.example/team-b/v1");
  assert.equal(service.apiKey, "fixture-key");
  assert.equal(service.models.size, 0);
  assert.equal(service.manualValue, "");
  assert.equal(service.lookup, undefined);
});
