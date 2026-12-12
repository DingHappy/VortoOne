import assert from "node:assert/strict";
import test from "node:test";
import type { PersonalCodexModel, PersonalCodexAgentInput } from "../packages/client/src/api/types";
import { changeCodexModel, codexModelSelection } from "../packages/client/src/lib/personal-codex-model";

const catalog: PersonalCodexModel = {
  model: "",
  effort: "",
  cliDefault: { model: "visible", effort: "xhigh" },
  models: [
    { id: "visible", label: "Visible", efforts: ["high", "xhigh"], defaultEffort: "high" },
    { id: "other", label: "Other", efforts: ["low"], defaultEffort: "low" },
  ],
};

test("following Codex exposes the configured model's efforts without pinning it", () => {
  const choice = { model: "", effort: "high" };
  const input: PersonalCodexAgentInput = { name: "Alex", handle: "alex", ...choice };
  const state = codexModelSelection(catalog, choice);
  assert.equal(state.selected?.id, "visible");
  assert.equal(state.defaultEffort, "xhigh");
  assert.equal(state.valid, true);
  assert.equal(input.model, "");
  assert.equal(input.effort, "high");
  assert.equal(codexModelSelection({ models: catalog.models }, choice).valid, false);
});

test("changing models clears incompatible choices and does not advertise unavailable levels", () => {
  const previous = { model: "visible", effort: "xhigh" };
  assert.equal(codexModelSelection(catalog, previous).defaultEffort, "high");
  assert.deepEqual(changeCodexModel(catalog, previous, "other"), { model: "other", effort: "" });
  assert.deepEqual(changeCodexModel(catalog, previous, ""), { model: "", effort: "" });
  assert.equal(codexModelSelection(catalog, { model: "other", effort: "xhigh" }).valid, false);
  assert.equal(codexModelSelection(catalog, { model: "hidden", effort: "" }).valid, false);
  assert.equal(codexModelSelection(undefined, { model: "", effort: "" }).valid, true);
});
