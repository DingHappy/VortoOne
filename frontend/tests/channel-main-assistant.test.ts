import assert from "node:assert/strict";
import test from "node:test";
import { channelAliasAgent, mainChannelMentionHandle } from "../packages/client/src/lib/channel-access";

const main = { id: "main", handle: "assistant", channelJoinable: true };
const specialist = { id: "staff", handle: "research" };
const legacyAssistant = { id: "staff-assistant", handle: "assistant" };
const legacyVorto = { id: "staff-vorto", handle: "vortoone" };

test("the main assistant can be mentioned by either name once enrolled", () => {
  assert.equal(mainChannelMentionHandle([specialist]), undefined);
  assert.equal(channelAliasAgent("VortoOne", [specialist]), undefined);
  assert.equal(mainChannelMentionHandle([specialist, main]), "assistant");
  assert.equal(channelAliasAgent("ASSISTANT", [specialist, main]), main);
  assert.equal(channelAliasAgent("vortoONE", [specialist, main]), main);
});

test("joined specialists keep their handles and autocomplete picks a safe alias for the main assistant", () => {
  assert.equal(channelAliasAgent("assistant", [main, legacyAssistant]), legacyAssistant);
  assert.equal(mainChannelMentionHandle([main, legacyAssistant]), "VortoOne");
  assert.equal(channelAliasAgent("VortoOne", [main, legacyVorto]), legacyVorto);
  assert.equal(mainChannelMentionHandle([main, legacyVorto]), "assistant");
  assert.equal(mainChannelMentionHandle([main, legacyAssistant, legacyVorto]), undefined);
});
