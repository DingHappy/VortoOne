import assert from "node:assert/strict";
import test from "node:test";
import { isSidebarTab, tabOfPage } from "../apps/web/src/lib/sidebar-tab";

// UI 2.0 decision 4: the open page chooses the collaboration tab it belongs to, as a click on it would.

const org = "/org/00000000-0000-4000-8000-000000000001";
const dms: Record<string, "agent" | "person"> = { "dm-ada": "agent", "dm-bo": "person" };
const dmWith = (id: string) => dms[id];

test("a channel opens Channels; a DM opened as a channel opens its other side's tab", () => {
  assert.equal(tabOfPage(`${org}/c/general`, dmWith), "channels");
  assert.equal(tabOfPage(`${org}/c/dm-ada`, dmWith), "agents");
  assert.equal(tabOfPage(`${org}/c/dm-bo`, dmWith), "people");
  assert.equal(tabOfPage(`${org}/c/general/thread/1`, dmWith), "channels");
});

test("an agent's pages open Agents, a person's open Members", () => {
  assert.equal(tabOfPage(`${org}/dm/agent/a1`, dmWith), "agents");
  assert.equal(tabOfPage(`${org}/agents/a1`, dmWith), "agents");
  assert.equal(tabOfPage(`${org}/team`, dmWith), "agents");
  assert.equal(tabOfPage(`${org}/dm/person/u1`, dmWith), "people");
  assert.equal(tabOfPage(`${org}/members`, dmWith), "people");
});

test("a workspace's page keeps the tab last chosen", () => {
  for (const page of ["home", "issues", "calendar", "wiki", "codex-sessions", "threads", "settings/profile"]) {
    assert.equal(tabOfPage(`${org}/${page}`, dmWith), null, page);
  }
  assert.equal(tabOfPage(`${org}/c`, dmWith), null);
});

test("only the three tabs are remembered", () => {
  assert.ok(isSidebarTab("agents"));
  assert.ok(!isSidebarTab("tools"));
  assert.ok(!isSidebarTab(null));
});
