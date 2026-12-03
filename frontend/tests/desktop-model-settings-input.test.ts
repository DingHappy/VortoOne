import assert from "node:assert/strict";
import test from "node:test";
import { pastedModelEndpoint } from "../apps/desktop-dev/model-settings-input.js";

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
