import assert from "node:assert/strict";
import test from "node:test";
import {
  OFFICIAL_ACCOUNT, OFFICIAL_REGISTER, isScopedInvitation, needsInviteRoute,
  invitationActive, issuedInvitation, loginLink, pairingMatches, type RelayAction,
  relayClient, relayPoll, type RelayState, selectedChannels,
} from "../apps/web/src/components/devices/official-relay";

const org = { id: "my home", role: "owner" as const };
const origin = "http://127.0.0.1:4310";
const login = "https://account.vortotech.com/connect/link";
const invitation = "https://account.vortotech.com/connect/h/a-Z_1#invite=" + "x".repeat(43);
const state: RelayState = {
  enabled: true, status: "online", inviteExpiresAt: Math.floor(Date.now() / 1000) + 600,
  loginUrl: "", linkCode: "", error: "", channels: [{ id: "demo", name: "Demo" }], channelIds: ["demo"],
  pending: [], devices: [],
};

test("management only exists on the owner's local Mac desktop", () => {
  const noAccess = () => assert.fail("Unexpected network call");
  for (const remote of ["https://app.example.com", "http://localhost.example.com", "http://192.168.0.1"]) {
    assert.equal(relayClient(org, "mac", remote, noAccess), null);
  }
  assert.equal(relayClient({ ...org, role: "member" }, "mac", origin, noAccess), null);
  assert.equal(relayClient(org, null, origin, noAccess), null);
  assert.equal(typeof relayClient(org, "mac", origin, noAccess), "function");
});

test("reading never starts a connection and private invite fragments never reach query data", async () => {
  const sent: (RelayAction | undefined)[] = [];
  const client = relayClient(org, "mac", origin, async (path, init) => {
    assert.equal(path, "/api/app/organizations/my%20home/official-relay");
    assert.equal(init.method, init.body ? "POST" : "GET");
    assert.equal(init.cache, "no-store");
    assert.equal(init.mode, "same-origin");
    assert.equal(init.redirect, "error");
    sent.push(init.body ? JSON.parse(String(init.body)) : undefined);
    return Response.json({ ...state, url: invitation });
  });
  assert.ok(client);
  let issued = 0;
  assert.deepEqual(await client(undefined, undefined, () => issued++), state);
  assert.deepEqual(sent, [undefined]);
  await assert.rejects(client({ action: "start", channelIds: [] }));
  const commands: RelayAction[] = [
    { action: "start", channelIds: ["demo"] }, { action: "invite", kind: "self" }, { action: "invite", kind: "member" },
    { action: "approve", id: "d1" }, { action: "reject", id: "d2" }, { action: "revoke", id: "d1" }, { action: "stop" },
  ];
  for (const command of commands) {
    const result = await client(command, undefined, () => issued++);
    assert.equal("url" in result, false);
  }
  assert.deepEqual(sent, [undefined, ...commands]);
  assert.equal(issued, 2);
});

test("the login page has no embedded code, and polling follows connection state", () => {
  const linking = { ...state, status: "linking" as const, loginUrl: login, linkCode: "000000" };
  assert.equal(loginLink(linking), login);
  for (const invalid of [login + "?code=000000", login + "#other", "https://account.vortotech.com.example.com/connect/link"]) {
    assert.equal(loginLink({ ...linking, loginUrl: invalid }), null);
  }
  assert.equal(loginLink({ ...linking, linkCode: "" }), null);
  assert.equal(relayPoll({ ...state, status: "off" }), false);
  assert.ok(relayPoll(linking));
  assert.ok(relayPoll(state));
});

test("one-time invitations require the official URL, expire locally within ten minutes and follow revocation", () => {
  const now = 10_000;
  const online = { ...state, inviteExpiresAt: 1_000 };
  const issued = issuedInvitation(online, invitation, "member", now);
  assert.ok(issued);
  assert.equal(issued.kind, "member");
  assert.equal(invitationActive(online, issued, now), true);
  assert.equal(invitationActive(online, issued, now + 600_000), false);
  assert.equal(invitationActive({ ...online, inviteExpiresAt: 0 }, issued, now), false);
  assert.equal(invitationActive({ ...online, inviteExpiresAt: 900 }, issued, now), false);
  assert.equal(invitationActive({ ...online, status: "off" }, issued, now), false);
  assert.equal(issuedInvitation({ ...online, inviteExpiresAt: 9 }, invitation, "member", now), null);
  for (const bad of [
    invitation.replace("#invite=", "?invite="), invitation.replace("https:", "http:"),
    invitation.replace(".com/", ".com.bad.test/"), invitation.replace("a-Z_1", "../outside"),
    invitation.slice(0, -1), invitation + "x", invitation + "&more", login,
  ]) assert.equal(issuedInvitation(online, bad, "member", now), null);
});

test("selection stays within available channels and verification belongs to one exact pairing request", () => {
  assert.deepEqual(selectedChannels(state.channels, []), []);
  assert.deepEqual(selectedChannels(state.channels, ["gone", "demo"]), ["demo"]);
  const checked = { id: "one", name: "Other Mac", code: "000001", email: "sample@example.test", kind: "self" as const };
  assert.ok(pairingMatches(checked, { ...checked }));
  assert.equal(pairingMatches(checked, null), false);
  assert.equal(pairingMatches({ ...checked, kind: "member" }, checked), false);
  assert.equal(pairingMatches({ ...checked, email: "new@example.test" }, checked), false);
  assert.equal(pairingMatches({ ...checked, id: "two" }, checked), false);
  assert.equal(pairingMatches({ ...checked, code: "000002" }, checked), false);
  assert.equal(pairingMatches({ ...checked, name: "Unknown" }, checked), false);
  assert.equal(pairingMatches({ ...checked, code: "" }, { ...checked, code: "" }), false);
});

test("only local Mac owners without a configured direct origin choose an invitation route", () => {
  assert.equal(needsInviteRoute(true, false), true);
  assert.equal(needsInviteRoute(false, false), false);
  assert.equal(needsInviteRoute(true, true), false);
  assert.equal(needsInviteRoute(true, undefined), false);
  assert.equal(needsInviteRoute(false, true), false);
  assert.equal(OFFICIAL_ACCOUNT, "https://account.vortotech.com/account");
  assert.equal(OFFICIAL_REGISTER, "https://account.vortotech.com/register");
});

test("changing a scoped invitation to an ordinary channel invite must be explicit", () => {
  assert.equal(isScopedInvitation(), false);
  assert.equal(isScopedInvitation({ emails: [], agentIds: [], roleIds: [] }), false);
  for (const choice of [{ emails: ["another@example.org"] }, { roleIds: ["r"] }, { channelId: "c" },
    { channelIds: ["c"] }, { agentIds: ["a"] }, { exact: true }]) {
    assert.equal(isScopedInvitation(choice), true);
  }
});
