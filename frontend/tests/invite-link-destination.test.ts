import assert from "node:assert/strict";
import test from "node:test";
import { inviteLinkDestination } from "../packages/client/src/lib/invite-start";

test("links for localhost spellings and loopback IPv4 or IPv6 are identified before display or copy", () => {
  for (const address of [
    "localhost:50700", "localhost.:50700", "site.localhost:50700", "127.9.8.7:50700",
    "[::1]:50700", "[0:0:0:0:0:0:0:1]:50700", "[::ffff:127.0.0.1]:50700", "0.0.0.0:50700", "[::]:50700",
  ]) {
    assert.equal(inviteLinkDestination(`http://${address}/invite/sample`)?.local, true, address);
  }
});

test("public, private-network and non-loopback IPv6 links keep normal copy behavior", () => {
  for (const url of [
    "https://workspace.example.com/invite/sample", "https://workspace.tailnet.ts.net:8443/invite/sample",
    "http://192.168.1.12:50700/invite/sample", "https://[2001:db8::7]/invite/sample",
    "https://[::ffff:192.168.1.12]/invite/sample",
  ]) {
    assert.deepEqual(inviteLinkDestination(url), { url: new URL(url).href, local: false });
  }
});

test("legacy root-relative links use the actual origin and invalid destinations cannot be copied", () => {
  assert.deepEqual(inviteLinkDestination("/invite/sample", "http://[::1]:50700"), {
    url: "http://[::1]:50700/invite/sample", local: true,
  });
  assert.deepEqual(inviteLinkDestination("/invite/sample", "https://workspace.example.com"), {
    url: "https://workspace.example.com/invite/sample", local: false,
  });
  for (const url of ["", "/invite/sample", "//workspace.example.com/invite/sample",
    "https://user@example.com/invite/sample", "file:///invite/sample"]) {
    assert.equal(inviteLinkDestination(url), null);
  }
});

test("local DDNS previews never reach the copy action, including on an older or relative invite", () => {
  for (const host of ["home.vortoone.test", "demo.home.vortoone.test.:8443", "demo%2ehome.VortoOne.test"]) {
    const origin = "https://" + host;
    assert.equal(inviteLinkDestination(origin + "/invite/sample"), null);
    assert.equal(inviteLinkDestination("/invite/sample", origin), null);
  }
  assert.equal(inviteLinkDestination("https://home.vortoone.test.example.org/invite/sample")?.local, false);
});
