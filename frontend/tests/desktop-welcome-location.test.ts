import assert from "node:assert/strict";
import test from "node:test";
import { connectionInput, connectOutcome, isWorkspaceInvitation, linkView, typedServer } from "../apps/desktop/src/control/first-run";
import { hereView, NO_SERVER } from "../apps/desktop/src/control/local-server";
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

test("the invitation entry handles native and web invites without treating a bare address as an invitation", () => {
  const server = "https://home.example";
  const token = "a".repeat(32);
  const raw = connectLink(server, { token });
  assert.deepEqual(connectionInput(raw, true), { kind: "link", raw });
  const path = `/invite/${token}?join=1`;
  assert.deepEqual(connectionInput(`${server}${path}`, true), { kind: "server", target: { ok: true, server, page: path } });
  const invalid = { kind: "server", target: { ok: false, problem: "invalid-invite", host: "" } };
  assert.deepEqual(connectionInput(server, true), invalid);
  assert.deepEqual(connectionInput(`${server}/invite`, true), invalid);
  assert.deepEqual(connectionInput("not a URL", true), invalid);
  assert.deepEqual(connectionInput(server), { kind: "server", target: { ok: true, server } });
});

test("invitation-only entry keeps the insecure remote HTTP error", () => {
  assert.deepEqual(connectionInput("http://home.example/invite/a", true), {
    kind: "server",
    target: { ok: false, problem: "http", host: "home.example" },
  });
});

test("official member and legacy invitations never go to server discovery", () => {
  for (const prefix of [
    "https://vortoone.com/join/", "https://account.vortoone.com/connect/h/",
    "https://account.vortotech.com/connect/h/", "vortoone://join/", "vortoone-preview://join/",
  ]) {
    for (const kind of [0, 1, 2]) {
      const secret = Buffer.from([kind, ...Array(31).fill(255)]).toString("base64url");
      const raw = prefix + "af29".repeat(8) + "#invite=" + secret;
      assert.ok(isWorkspaceInvitation(raw));
      for (const inviteOnly of [true, false]) {
        assert.deepEqual(connectionInput(" " + raw + "\n", inviteOnly), {kind: "link", raw});
      }
    }
  }
});

test("malformed relay links neither disclose their origin to discovery nor echo the invitation", () => {
  const route = "af29".repeat(8);
  const secret = Buffer.from([2, ...Array(31).fill(0)]).toString("base64url");
  const path = route + "#invite=" + secret;
  const raw = "https://vortoone.com/join/" + path;
  for (const link of [
    "https://vortoone.com.other.example/join/" + path,
    "https://account.vortoone.com:443/connect/h/" + path,
    "http://vortoone.com/join/" + path,
    "https://user@vortoone.com/join/" + path,
    "https://vortoone.com/join/" + route + "?invite=" + secret,
    "vortoone://join/" + path + "&route=" + route,
    "vortoone-preview://join/" + path + "#extra",
    raw.replace(route, route.toUpperCase()), raw.replace(route, route.slice(1)),
    raw + "=", raw.slice(0, -1), raw.slice(0, -1) + "B", raw.replace(secret, "A8" + secret.slice(2)),
  ]) {
    assert.ok(!isWorkspaceInvitation(link));
    for (const inviteOnly of [true, false]) {
      assert.deepEqual(connectionInput(link, inviteOnly), {
        kind: "server", target: {ok: false, problem: "invalid-invite", host: ""},
      });
    }
  }
});

test("local start offers Open only when the bundled server is running with an address", () => {
  const local = { ...NO_SERVER, installed: "app", run: true, owner: true } as const;
  const url = "http://127.0.0.1:50700";
  const publicUrl = "https://here.example";
  assert.deepEqual(hereView({ ...local, phase: "starting" }, null), {
    kind: "waiting", reason: "starting",
  });
  assert.deepEqual(hereView({ ...local, phase: "restarting" }, null), {
    kind: "waiting", reason: "starting",
  });
  assert.deepEqual(hereView({ ...local, phase: "updating", publicUrl }, null), {
    kind: "waiting", reason: "migrating",
  });
  assert.deepEqual(hereView({ ...local, phase: "failing", publicUrl }, null), {
    kind: "waiting", reason: "failing",
  });
  assert.deepEqual(hereView({ ...local, phase: "stopped", held: true }, null), {
    kind: "waiting", reason: "stopped",
  });
  assert.deepEqual(hereView({ ...local, phase: "running" }, null), {
    kind: "waiting", reason: "stopped",
  });
  assert.deepEqual(hereView({ ...local, phase: "running", url }, null), { kind: "running", server: url });
  assert.deepEqual(hereView({ ...local, phase: "running", url, publicUrl }, null), {
    kind: "running", server: publicUrl,
  });
});

test("local start still handles an empty install and a workspace waiting for its owner", () => {
  assert.deepEqual(hereView(NO_SERVER, null), { kind: "form", ask: true });
  assert.deepEqual(hereView({ ...NO_SERVER, installed: "app", run: true, owner: false }, null), {
    kind: "form", ask: true,
  });
});
