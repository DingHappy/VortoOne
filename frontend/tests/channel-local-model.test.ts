import assert from "node:assert/strict";
import test from "node:test";
import { canJoinLocalChannel } from "../packages/client/src/lib/channel-access";

test("invite-only local inference admits active native specialists only", () => {
  const specialist = { supportsMemberPolicy: true, canTalk: true };
  assert.equal(canJoinLocalChannel(specialist), true);
  assert.equal(canJoinLocalChannel({}), false);
  for (const extra of [
    { channelJoinable: true }, { assistantKind: "personal" as const }, { localSubscription: true },
    { harnessId: "external" }, { personalCodex: true }, { writesCode: true },
    { joinsTeamChannels: false }, { supportsMemberPolicy: false }, { canTalk: false },
  ]) {
    assert.equal(canJoinLocalChannel({ ...specialist, ...extra }), false);
  }
});