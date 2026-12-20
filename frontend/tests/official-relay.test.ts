import assert from "node:assert/strict";
import test from "node:test";
import {
  OFFICIAL_ACCOUNT, OFFICIAL_REGISTER, isScopedInvitation, needsInviteRoute,
  canInviteDirect, canRegisterFromInvite, firstLinkAction, invitationActive, issuedDirectInvitation, issuedInvitation,
  loginLink, pairingMatches, type RelayAction,
  relayClient, relayPoll, type RelayState, selectedChannels,
} from "../apps/web/src/components/devices/official-relay";

const org = { id: "my home", role: "owner" as const };
const origin = "http://127.0.0.1:4310";
const login = "https://account.vortotech.com/connect/link";
const brandedLogin = "https://account.vortoone.com/connect/link";
const invitation = "https://account.vortotech.com/connect/h/a-Z_1#invite=" + "x".repeat(43);
const instantLink = (type: number) =>
  "https://vortoone.com/join/" + "a1".repeat(16) + "#invite=" +
  Buffer.from([type, ...Array(31).fill(255)]).toString("base64url");
const branded = instantLink(2);
const state: RelayState = {
  enabled: true, status: "online", inviteExpiresAt: Math.floor(Date.now() / 1000) + 600,
  loginUrl: "", linkCode: "", error: "", channels: [{ id: "demo", name: "Demo" }], channelIds: ["demo"],
  pending: [], devices: [],
};

