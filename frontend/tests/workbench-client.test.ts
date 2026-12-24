import assert from "node:assert/strict";
import { describe, it, afterEach } from "node:test";
import {
  WorkbenchApiError,
  WorkbenchSocket,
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
  delete g.window;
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
    g.window = { location: { origin: "http://127.0.0.1:4321" } };
    assert.equal(resolveWorkbenchOrigin(), "");
    assert.equal(workbenchWsUrl(), "ws://127.0.0.1:4321/ws/workbench");
    assert.equal(createWorkbenchClient().defaultHost, "local_sidecar");
    assert.equal(createWorkbenchClient({ hostedOnly: true }).defaultHost, "server_hosted");
    g.window.location = { origin: "https://workspace.example" };
    assert.equal(resolveWorkbenchOrigin(), "");
    assert.equal(workbenchWsUrl(), "wss://workspace.example/ws/workbench");
    assert.equal(workbenchWsUrl("https://workspace.example"), "wss://workspace.example/ws/workbench");
  });

  it("round-trips UTF-8 and ANSI escape sequences in base64", () => {
    const sample = "\u001b[32m✓ 已完成\u001b[0m — line 1\n第二行 🚀";
    const encoded = encodeBase64Utf8(sample);
    assert.equal(decodeBase64Utf8(encoded), sample);
    assert.equal(decodeBase64Utf8(""), "");
  });

  it("reconnects after React's mount cleanup and ignores late events on the old socket", (t) => {
    g.window = { location: { origin: "https://workspace.example" } };
    g.__vortooneWorkbench = { localOrigin: "http://localhost:4321", mode: "local_sidecar" };
    const sockets: FakeSocket[] = [];
    class FakeSocket extends EventTarget {
      static OPEN = 1;
      readyState = 1;
      frames: string[] = [];
      constructor(url: string) {
        super();
        assert.equal(url, "wss://workspace.example/ws/workbench");
        sockets.push(this);
      }
      send(frame: string) { this.frames.push(frame); }
      close() {}
    }
    const original = globalThis.WebSocket;
    globalThis.WebSocket = FakeSocket as unknown as typeof WebSocket;
    t.after(() => { globalThis.WebSocket = original; });
    const socket = new WorkbenchSocket();
    socket.subscribeDesk("desk");
    socket.connect();
    socket.close();
    socket.connect();
    assert.equal(sockets.length, 2);
    sockets[0]?.dispatchEvent(new Event("open"));
    sockets[0]?.dispatchEvent(new Event("close"));
    sockets[1]?.dispatchEvent(new Event("open"));
    assert.deepEqual(sockets[1]?.frames, [JSON.stringify({ op: "subscribe", deskId: "desk" })]);
    socket.close();
  });
});

