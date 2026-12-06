import assert from "node:assert/strict";
import { test } from "node:test";
import type { TeamAgent } from "../packages/client/src/api/types";
import { setsReportsTo } from "../packages/client/src/lib/permissions";
import { mapColumns } from "../packages/client/src/lib/team-views";

const agent = (id: string, channelIds?: string[]): TeamAgent => ({
  id,
  name: id,
  handle: id,
  role: "",
  appearance: null,
  ownerUserId: null,
  capabilities: [],
  busy: false,
  channelIds,
  canTalk: true,
});

test("the map shows each agent once, in its first channel, with the others on its card", () => {
  const columns = mapColumns([agent("ada", ["c2", "c1"]), agent("atlas", ["c2"])], ["c1", "c2", "c3"]);
  assert.deepEqual(
    columns.map((c) => ({ channelId: c.channelId, agents: c.agents.map((p) => [p.agent.id, p.elsewhere]) })),
    [
      { channelId: "c1", agents: [["ada", ["c2"]]] },
      { channelId: "c2", agents: [["atlas", []]] },
    ],
  );
});

test("channels the viewer doesn't know are left out, and agents in none get their own column", () => {
  const agents = [agent("ada", ["hidden"]), agent("nina"), agent("lodi", ["c1"])];
  const columns = mapColumns(agents, ["c1"], (a) => a.id === "lodi");
  assert.deepEqual(
    columns.map((c) => ({ channelId: c.channelId, agents: c.agents.map((p) => p.agent.id) })),
    [{ channelId: null, agents: ["ada", "nina"] }],
  );
});

test("only the owner changes who an agent reports to, as the server allows", () => {
  assert.equal(setsReportsTo({ role: "owner" }), true);
  assert.equal(setsReportsTo({ role: "member" }), false);
  assert.equal(setsReportsTo(null), false);
});