test("management only exists on the owner's local Mac or Windows desktop", () => {
  const noAccess = () => assert.fail("Unexpected network call");
  for (const remote of ["https://app.example.com", "http://localhost.example.com", "http://192.168.0.1"]) {
    assert.equal(relayClient(org, "mac", remote, noAccess), null);
  }
  assert.equal(relayClient({ ...org, role: "member" }, "mac", origin, noAccess), null);
  assert.equal(relayClient(org, null, origin, noAccess), null);
  assert.equal(typeof relayClient(org, "mac", origin, noAccess), "function");
  assert.equal(typeof relayClient(org, "windows", origin, noAccess), "function");
  assert.equal(relayClient(org, "windows", "https://remote.example.com", noAccess), null);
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

test("both official host versions open the branded binding page without changing the host URL", () => {
  for (const loginUrl of [login, brandedLogin]) {
    const linking = Object.freeze({ ...state, status: "linking" as const, loginUrl, linkCode: "ABC2345678" });
    const url = loginLink(linking);
    assert.equal(url, brandedLogin + "#code=ABC2345678");
    assert.equal(new URL(url!).search, "");
    assert.equal(linking.loginUrl, loginUrl);
    assert.equal(loginLink({ ...linking, status: "online" }), null);
    for (const invalid of [
      loginUrl + "?code=000000", loginUrl + "#other", loginUrl + "/", loginUrl.replace("https:", "http:"),
      loginUrl.replace(".com/", ".com.example.org/"), loginUrl.replace("/link", "/other"),
    ]) assert.equal(loginLink({ ...linking, loginUrl: invalid }), null);
  }
});

test("custom origins never receive a binding code and polling follows connection state", () => {
  const linking = { ...state, status: "linking" as const, loginUrl: login, linkCode: "00ABC12345" };
  assert.equal(loginLink({ ...linking, loginUrl: "https://team.example.org/connect/link" }), null);
  for (const code of ["", "12345", "12345678901", "00ABC12345&action=bind", "00AB#12345", "00AB 12345"]) {
    assert.equal(loginLink({ ...linking, linkCode: code }), null);
  }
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

test("the host owner with invite permission gets the picker independently of custom address settings", () => {
  assert.equal(needsInviteRoute(true, false), false);
  assert.equal(needsInviteRoute(false, false), false);
  assert.equal(needsInviteRoute(true, true), true);
  assert.equal(needsInviteRoute(false, true), false);
  assert.equal(OFFICIAL_ACCOUNT, "https://account.vortoone.com/account");
  assert.equal(OFFICIAL_REGISTER, "https://account.vortoone.com/register");
});

test("first-time linking uses explicitly selected channels or creates a fresh private welcome channel", () => {
  assert.deepEqual(firstLinkAction([], [], "欢迎"), { action: "create", name: "欢迎", link: true });
  const available = [{ id: "private", name: "welcome" }, { id: "other", name: "Welcome-2" }];
  assert.deepEqual(firstLinkAction(available, [], "Welcome"), { action: "create", name: "Welcome-3", link: true });
  assert.deepEqual(firstLinkAction(available, ["private", "gone"], "Welcome"),
    { action: "start", channelIds: ["private"] });
});

test("signup is advertised only while both the host and account service support it", () => {
  const online = { ...state, directReady: true };
  const supported = { ...online, workspaceSignup: true };
  assert.equal(canRegisterFromInvite(supported), true);
  for (const legacy of [online, { ...online, workspaceSignup: false }]) {
    assert.equal(canRegisterFromInvite(legacy), false);
    assert.equal(canInviteDirect(legacy), true);
    assert.equal(issuedDirectInvitation(legacy, branded)?.kind, "member");
  }
  for (const unavailable of [
    { ...state, workspaceSignup: true }, { ...supported, directReady: false },
    { ...supported, status: "offline" as const }, { ...supported, status: "linking" as const },
    { ...supported, enabled: false }, { ...supported, error: "unreachable" },
    { ...supported, channelIds: [] },
  ]) assert.equal(canRegisterFromInvite(unavailable), false);
});

test("instant links require the exact branded route and member-link discriminator", () => {
  const direct = { ...state, directReady: true };
  assert.equal(issuedDirectInvitation(direct, branded)?.url, branded);
  assert.equal(issuedDirectInvitation(direct, branded)?.kind, "member");
  assert.equal(issuedInvitation(direct, branded, "member"), null);
  assert.equal(issuedInvitation(direct, branded, "self"), null);
  for (const bad of [
    invitation, instantLink(0), instantLink(1), instantLink(3),
    branded.replace("https:", "http:"), branded.replace("vortoone.com", "vortoone.com.example.org"),
    branded.replace("vortoone.com", "account.vortotech.com"), branded.replace("/join/", "/join/../join/"),
    branded.replace("a1", "A1"), branded.replace("a1", "a"), branded.replace("#invite=", "?invite="),
    branded.slice(0, -1), branded + "x", branded + "&extra=1",
  ]) assert.equal(issuedDirectInvitation(direct, bad), null);
});

test("direct member link and cancellation are explicit commands and never expose the secret in state", async () => {
  const direct = { ...state, directReady: true };
  const commands: RelayAction[] = [];
  const client = relayClient(org, "mac", origin, async (_path, init) => {
    assert.equal(init.method, "POST");
    const action: RelayAction = JSON.parse(String(init.body));
    commands.push(action);
    return action.action === "cancel_invite"
      ? Response.json({ ...direct, inviteExpiresAt: 0, url: "" })
      : Response.json({ ...direct, url: branded });
  });
  assert.ok(client);
  let received = 0;
  const result = await client({ action: "invite_direct", kind: "member", channelIds: ["demo"] }, undefined, (issued) => {
    assert.equal(issued.kind, "member");
    assert.equal(issued.url, branded);
    received++;
  });
  assert.deepEqual(result, direct);
  const canceled = await client({ action: "cancel_invite" }, undefined, () => assert.fail("unexpected link"));
  assert.equal(canceled.inviteExpiresAt, 0);
  assert.equal("url" in canceled, false);
  assert.equal(received, 1);
  await assert.rejects(client({ action: "invite_direct", kind: "self", channelIds: ["demo"] } as unknown as RelayAction));
  await assert.rejects(client({ action: "invite_direct", kind: "member", channelIds: [] }));
  assert.deepEqual(commands, [
    { action: "invite_direct", kind: "member", channelIds: ["demo"] }, { action: "cancel_invite" },
  ]);
});

test("unavailable clients or unreviewable channels never surface a direct invitation", async () => {
  const direct = { ...state, directReady: true };
  assert.equal(canInviteDirect(direct), true);
  for (const invalid of [
    state, { ...direct, directReady: false }, { ...direct, enabled: false },
    { ...direct, status: "offline" as const }, { ...direct, error: "unavailable" },
    { ...direct, channelIds: [] }, { ...direct, channelIds: ["demo", "unknown"] },
  ]) {
    assert.equal(canInviteDirect(invalid), false);
    const client = relayClient(org, "mac", origin, async () => Response.json({ ...invalid, url: branded }));
    assert.ok(client);
    await assert.rejects(client({ action: "invite_direct", kind: "member", channelIds: ["demo"] },
      undefined, () => assert.fail()));
  }
  const changed = relayClient(org, "mac", origin, async () => Response.json({ ...direct, url: branded }));
  assert.ok(changed);
  await assert.rejects(changed({ action: "invite_direct", kind: "member", channelIds: ["different"] },
    undefined, () => assert.fail()));
});

test("changing a scoped invitation to an ordinary channel invite must be explicit", () => {
  assert.equal(isScopedInvitation(), false);
  assert.equal(isScopedInvitation({ emails: [], agentIds: [], roleIds: [] }), false);
  for (const choice of [{ emails: ["another@example.org"] }, { roleIds: ["r"] }, { channelId: "c" },
    { channelIds: ["c"] }, { agentIds: ["a"] }, { exact: true }]) {
    assert.equal(isScopedInvitation(choice), true);
  }
});
