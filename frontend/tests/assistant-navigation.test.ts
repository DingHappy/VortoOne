import assert from "node:assert/strict";
import test from "node:test";
import { agentSections } from "../packages/client/src/lib/agent-groups";
import { agoraGlyph } from "../packages/client/src/lib/agora";
import { isCoordinationAssistant, isMainChannelAgent } from "../packages/client/src/lib/channel-access";
import {
  dayOnePins, homeRecipient, isSidebarAssistant, isSidebarSpecialist, pinsOf, SIDEBAR_VIEW_DEFAULT, togglePin,
} from "../packages/client/src/lib/sidebar-view";

const main = { id: "main", handle: "assistant", channelJoinable: true, name: "Renamed", ownerUserId: "owner" };
const personal = { id: "mine", assistantKind: "personal" as const, channelJoinable: false };
const alex = { id: "alex", handle: "assistant", name: "Alex", ownerUserId: "owner", personalCodex: true, canTalk: true };

test("Home defaults to this viewer's assistant regardless of agent order, preserving explicit picks", () => {
  const mine = { ...personal, ownerUserId: "me" };
  const other = { ...personal, id: "theirs", ownerUserId: "other" };
  const visible = [alex, other, mine, main];
  assert.equal(homeRecipient(visible, "owner", "owner", null), main);
  assert.equal(homeRecipient(visible, "member", "me", null), mine);
  assert.equal(homeRecipient(visible, "member", "me", main.id), undefined);
  assert.equal(homeRecipient(visible, "member", "me", other.id), undefined);
  assert.equal(homeRecipient(visible, "member", "me", alex.id), alex);
  assert.equal(homeRecipient([mine], "member", "me", alex.id), undefined);
  assert.equal(homeRecipient([alex], "owner", "owner", null), undefined);
  assert.equal(homeRecipient([{ ...main, canTalk: false }, alex], "owner", "owner", null), undefined);
});

test("a pending decision never pulses or changes the signed-in viewer's count, even during work", () => {
  const pending = { agentId: "alex", work: {
    state: "you" as const, ask: "approval" as const, since: "2026-12-17", runId: "r", channelId: null,
    channelKind: null, channelName: null, threadId: null, messageId: null, forAgentId: null, routine: false, count: 1,
  } };
  assert.deepEqual(agoraGlyph([pending], 0), { mark: "idle", waiting: 0, working: 0, agentId: null });
  assert.deepEqual(agoraGlyph([pending], 7), { mark: "idle", waiting: 7, working: 0, agentId: null });
  assert.deepEqual(agoraGlyph([pending], 73, new Set(["working"])),
    { mark: "working", waiting: 73, working: 1, agentId: "working" });
});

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