describe("createWorkbenchClient HTTP methods", () => {
  it("keeps hosted desks, enterprise work and policy on the signed-in origin with or without an advertisement", async () => {
    g.window = { location: { origin: "https://workspace.example" } };
    const calls: Array<{ url: string; body?: unknown }> = [];
    const client = createWorkbenchClient({
      fetch: async (input, init) => {
        calls.push({ url: String(input), body: init?.body ? JSON.parse(String(init.body)) : undefined });
        return Response.json({});
      },
    });
    assert.equal(client.defaultHost, "server_hosted");
    await client.listTools();
    await client.createDesk({ title: "Notes", kind: "code", workingDir: "/private/project" });
    g.__vortooneWorkbench = { localOrigin: "http://127.0.0.1:4321", mode: "local_sidecar" };
    await client.pullEnterpriseWork({ workId: "task", orgId: "team", repoRoot: "/private/repo" });
    await client.listEnterpriseWork();
    await client.getPolicy();
    await client.pushStagingBundle("desk", "bundle");
    await client.listDesks();
    await client.createSession("desk", { toolId: "builtin" });
    await client.listAudit();
    await client.startOidcLogin("sso", "/workbench", "desktop-123");
    await client.startOidcLogin("sso");
    assert.equal(client.exportAuditUrl(), "/api/workbench/audit/export?format=jsonl");
    assert.deepEqual(calls.map((call) => call.url), [
      "/api/workbench/tools?executionHost=server_hosted",
      "/api/workbench/desks",
      "/api/workbench/enterprise/pull",
      "/api/workbench/enterprise/work",
      "/api/workbench/policy",
      "/api/workbench/desks/desk/staging/bundle/push",
      "/api/workbench/desks",
      "/api/workbench/desks/desk/sessions",
      "/api/workbench/audit",
      "/api/auth/oidc/start",
      "/api/auth/oidc/start",
    ]);
    assert.deepEqual(calls[1]?.body, { title: "Notes", kind: "general", executionHost: "server_hosted" });
    assert.deepEqual(calls[2]?.body, { workId: "task", orgId: "team", executionHost: "server_hosted" });
    assert.deepEqual(calls[9]?.body, { providerId: "sso", returnTo: "/workbench", desktopRequestId: "desktop-123" });
    assert.deepEqual(calls[10]?.body, { providerId: "sso", returnTo: "/workbench" });
    await assert.rejects(client.createDesk({ title: "Local", executionHost: "local_sidecar" }), { status: 403 });
    await assert.rejects(client.pullEnterpriseWork({ workId: "task", executionHost: "local_sidecar" }), { status: 403 });
    assert.equal(calls.length, 11);
  });

  it("keeps local paths on a local desk and propagates dirty-worktree conflicts without retrying", async () => {
    g.window = { location: { origin: "http://localhost:4321" } };
    const calls: string[] = [];
    const client = createWorkbenchClient({
      fetch: async (input, init) => {
        calls.push(String(input));
        if (init?.method === "DELETE") return Response.json({ detail: "Uncommitted changes" }, { status: 409 });
        assert.deepEqual(JSON.parse(String(init?.body)), {
          title: "Code", workingDir: "/private/project", executionHost: "local_sidecar",
        });
        return Response.json({ desk: { id: "desk" } });
      },
    });
    await client.createDesk({ title: "Code", workingDir: "/private/project" });
    await assert.rejects(
      client.deleteDesk("desk", { cleanupWorktrees: true, force: false }),
      { status: 409, message: "Uncommitted changes" },
    );
    assert.deepEqual(calls, ["/api/workbench/desks", "/api/workbench/desks/desk?cleanupWorktrees=true&force=false"]);
  });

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

  it("rejects separate desk and Board stores before sending requests or credentials", () => {
    g.window = { location: { origin: "https://enterprise.example" } };
    const local = "http://127.0.0.1:4321";
    for (const [baseOrigin, enterpriseOrigin] of [[local, ""], [local, g.window.location.origin], ["", local]]) {
      assert.throws(() => createWorkbenchClient({ baseOrigin, enterpriseOrigin }), /same origin/);
    }
  });

  it("supports governance, OIDC unbind and sidecar health on one origin (Phase 4)", async () => {
    g.__vortooneWorkbench = { localOrigin: "http://127.0.0.1:4321", mode: "local_sidecar" };
    g.window = { location: { origin: "http://127.0.0.1:4321" } };
    const seen: Array<{ url: string; method: string }> = [];

    const client = createWorkbenchClient({
      baseOrigin: "http://127.0.0.1:4321",
      enterpriseOrigin: "",
      fetch: async (input, init) => {
        const url = String(input);
        const method = init?.method ?? "GET";
        seen.push({ url, method });
        if (url === "http://127.0.0.1:4321/api/health") {
          return new Response(JSON.stringify({ status: "ok" }), { status: 200 });
        }
        if (url === "http://127.0.0.1:4321/api/workbench/desks") {
          return new Response(JSON.stringify({ desks: [] }), { status: 200 });
        }
        if (url === "/api/workbench/admin/overview?orgId=acme&days=30") {
          return new Response(
            JSON.stringify({
              windowDays: 30,
              metadataOnly: true,
              totals: {
                subjects: 1,
                desks: 1,
                activeDesks: 1,
                localDesks: 1,
                hostedDesks: 0,
                sessions: 2,
                activeSessions: 0,
                stagingBundles: 1,
                pushedBundles: 1,
                pullCount: 1,
                pushCount: 1,
                auditEventsInWindow: 2,
              },
              byTool: [],
              bySubject: [],
              recentAudit: [],
              policy: {
                revision: 1,
                modelMode: "local_default",
                enforceTaintTracking: true,
                sandboxRequired: false,
                reportMetadataOnly: true,
              },
              quotas: { items: [], alerts: [] },
            }),
            { status: 200 },
          );
        }
        if (url === "/api/auth/oidc/admin/identities") {
          return new Response(JSON.stringify({ identities: [] }), { status: 200 });
        }
        if (url === "/api/auth/oidc/admin/identities/m_123" && method === "DELETE") {
          return new Response(
            JSON.stringify({
              unbound: true,
              memberId: "m_123",
              email: "lin@corp.cn",
              issuer: "https://open.feishu.cn",
              authMode: "external_only",
              revokedSessions: 2,
            }),
            { status: 200 },
          );
        }
        return new Response(JSON.stringify({}), { status: 200 });
      },
    });

    // The explicit loopback URL and current origin ("") identify the same server.
    await client.listDesks();
    const overview = await client.getAdminOverview({ orgId: "acme", days: 30 });
    assert.equal(overview.metadataOnly, true);
    assert.equal(overview.totals.pushedBundles, 1);
    await client.listAdminOidcIdentities();
    const unbound = await client.unbindAdminOidcIdentity("m_123");
    assert.equal(unbound.revokedSessions, 2);
    assert.equal(client.exportAuditUrl("jsonl", "acme"), "/api/workbench/audit/export?format=jsonl&orgId=acme");

    const health = await client.probeSidecarHealth(1000);
    assert.equal(health.mode, "local_sidecar");
    assert.equal(health.localOrigin, "http://127.0.0.1:4321");
    assert.equal(health.enterpriseOrigin, "");
    assert.equal(health.dualConnection, false);
    assert.equal(health.reachable, true);
    assert.equal(typeof health.latencyMs, "number");

    assert.deepEqual(
      seen.map((s) => `${s.method} ${s.url}`),
      [
        "GET http://127.0.0.1:4321/api/workbench/desks",
        "GET /api/workbench/admin/overview?orgId=acme&days=30",
        "GET /api/auth/oidc/admin/identities",
        "DELETE /api/auth/oidc/admin/identities/m_123",
        "GET http://127.0.0.1:4321/api/health",
      ],
    );

    // Offline sidecar gracefully reports reachable=false without throwing
    const offlineClient = createWorkbenchClient({
      fetch: async () => {
        throw new Error("ECONNREFUSED");
      },
    });
    const down = await offlineClient.probeSidecarHealth(500);
    assert.equal(down.reachable, false);
    assert.equal(down.latencyMs, null);
    assert.match(down.error ?? "", /ECONNREFUSED/);

    // Phase 5: managed worktree pool list & prune stay on local sidecar
    const wtCalls: string[] = [];
    const wtClient = createWorkbenchClient({
      baseOrigin: "http://127.0.0.1:4321",
      enterpriseOrigin: "",
      fetch: async (input, init) => {
        wtCalls.push(`${init?.method ?? "GET"} ${String(input)}`);
        if (String(input).endsWith("/worktrees")) {
          return new Response(
            JSON.stringify({
              worktrees: [
                {
                  worktree_id: "wb-orphan",
                  worktree_path: "/tmp/wt",
                  branch: "vorto/wb-orphan",
                  head_commit: "abc1234",
                  dirty: false,
                  orphaned: true,
                  attachedSessions: [],
                },
              ],
            }),
            { status: 200 },
          );
        }
        return new Response(JSON.stringify({ removed: ["wb-orphan"], skippedDirty: [] }), { status: 200 });
      },
    });
    const wts = await wtClient.listDeskWorktrees("desk_1");
    assert.equal(wts.worktrees[0]?.orphaned, true);
    const pruned = await wtClient.pruneDeskWorktrees("desk_1", { deleteBranches: false });
    assert.deepEqual(pruned.removed, ["wb-orphan"]);
    assert.deepEqual(wtCalls, [
      "GET http://127.0.0.1:4321/api/workbench/desks/desk_1/worktrees",
      "POST http://127.0.0.1:4321/api/workbench/desks/desk_1/worktrees/prune",
    ]);

    // Phase 7: custom CLI / ACP engine registration stays on local sidecar
    const customCalls: string[] = [];
    const customClient = createWorkbenchClient({
      baseOrigin: "http://127.0.0.1:4321",
      enterpriseOrigin: "",
      fetch: async (input, init) => {
        customCalls.push(`${init?.method ?? "GET"} ${String(input)}`);
        const url = String(input);
        const method = init?.method ?? "GET";
        if (url.endsWith("/api/workbench/custom-tools") && method === "GET") {
          return new Response(
            JSON.stringify({
              tools: [
                {
                  toolId: "my-agy",
                  name: "My Antigravity",
                  vendor: "Custom",
                  protocol: "acp",
                  binaryName: "agy",
                  extraArgs: ["acp"],
                  promptFlag: "-p",
                  summary: "Internal ACP agent",
                  installUrl: "",
                  authCommand: "",
                  createdAt: 1,
                  updatedAt: 1,
                },
              ],
            }),
            { status: 200 },
          );
        }
        if (url.endsWith("/api/workbench/custom-tools") && method === "POST") {
          return new Response(
            JSON.stringify({
              tool: {
                toolId: "my-agy",
                name: "My Antigravity",
                vendor: "Custom",
                protocol: "acp",
                binaryName: "agy",
                extraArgs: ["acp"],
                promptFlag: "-p",
                summary: "Internal ACP agent",
                installUrl: "",
                authCommand: "",
                createdAt: 1,
                updatedAt: 1,
              },
            }),
            { status: 201 },
          );
        }
        return new Response(null, { status: 204 });
      },
    });
    const savedCustom = await customClient.registerCustomTool({
      toolId: "my-agy",
      name: "My Antigravity",
      protocol: "acp",
      binaryName: "agy",
      extraArgs: ["acp"],
    });
    assert.equal(savedCustom.tool.toolId, "my-agy");
    const listedCustom = await customClient.listCustomTools();
    assert.equal(listedCustom.tools.length, 1);
    await customClient.deleteCustomTool("my-agy");
    assert.deepEqual(customCalls, [
      "POST http://127.0.0.1:4321/api/workbench/custom-tools",
      "GET http://127.0.0.1:4321/api/workbench/custom-tools",
      "DELETE http://127.0.0.1:4321/api/workbench/custom-tools/my-agy",
    ]);

    // Phase 8: Fleet overview, Worktree Bootstrap, External IDEs & GitOps
    const p8Calls: Array<{ req: string; body?: unknown }> = [];
    const p8Client = createWorkbenchClient({
      baseOrigin: "http://127.0.0.1:4321",
      enterpriseOrigin: "",
      fetch: async (input, init) => {
        const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
        p8Calls.push({ req: `${init?.method ?? "GET"} ${String(input)}`, body });
        return Response.json({
          summary: { activeDesks: 1, totalSessions: 1, attentionCount: 0, runningCount: 1, reviewCount: 0, idleCount: 0, totalInputTokens: 0, totalOutputTokens: 0, totalCostUsd: 0 },
          sessions: [],
          ides: [{ id: "antigravity", name: "Antigravity", available: true }],
          bootstrap: { configFile: "orca.yaml", trusted: true, scriptHash: "abc" },
          git: { branch: "vorto/wb-1", dirty: false, pullRequest: null },
          launched: true,
          headCommit: "abc1234",
          url: "https://github.com/acme/repo/pull/9",
        });
      },
    });
    await p8Client.getFleet();
    await p8Client.listExternalIdes();
    await p8Client.getDeskBootstrap("desk_1");
    await p8Client.trustDeskBootstrap("desk_1", { scriptHash: "abc", trusted: true });
    await p8Client.runSessionBootstrap("sess_1");
    await p8Client.openSessionInIde("sess_1", "antigravity");
    await p8Client.getSessionGitStatus("sess_1");
    const expected = { expectedBranch: "vorto/wb-1", expectedHead: "abc1234", expectedRemoteUrl: "https://github.com/acme/repo" };
    await p8Client.commitSessionGit("sess_1", { message: "feat: ship", expectedPaths: ["src/file.ts"], stageAll: true });
    await p8Client.pushSessionGit("sess_1", { remote: "origin", confirmed: true, ...expected });
    await p8Client.createSessionPr("sess_1", { title: "feat: ship", confirmed: true, draft: false, ...expected });
    assert.deepEqual(p8Calls[7]?.body, { message: "feat: ship", expectedPaths: ["src/file.ts"], stageAll: true });
    assert.deepEqual(p8Calls[8]?.body, { remote: "origin", confirmed: true, ...expected });
    assert.deepEqual(p8Calls[9]?.body, { title: "feat: ship", confirmed: true, draft: false, ...expected });

    assert.deepEqual(
      p8Calls.map((c) => c.req),
      [
        "GET http://127.0.0.1:4321/api/workbench/fleet",
        "GET http://127.0.0.1:4321/api/workbench/ides",
        "GET http://127.0.0.1:4321/api/workbench/desks/desk_1/bootstrap",
        "POST http://127.0.0.1:4321/api/workbench/desks/desk_1/bootstrap/trust",
        "POST http://127.0.0.1:4321/api/workbench/sessions/sess_1/bootstrap/run",
        "POST http://127.0.0.1:4321/api/workbench/sessions/sess_1/open-ide",
        "GET http://127.0.0.1:4321/api/workbench/sessions/sess_1/git/status",
        "POST http://127.0.0.1:4321/api/workbench/sessions/sess_1/git/commit",
        "POST http://127.0.0.1:4321/api/workbench/sessions/sess_1/git/push",
        "POST http://127.0.0.1:4321/api/workbench/sessions/sess_1/git/pr",
      ],
    );

    // Remote hosted-only client always scopes getFleet() to server_hosted
    const remoteFleetUrls: string[] = [];
    const remoteFleetClient = createWorkbenchClient({
      baseOrigin: "https://workspace.example",
      fetch: async (input) => {
        remoteFleetUrls.push(String(input));
        return Response.json({ summary: {}, sessions: [] });
      },
    });
    await remoteFleetClient.getFleet("local_sidecar");
    assert.deepEqual(remoteFleetUrls, ["https://workspace.example/api/workbench/fleet?executionHost=server_hosted"]);

    // Phase 9: Worktree Files quick-editor & Coordinator Fan-out
    const p9Calls: string[] = [];
    const requestId = "c140299d-c480-4054-832d-16e64dfa27fb";
    const p9Client = createWorkbenchClient({
      baseOrigin: "http://127.0.0.1:4321",
      enterpriseOrigin: "",
      fetch: async (input, init) => {
        p9Calls.push(`${init?.method ?? "GET"} ${String(input)}`);
        if (String(input).endsWith("/fanout")) {
          assert.deepEqual(JSON.parse(String(init?.body)), {
            requestId, tasks: [{ toolId: "codex", title: "Tests", prompt: "write tests", createWorktree: true }],
          });
        }
        return Response.json({
          dir: "",
          query: "",
          entries: [{ path: "src/app.py", name: "app.py", kind: "file", size: 12, dirty: false }],
          truncated: false,
          path: "src/app.py",
          content: "print(1)\n",
          sha256: "abc",
          lineCount: 2,
          spawned: [], failed: [], requestId,
        });
      },
    });
    await p9Client.listSessionFiles("sess_1", { dir: "src", query: "app" });
    await p9Client.readSessionFile("sess_1", "src/app.py");
    await p9Client.writeSessionFile("sess_1", { path: "src/app.py", content: "print(2)\n", expectedSha256: "abc" });
    await p9Client.fanoutDeskWorkers("desk_1", {
      requestId, tasks: [{ toolId: "codex", title: "Tests", prompt: "write tests", createWorktree: true }],
    });
    assert.deepEqual(p9Calls, [
      "GET http://127.0.0.1:4321/api/workbench/sessions/sess_1/files?dir=src&query=app",
      "GET http://127.0.0.1:4321/api/workbench/sessions/sess_1/files/content?path=src%2Fapp.py",
      "PUT http://127.0.0.1:4321/api/workbench/sessions/sess_1/files/content",
      "POST http://127.0.0.1:4321/api/workbench/desks/desk_1/fanout",
    ]);
  });
});
