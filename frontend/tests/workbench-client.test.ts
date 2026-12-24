import assert from "node:assert/strict";
import { describe, it, afterEach } from "node:test";
import {
  WorkbenchApiError,
  advertisedWorkbenchHost,
  createWorkbenchClient,
  decodeBase64Utf8,
  encodeBase64Utf8,
  resolveWorkbenchOrigin,
  workbenchWsUrl,
} from "../packages/client/src/api/workbench-client.ts";

const g = globalThis as unknown as {
  __vortooneWorkbench?: unknown;
  window?: { location?: { origin?: string } };
};

afterEach(() => {
  delete g.__vortooneWorkbench;
});

describe("workbench client host resolution (ADR-043 PR-3)", () => {
  it("accepts loopback advertised sidecar origins and rejects remote/non-http origins", () => {
    g.__vortooneWorkbench = { localOrigin: "http://127.0.0.1:4321/", mode: "local_sidecar" };
    assert.deepEqual(advertisedWorkbenchHost(), {
      localOrigin: "http://127.0.0.1:4321",
      mode: "local_sidecar",
    });

    g.__vortooneWorkbench = { localOrigin: "http://localhost:8080", mode: "local_sidecar" };
    assert.deepEqual(advertisedWorkbenchHost(), {
      localOrigin: "http://localhost:8080",
      mode: "local_sidecar",
    });

    for (const bad of [
      { localOrigin: "https://evil.example:4321", mode: "local_sidecar" },
      { localOrigin: "https://127.0.0.1:4321", mode: "local_sidecar" },
      { localOrigin: "http://192.168.1.10:4321", mode: "local_sidecar" },
      { localOrigin: "javascript:alert(1)", mode: "local_sidecar" },
      { localOrigin: "" },
      "http://127.0.0.1:4321",
      null,
    ]) {
      g.__vortooneWorkbench = bad;
      assert.equal(advertisedWorkbenchHost(), null);
    }
  });

  it("computes workbench HTTP origin and WebSocket URL", () => {
    assert.equal(resolveWorkbenchOrigin(), "");
    assert.equal(resolveWorkbenchOrigin("http://127.0.0.1:4321///"), "http://127.0.0.1:4321");

    g.__vortooneWorkbench = { localOrigin: "http://127.0.0.1:4321", mode: "local_sidecar" };
    assert.equal(resolveWorkbenchOrigin(), "http://127.0.0.1:4321");
    assert.equal(workbenchWsUrl(), "ws://127.0.0.1:4321/ws/workbench");
    assert.equal(workbenchWsUrl("https://workspace.example"), "wss://workspace.example/ws/workbench");
  });

  it("round-trips UTF-8 and ANSI escape sequences in base64", () => {
    const sample = "\u001b[32m✓ 已完成\u001b[0m — line 1\n第二行 🚀";
    const encoded = encodeBase64Utf8(sample);
    assert.equal(decodeBase64Utf8(encoded), sample);
    assert.equal(decodeBase64Utf8(""), "");
  });
});

