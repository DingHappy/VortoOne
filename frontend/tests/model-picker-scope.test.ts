import assert from "node:assert/strict";
import test from "node:test";
import { mayPickModel } from "../packages/client/src/lib/brain-picker";

// The server saves only an agent's model (PATCH …/agents/{id}); no other "who thinks" setting has a save.
test("the model picker opens only for agents on the workspace's models", () => {
  const base = { builtin: null, ownerUserId: "u1" } as const;
  assert.equal(mayPickModel({ ...base }, "u2", true), true);
  assert.equal(mayPickModel({ ...base, brain: { kind: "model", model: null } }, "u1", false), true);
  assert.equal(mayPickModel({ ...base, brain: { kind: "claude", model: "Sonnet" } }, "u2", true), false);
  assert.equal(mayPickModel({ ...base, personalCodex: true }, "u1", true), false);
  assert.equal(mayPickModel({ ...base }, "u2", false), false);
});
