import assert from "node:assert/strict";
import test from "node:test";
import { addressForInvite, directGrants, directInviteReceipt, selfHostedOrigin } from "../apps/web/src/components/invite/direct-invitation";

const email = "member@example.test";
const origin = "https://team.example.test";
const made = { email, status: "invited" as const, url: "/invite/sample" };

test("direct invitations carry roles without unsupported channel or agent assignments", () => {
  assert.deepEqual(directGrants(["editor"]), { roleIds: ["editor"], channelIds: [], agentIds: [] });
  assert.deepEqual(directGrants([]), { roleIds: [], channelIds: [], agentIds: [] });
});

test("a created invitation yields a per-recipient link, never an email-delivery claim", () => {
  const receipt = { email, status: "ready", url: origin + made.url };
  assert.deepEqual(directInviteReceipt(made, origin), receipt);
  assert.deepEqual(directInviteReceipt({ ...made, url: receipt.url }, "http://127.0.0.1:60719"), receipt);
  for (const status of ["invalid_email", "already_member", "already_invited"] as const) {
    assert.deepEqual(directInviteReceipt({ ...made, status }, origin), { email, status, url: null });
  }
});

test("never offer a local-only, missing or malformed receipt for sharing", () => {
  const local = { email, status: "local", url: null };
  assert.deepEqual(directInviteReceipt(made, "http://127.0.0.1:60719"), local);
  assert.deepEqual(directInviteReceipt({ ...made, url: "http://[::1]/invite/sample" }, origin), local);
  for (const url of [undefined, "", "/invite/", "file:///invite/sample", "https://team.example.test/login"]) {
    assert.deepEqual(directInviteReceipt({ ...made, url }, origin), { email, status: "unavailable", url: null });
  }
});

test("self-hosted invitations keep the explicit HTTPS origin and reject test domains and pasted secrets", () => {
  assert.equal(selfHostedOrigin(" https://Team.example.org:8443/ "), "https://team.example.org:8443");
  assert.equal(selfHostedOrigin("https://home.example.com"), "https://home.example.com");
  assert.equal(selfHostedOrigin("https://office.tail1234.ts.net"), "https://office.tail1234.ts.net");
  for (const value of [
    "", "http://home.example.com", "https://home.vortoone.test", "https://happy.home.vortoone.test",
    "https://HAPPY.home.VortoOne.test.:8443", "https://test%2ehome.vortoone.test", "https://localhost:8080",
    "https://127.0.0.1", "https://[::1]", "https://user:pw@home.example.com", "https://home.example.com:0",
    "https://home.example.com/path", "https://vortoone.com/join/route#invite=secret",
    "https://home.example.com/?code=abc", "https://home.example.com#token=abc",
  ]) assert.equal(selfHostedOrigin(value), null, value);
});

test("invitation settings never substitute a mobile URL or replace an existing tunnel", () => {
  const off = { mode: "off" as const, tunnelRunning: false, effectiveOrigin: "https://mobile.example.com" };
  assert.deepEqual(addressForInvite(off, false), { state: "enter" });
  assert.deepEqual(addressForInvite(off, true), { state: "ready", origin: null });
  assert.deepEqual(addressForInvite({ ...off, inviteOrigin: null }, true), { state: "check" });
  assert.deepEqual(addressForInvite({ ...off, inviteOrigin: origin }, false), { state: "ready", origin });
  assert.deepEqual(addressForInvite({ ...off, inviteOrigin: "https://team.home.vortoone.test" }, true), { state: "check" });
  for (const mode of ["cloudflare", "tailscale", "custom"] as const) {
    assert.deepEqual(addressForInvite({ ...off, mode, inviteOrigin: null }, true), { state: "check" });
    assert.deepEqual(addressForInvite({ ...off, mode, inviteOrigin: origin }, false), { state: "ready", origin });
  }
  assert.deepEqual(addressForInvite({ ...off, tunnelRunning: true }), { state: "check" });
});