describe("createWorkbenchClient HTTP methods", () => {
  it("calls workbench endpoints with JSON payloads and propagates WorkbenchApiError", async () => {
    const calls: Array<{ url: string; method: string; body?: string }> = [];
    const client = createWorkbenchClient({
      baseOrigin: "http://127.0.0.1:4321",
      fetch: async (input, init) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        const body = typeof init?.body === "string" ? init.body : undefined;
        calls.push({ url, method, body });

        if (url.endsWith("/api/workbench/desks") && method === "POST") {
          return new Response(
            JSON.stringify({
              desk: {
                id: "desk_1",
                title: "Auth refactor",
                kind: "code",
                workingDir: "/tmp/repo",
                repoRoot: "/tmp/repo",
                baseBranch: "main",
                executionHost: "local_sidecar",
                status: "active",
                createdAt: 1,
                updatedAt: 1,
                sessions: [],
              },
            }),
            { status: 201, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/annotations") && method === "POST") {
          return new Response(
            JSON.stringify({
              annotation: {
                id: "ann_1",
                deskId: "desk_1",
                sessionId: "sess_1",
                filePath: "app.py",
                side: "new",
                startLine: 10,
                endLine: 12,
                lineSnippet: "return None",
                comment: "Handle missing token",
                status: "open",
                createdAt: 1,
                updatedAt: 1,
              },
            }),
            { status: 201 },
          );
        }
        if (url.endsWith("/api/workbench/annotations/ann_1") && method === "DELETE") {
          return new Response(null, { status: 204 });
        }
        if (url.includes("/staging") && method === "POST") {
          return new Response(JSON.stringify({ detail: "policy_denied: verify command blocked" }), {
            status: 403,
          });
        }
        return new Response(JSON.stringify({ tools: [], policy: {} }), { status: 200 });
      },
    });

    const created = await client.createDesk({ title: "Auth refactor", workingDir: "/tmp/repo" });
    assert.equal(created.desk.id, "desk_1");

    const ann = await client.createAnnotation("sess_1", {
      filePath: "app.py",
      startLine: 10,
      endLine: 12,
      comment: "Handle missing token",
    });
    assert.equal(ann.annotation.id, "ann_1");

    await client.deleteAnnotation("ann_1");

    await assert.rejects(
      () => client.createStagingBundle("desk_1", { summary: "ready", verifyCommand: "rm -rf /" }),
      (err: unknown) => {
        assert.ok(err instanceof WorkbenchApiError);
        assert.equal(err.status, 403);
        assert.match(err.detail, /policy_denied/);
        return true;
      },
    );

    assert.equal(calls.length, 4);
    assert.equal(calls[0]?.url, "http://127.0.0.1:4321/api/workbench/desks");
    assert.equal(calls[2]?.method, "DELETE");
  });

  it("supports Phase 2 enterprise Pull, Push, Policy, and Audit endpoints", async () => {
    const calls: Array<{ url: string; method: string }> = [];
    const client = createWorkbenchClient({
      baseOrigin: "http://127.0.0.1:4321",
      fetch: async (input, init) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        calls.push({ url, method });
        if (url.endsWith("/api/workbench/policy") && method === "GET") {
          return new Response(
            JSON.stringify({
              canEdit: true,
              policy: {
                schemaVersion: 1,
                orgId: "local",
                memberId: "",
                revision: 1,
                models: { mode: "local_default", allowedProviders: [], monthlyBudgetUsd: null },
                tools: {
                  allowedToolKinds: ["agent_cli", "terminal", "interactive"],
                  allowedHarnesses: ["claude-code"],
                  allowedMcpServers: [],
                  allowUnlistedLocalMcp: true,
                },
                security: {
                  enforceTaintTracking: true,
                  requireConfirmFor: [],
                  dlpRedactPatterns: [],
                  sandboxRequired: false,
                },
                audit: { reportMetadataOnly: true, capturePromptContent: false },
              },
            }),
            { status: 200 },
          );
        }
        if (url.includes("/api/workbench/enterprise/work")) {
          return new Response(
            JSON.stringify({ items: [{ id: "iss_1", number: 42, title: "Fix auth", linkedDeskId: null }] }),
            { status: 200 },
          );
        }
        if (url.endsWith("/api/workbench/enterprise/pull")) {
          return new Response(
            JSON.stringify({
              desk: { id: "desk_42", title: "#42 Fix auth", status: "active" },
              link: { id: "lnk_1", resource_id: "iss_1", title: "#42 Fix auth" },
              contextPath: "/tmp/ENTERPRISE_CONTEXT.md",
              reused: false,
            }),
            { status: 201 },
          );
        }
        if (url.includes("/staging/stg_1/push")) {
          return new Response(
            JSON.stringify({
              bundle: { id: "stg_1", push_state: "pushed_enterprise", pushed_ref: "work:iss_1#comment:c1" },
              workId: "iss_1",
              workNumber: 42,
              commentId: "c1",
              pushedRef: "work:iss_1#comment:c1",
              movedToReview: true,
            }),
            { status: 200 },
          );
        }
        return new Response(JSON.stringify({ items: [], links: [], bundles: [] }), { status: 200 });
      },
    });

    const pol = await client.getPolicy();
    assert.equal(pol.canEdit, true);
    assert.equal(pol.policy.revision, 1);

    const work = await client.listEnterpriseWork({ orgId: "local" });
    assert.equal(work.items[0]?.number, 42);

    const pulled = await client.pullEnterpriseWork({ workId: "iss_1", orgId: "local" });
    assert.equal(pulled.desk.id, "desk_42");
    assert.equal(pulled.reused, false);

    const pushed = await client.pushStagingBundle("desk_42", "stg_1", {
      targetWorkId: "iss_1",
      moveToReview: true,
    });
    assert.equal(pushed.bundle.push_state, "pushed_enterprise");
    assert.equal(pushed.movedToReview, true);

    await client.listDeskLinks("desk_42");
    await client.listStagingBundles("desk_42");
    await client.listAudit({ orgId: "local", limit: 20 });
    assert.equal(calls.length, 7);
  });

  it("supports Phase 3 OIDC SSO endpoints and audit export URL generation", async () => {
    const calls: Array<{ url: string; method: string }> = [];
    const client = createWorkbenchClient({
      baseOrigin: "http://127.0.0.1:4321",
      fetch: async (input, init) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        calls.push({ url, method });
        if (url.endsWith("/api/auth/oidc/providers")) {
          return new Response(
            JSON.stringify({ providers: [{ id: "oidc_1", name: "Acme Okta", issuer: "https://sso.acme.example" }] }),
            { status: 200 },
          );
        }
        if (url.endsWith("/api/auth/oidc/start")) {
          return new Response(
            JSON.stringify({
              providerId: "oidc_1",
              state: "st_1",
              authorizationUrl: "https://sso.acme.example/authorize?code_challenge_method=S256",
            }),
            { status: 200 },
          );
        }
        if (method === "DELETE") return new Response(null, { status: 204 });
        return new Response(JSON.stringify({ provider: { id: "oidc_1", hasClientSecret: true } }), { status: 201 });
      },
    });

    assert.equal(
      client.exportAuditUrl("csv", "acme"),
      "http://127.0.0.1:4321/api/workbench/audit/export?format=csv&orgId=acme",
    );
    const pub = await client.listOidcProviders();
    assert.equal(pub.providers[0]?.name, "Acme Okta");
    const started = await client.startOidcLogin("oidc_1", "/workbench");
    assert.match(started.authorizationUrl, /S256/);
    await client.saveAdminOidcProvider({
      name: "Acme Okta",
      issuer: "https://sso.acme.example",
      clientId: "cid",
      authorizationEndpoint: "https://sso.acme.example/auth",
      tokenEndpoint: "https://sso.acme.example/token",
      jwksUri: "https://sso.acme.example/jwks",
    });
    await client.deleteAdminOidcProvider("oidc_1");
    assert.equal(calls.length, 4);
  });
});
