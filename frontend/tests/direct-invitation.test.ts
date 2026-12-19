import assert from "node:assert/strict";
import test from "node:test";
import { directGrants, directInviteReceipt } from "../apps/web/src/components/invite/direct-invitation";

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
