import assert from "node:assert/strict";
import test from "node:test";
import {
  knownToolOrder,
  PERSONAL_SIDEBAR_ITEMS,
  SIDEBAR_ITEMS,
  sidebarPlace,
} from "../packages/client/src/lib/sidebar-items";

// UI 2.0 decision 2: Calendar and Routines are one way in, Schedule (Calendar's row), with a tab each.

test("routines has no row of its own: it is the other tab of Schedule", () => {
  for (const order of [SIDEBAR_ITEMS, PERSONAL_SIDEBAR_ITEMS]) {
    assert.ok(order.includes("calendar"));
    assert.ok(!order.includes("routines"));
  }
  // An order saved before the change, with Routines in it, comes back without it and loses nothing else.
  const saved = knownToolOrder(["routines", "calendar", "issues"]);
  assert.ok(!saved.includes("routines"));
  assert.deepEqual(saved.slice(0, 2), ["calendar", "issues"]);
});

test("Schedule takes the place the person gave Routines, until they place Schedule itself", () => {
  // Nothing chosen: the mode's default.
  assert.equal(sidebarPlace({}, "calendar"), "more");
  // Routines kept in sight before: Schedule stays in sight.
  assert.equal(sidebarPlace({ routines: "always" }, "calendar"), "always");
  // A place given to Schedule (Calendar's row) wins.
  assert.equal(sidebarPlace({ routines: "always", calendar: "more" }, "calendar"), "more");
  // Other tools don't inherit anything.
  assert.equal(sidebarPlace({ routines: "always" }, "drive"), sidebarPlace({}, "drive"));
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
