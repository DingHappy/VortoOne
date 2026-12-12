import assert from "node:assert/strict";
import test from "node:test";
import { agentSections } from "../packages/client/src/lib/agent-groups";
import { isCoordinationAssistant, isMainChannelAgent } from "../packages/client/src/lib/channel-access";
import {
  dayOnePins, isSidebarAssistant, isSidebarSpecialist, pinsOf, SIDEBAR_VIEW_DEFAULT, togglePin,
} from "../packages/client/src/lib/sidebar-view";

const main = { id: "main", handle: "assistant", channelJoinable: true, name: "Renamed", ownerUserId: "owner" };
const personal = { id: "mine", assistantKind: "personal" as const, channelJoinable: false };
const alex = { id: "alex", handle: "assistant", name: "Alex", ownerUserId: "owner", personalCodex: true, canTalk: true };

test("the fixed row is viewer-specific and never inferred from a name, handle or subscription", () => {
  const directory = [alex, personal, main];
  assert.equal(directory.find((agent) => isSidebarAssistant(agent, "owner")), main);
  assert.equal(directory.find((agent) => isSidebarAssistant(agent, "member")), personal);
  assert.equal(isSidebarAssistant({ ...main, canTalk: false }, "owner"), false);
  assert.equal(isSidebarAssistant({ ...personal, canTalk: false }, "member"), false);
  assert.equal(isSidebarAssistant(main, "member"), false);
  assert.equal(isSidebarAssistant(personal, "owner"), false);
  assert.equal(isCoordinationAssistant({ assistantKind: "main" }), true);
  assert.equal(isCoordinationAssistant(undefined), false);
  assert.equal(isMainChannelAgent(personal), false);
  assert.equal(isMainChannelAgent({ channelJoinable: false }), false);
  assert.equal(isSidebarSpecialist({ builtin: "right_hand" }), false);
  assert.equal(isSidebarAssistant({ builtin: "right_hand" }, "owner"), false);
  assert.deepEqual(directory.filter(isSidebarSpecialist), [alex]);
});

test("a historical group or pin cannot duplicate the assistant or consume a specialist slot", () => {
  const agents = [main, alex].filter(isSidebarSpecialist);
  const sections = agentSections(agents, [{ id: "dev", name: "Dev", agentIds: ["main", "alex"] }], (a) => a.id);
  assert.deepEqual(sections.groups[0]?.items, [alex]);
  assert.deepEqual(dayOnePins(agents, "owner"), ["alex"]);
  const view = { ...SIDEBAR_VIEW_DEFAULT, pins: { agents: ["main", "a", "b", "c", "d"], people: ["p"], channels: ["ch"] } };
  const pins = pinsOf(view, [], { agents: ["a", "b", "c", "d", "alex"] });
  assert.deepEqual(togglePin(pins, "agents", "alex"), { ...view.pins, agents: ["alex", "a", "b", "c", "d"] });
  assert.deepEqual(pinsOf(view, [], { agents: [] }), { ...view.pins, agents: [] });
  assert.deepEqual(pinsOf(view, [], { agents: undefined }), view.pins);
});
