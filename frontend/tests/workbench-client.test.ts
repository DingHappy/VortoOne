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
});
