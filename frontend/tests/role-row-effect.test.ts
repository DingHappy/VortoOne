import assert from "node:assert/strict";
import test from "node:test";
import { rowEffect } from "../packages/client/src/lib/roles";

test("a row the server names as not enforced says so (ADR-039)", () => {
  const roles = { notEnforced: ["view_audit", "approve_actions"], partlyEnforced: ["configure"] };
  assert.equal(rowEffect(roles, "view_audit"), "none");
  assert.equal(rowEffect(roles, "configure"), "partly");
  assert.equal(rowEffect(roles, "invite_people"), "full");
});

test("an older server that sends neither list keeps every row as before", () => {
  assert.equal(rowEffect({}, "view_audit"), "full");
});
