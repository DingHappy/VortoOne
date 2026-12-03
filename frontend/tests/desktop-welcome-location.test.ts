import assert from "node:assert/strict";
import test from "node:test";
import { connectionInput, connectOutcome, linkView, serverLocation, typedServer } from "../apps/desktop/src/control/first-run";
import { connectLink, parseConnectLink } from "../packages/client/src/lib/server";

test("workspace entry accepts a complete native link and keeps its sign-in token for the link flow", () => {
  const server = "https://home.example";
  const token = "a".repeat(32);
  const raw = connectLink(server, { token });
  const input = connectionInput(`  ${raw}\n`);
  assert.equal(input.kind, "link");
  assert.deepEqual(parseConnectLink(input.raw), { server, token });
  assert.deepEqual(connectionInput("home.example"), { kind: "server", target: { ok: true, server } });
  const invalid = connectionInput(`vortoone://connect?server=${encodeURIComponent(server)}&token=${token}`);
  assert.equal(invalid.kind, "link");
  assert.equal(parseConnectLink(invalid.raw), null);
});

test("a native link with a sign-in or claim remains on its issuer's origin", () => {
  const server = "https://home.example";
  const advertised = { ok: true, server: "https://alias.example", instance: {} } as Parameters<typeof linkView>[1];
  const owner = { ok: true, server: "https://alias.example", instance: { ownerClaim: true } } as Parameters<typeof linkView>[1];
  const token = "a".repeat(32);

  const signIn = linkView({ server, token }, advertised, null);
  const claim = linkView({ server, claim: token }, owner, null);
  assert.equal(signIn.kind, "ask");
  assert.equal(claim.kind, "ask");
  assert.equal(signIn.server, server);
  assert.equal(claim.server, server);
});

test("pasting an invitation carries its path and mail proof to the server it came from", () => {
  const server = "https://home.example";
  const token = "a".repeat(32);
  const proof = "b".repeat(43);
  const page = `/invite/${token}?mail=${proof}`;
  assert.deepEqual(typedServer(`${server}${page}&unused=1#fragment`), { ok: true, server, page });
  const advertised = { ok: true, server: "https://alias.example", instance: {} } as const;
  assert.deepEqual(connectOutcome(server, advertised as Parameters<typeof connectOutcome>[1], [], page), {
    kind: "use",
    server,
    page,
  });
  assert.equal(typedServer(`https://name:password@home.example/invite/${token}`).ok, false);
  assert.equal(typedServer(`http://home.example/invite/${token}`).ok, false);
  assert.equal(typedServer(`${server}/invite/${token}/other`).ok, false);
  assert.deepEqual(typedServer(`${server}/login`), { ok: true, server });
});

test("a bundled server opens the local installer and a remote choice opens address entry", () => {
  assert.deepEqual(serverLocation("here", true), {
    place: "here",
    next: "here",
  });
  assert.deepEqual(serverLocation("box", true), {
    place: "box",
    next: "connect",
  });
});

test("without a bundled server local artwork and continuation fall back to remote", () => {
  assert.deepEqual(serverLocation("here", false), {
    place: "box",
    next: "connect",
  });
  assert.deepEqual(serverLocation("box", false), {
    place: "box",
    next: "connect",
  });
});

test("cloud artwork can be previewed and never has a destination", () => {
  assert.deepEqual(serverLocation("cloud", true), {
    place: "cloud",
    next: null,
  });
  assert.deepEqual(serverLocation("cloud", false), {
    place: "cloud",
    next: null,
  });
});
