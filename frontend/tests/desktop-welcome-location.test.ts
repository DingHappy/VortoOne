import assert from "node:assert/strict";
import test from "node:test";
import { connectOutcome, serverLocation, typedServer } from "../apps/desktop/src/control/first-run";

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
