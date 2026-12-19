import assert from "node:assert/strict";
import test from "node:test";
import {
  knownToolOrder,
  PERSONAL_SIDEBAR_ITEMS,
  SIDEBAR_ITEMS,
  sidebarPlace,
} from "../packages/client/src/lib/sidebar-items";

// UI 2.0: Calendar and Routines each have their own top-level sidebar entry.

test("calendar and routines each have their own row", () => {
  for (const order of [SIDEBAR_ITEMS, PERSONAL_SIDEBAR_ITEMS]) {
    assert.ok(order.includes("calendar"));
    assert.ok(order.includes("routines"));
  }
  const saved = knownToolOrder(["routines", "calendar", "issues"]);
  assert.deepEqual(saved.slice(0, 3), ["routines", "calendar", "issues"]);
});

test("calendar and routines keep their own sidebar placement independently", () => {
  assert.equal(sidebarPlace({}, "calendar"), "more");
  assert.equal(sidebarPlace({}, "routines"), "more");
  assert.equal(sidebarPlace({ routines: "always" }, "calendar"), "more");
  assert.equal(sidebarPlace({ routines: "always" }, "routines"), "always");
  assert.equal(sidebarPlace({ calendar: "always" }, "calendar"), "always");
});

// UI 2.0 decision 7: Wiki and Drive are one way in, the Knowledge base (Wiki's row), with Drive in its tree.

test("drive has no row of its own: it lives in the Knowledge base", () => {
  for (const order of [SIDEBAR_ITEMS, PERSONAL_SIDEBAR_ITEMS]) {
    assert.ok(order.includes("wiki"));
    assert.ok(!order.includes("drive"));
  }
  assert.ok(!knownToolOrder(["drive", "wiki"]).includes("drive"));
});

test("the Knowledge base is in sight where Drive was, and keeps a place the person gave Drive", () => {
  // A team had Drive in sight by default: the Knowledge base takes that.
  assert.equal(sidebarPlace({}, "wiki"), "always");
  // A personal workspace keeps every tool in More, as before.
  assert.equal(sidebarPlace({}, "wiki", true), "more");
  // Someone who put Drive away finds the Knowledge base there too, until they place it.
  assert.equal(sidebarPlace({ drive: "more" }, "wiki"), "more");
  assert.equal(sidebarPlace({ drive: "more", wiki: "always" }, "wiki"), "always");
});
