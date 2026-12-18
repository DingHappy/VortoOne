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
