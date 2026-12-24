import assert from "node:assert/strict";
import { after, test, type TestContext } from "node:test";
import { fileURLToPath } from "node:url";
import { Window } from "happy-dom";
import React, { createElement as h } from "react";
import { register } from "tsx/esm/api";
import i18next from "i18next";
import { I18nextProvider } from "react-i18next";
import { en } from "../packages/i18n/src/en.ts";

const window = new Window({ url: "http://localhost:4321/" });
// Use TanStack Router's client-side transitions inside this test's isolated DOM.
process.env.NODE_ENV = "test";
Object.assign(globalThis, {
  React,
  window,
  document: window.document,
  self: window,
  location: window.location,
  scrollTo: window.scrollTo.bind(window),
  Node: window.Node,
  Element: window.Element,
  HTMLElement: window.HTMLElement,
  HTMLInputElement: window.HTMLInputElement,
  HTMLFormElement: window.HTMLFormElement,
  HTMLSelectElement: window.HTMLSelectElement,
  CustomEvent: window.CustomEvent,
  NodeFilter: window.NodeFilter,
  DocumentFragment: window.DocumentFragment,
  MutationObserver: window.MutationObserver,
  ResizeObserver: window.ResizeObserver,
  getComputedStyle: window.getComputedStyle.bind(window),
  requestAnimationFrame: window.requestAnimationFrame.bind(window),
  cancelAnimationFrame: window.cancelAnimationFrame.bind(window),
  WebSocket: undefined,
});
const unregister = register({ tsconfig: fileURLToPath(new URL("../apps/web/tsconfig.json", import.meta.url)) });
after(async () => {
  await unregister();
  await window.happyDOM.close();
});

const { render, cleanup, fireEvent, act, waitFor } = await import("@testing-library/react");
const { createMemoryHistory, createRootRoute, createRoute, createRouter, RouterContextProvider, RouterProvider } =
  await import("@tanstack/react-router");
const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
const { ApiProvider, keys } = await import("@vortoone/client");
const { WorkbenchProvider, useWorkbench } = await import("../apps/web/src/components/workbench/WorkbenchProvider");
const { WorkbenchRail } = await import("../apps/web/src/components/workbench/WorkbenchRail");
const { DeskWorkspace } = await import("../apps/web/src/components/workbench/DeskWorkspace");
const { WorkbenchFleetBoard } = await import("../apps/web/src/components/workbench/WorkbenchFleetBoard");
const { Route: deskRoute } = await import("../apps/web/src/routes/workbench.$deskId");
const i18n = i18next.createInstance();
await i18n.init({ lng: "en", resources: { en: { translation: en } } });

const desk = {
  id: "desk",
  title: "Project",
  execution_host: "local_sidecar",
  kind: "code",
  working_dir: "/project",
  status: "active",
  sessions: ["A", "B"].map((id) => ({ id, title: id, tool_id: "browser", execution_state: "idle" })),
};
function Workspace() {
  const { desks } = useWorkbench();
  return h(
    React.Fragment,
    null,
    h(WorkbenchRail, { activeDeskId: desk.id }),
    desks[0] &&
      h(DeskWorkspace, {
        desk: desks[0],
        renderBrowser: (s) => h("div", null, "tool-" + s.id),
        renderDiff: (s) => h("div", null, "review-" + s?.id),
        renderDrawer: (_, s) => h("div", null, "stage-" + s?.id),
      }),
  );
}

function renderWorkspace(t: TestContext, fetch: typeof globalThis.fetch, initialUrl?: string) {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = fetch;
  const qc = new QueryClient();
  qc.setQueryData(keys.me, { user: { name: "Owner" }, organizations: [{ id: "team", role: "owner" }] });
  const root = createRootRoute();
  const router = createRouter({
    history: createMemoryHistory({ initialEntries: [initialUrl ?? "/"] }),
    routeTree: initialUrl ? root.addChildren([
      createRoute({ path: "/workbench", getParentRoute: () => root, component: WorkbenchFleetBoard }),
      deskRoute.update({ path: "/workbench/$deskId", getParentRoute: () => root }),
    ]) : root,
  });
  t.after(() => {
    cleanup();
    qc.clear();
    globalThis.fetch = originalFetch;
  });
  return render(
    h(
      I18nextProvider,
      { i18n },
      h(
        QueryClientProvider,
        { client: qc },
        h(ApiProvider, { client: {} }, h(WorkbenchProvider, null,
          initialUrl ? h(RouterProvider, { router }) : h(RouterContextProvider, { router }, h(Workspace)),
        )),
      ),
    ),
  );
}

test("Diff keeps session B and a rejected delete keeps the desk and review visible", async (t) => {
  const deletions: string[] = [];
  const view = renderWorkspace(t, async (url, init) => {
    if (init?.method === "DELETE") {
      deletions.push(String(url));
      return Response.json({ detail: "Uncommitted changes" }, { status: 409 });
    }
    return Response.json({ desks: [desk], tools: [], items: [], diff: { files: [] } });
  });
  fireEvent.click(await view.findByText("B"));
  fireEvent.click(view.getByText("Diff"));
  assert.ok(view.getByText("review-B"));
  fireEvent.click(view.getByRole("button", { name: "Inspect & Stage" }));
  assert.ok(view.getByText("stage-B"));
  const remove = view.getByRole("button", { name: "Delete desk" });
  window.confirm = () => false;
  fireEvent.click(remove);
  assert.equal(deletions.length, 0);
  window.confirm = () => true;
  fireEvent.click(remove);
  assert.ok(await view.findByText("Uncommitted changes"));
  assert.deepEqual(deletions, ["/api/workbench/desks/desk?cleanupWorktrees=true&force=false"]);
  assert.ok(view.getByText("review-B"));
  assert.ok(view.getByText("Project"));
});

test("a remote owner only sees hosted desks, even if a local sidecar is advertised", async (t) => {
  window.happyDOM.setURL("https://enterprise.example/");
  Object.assign(globalThis, { __vortooneWorkbench: { localOrigin: "http://localhost:4321", mode: "local_sidecar" } });
  t.after(() => {
    Reflect.deleteProperty(globalThis, "__vortooneWorkbench");
    window.happyDOM.setURL("http://localhost:4321/");
  });
  const requests: string[] = [];
  const hosted = { ...desk, id: "hosted", execution_host: "server_hosted", title: "Remote", sessions: [] };
  const view = renderWorkspace(t, async (url) => {
    requests.push(String(url));
    return Response.json({ desks: [desk, hosted], tools: [], items: [] });
  });
  assert.ok(await view.findByRole("link", { name: /Remote/ }));
  assert.equal(view.queryByText("Project"), null);
  assert.equal(view.queryByText("tool-A"), null);
  assert.ok(requests.includes("/api/workbench/tools?executionHost=server_hosted"));
  assert.ok(requests.every((url) => url.startsWith("/api/workbench/") && !url.includes("local_sidecar")));
});

const tools = ["codex", "claude-code", "gemini-cli"].map((tool_id) => ({
  tool_id, name: tool_id, tool_kind: "agent_cli", capabilities: [], status: "ready", policyAllowed: true,
}));
function agent(id: string, tool_id: string, worktree_path: string | null = "/wt/" + id) {
  return {
    id, desk_id: desk.id, title: "Session " + id, tool_id, tool_kind: "agent_cli", worktree_path,
    execution_state: "idle", view_mode: "structured",
  };
}
type Agent = ReturnType<typeof agent>;

function agentServer(sessions: Agent[], options: {
  kind?: string;
  request?: (path: string, body?: Record<string, unknown>) => Response | Promise<Response> | undefined;
} = {}): typeof globalThis.fetch {
  return async (url, init) => {
    const path = String(url);
    const response = options.request?.(path, init?.body ? JSON.parse(String(init.body)) : undefined);
    if (response) return response;
    const id = path.match(/\/sessions\/([^/?]+)\?/)?.[1];
    if (id) return Response.json({ session: sessions.find((s) => s.id === id), annotations: [], events: [] });
    return Response.json({
      desks: [{ ...desk, kind: options.kind ?? "code", repo_root: "/project", sessions }],
      tools, items: [], links: [], bundles: [], worktrees: [], ides: [], diff: { files: [] },
    });
  };
}

function fakeSocket(t: TestContext) {
  const sockets: Socket[] = [];
  class Socket extends EventTarget {
    static OPEN = 1;
    readyState = 1;
    constructor() { super(); sockets.push(this); }
    send() {}
    close() {}
  }
  globalThis.WebSocket = Socket as unknown as typeof WebSocket;
  t.after(() => { Reflect.deleteProperty(globalThis, "WebSocket"); });
  return (frame: object) => act(() => {
    sockets.at(-1)!.dispatchEvent(new MessageEvent("message", { data: JSON.stringify(frame) }));
  });
}

test("a delayed HTTP ACK cannot undo a finished turn, erase a new draft or resend annotations", async (t) => {
  const frame = fakeSocket(t);
  const session = agent("A", "codex");
  const prompts: unknown[] = [];
  let reply!: (res: Response) => void;
  const view = renderWorkspace(t, agentServer([session], {
    request(path, body) {
      if (path.includes("/sessions/A?")) {
        return Response.json({ session, events: [], annotations: [{ id: "note", status: "open", updated_at: 1 }] });
      }
      if (path.endsWith("/prompt")) {
        prompts.push(body);
        if (prompts.length === 1) return new Promise<Response>((resolve) => { reply = resolve; });
        return Response.json({ turnId: "two", state: "running" });
      }
    },
  }));
  const attach = await view.findByText("Include 1 open diff annotations");
  const input = view.getByPlaceholderText(/Ask this tool/) as HTMLTextAreaElement;
  fireEvent.change(input, { target: { value: "first" } });
  fireEvent.click(view.getByText("Send"));
  fireEvent.change(input, { target: { value: "next" } });
  fireEvent.keyDown(input, { ctrlKey: true, key: "Enter" });
  assert.equal(prompts.length, 1);
  frame({ event: "session.state", sessionId: "A", turnId: "one", state: "finished", usage: { input_tokens: 4 } });
  assert.ok(view.getByText("4/0 tok"));
  await act(async () => reply(Response.json({ turnId: "one", state: "running" })));
  assert.equal(input.value, "next");
  assert.equal(attach.isConnected, false);
  assert.ok(view.getByText("Done"));
  fireEvent.click(view.getByText("Send"));
  assert.deepEqual(prompts, [
    { text: "first", annotationIds: ["note"], wait: false },
    { text: "next", annotationIds: [], wait: false },
  ]);
});

test("resubscription paginates missing history, merges live events once and unlocks the composer", async (t) => {
  const frame = fakeSocket(t);
  const session = agent("A", "codex");
  const cursors: number[] = [];
  let reconnected = false;
  const view = renderWorkspace(t, agentServer([session], {
    request(path) {
      if (!path.includes("/sessions/A?")) return;
      const after = Number(new URL(path, window.location.href).searchParams.get("afterSeq"));
      cursors.push(after);
      const count = !reconnected ? 1 : after === 1 ? 300 : 1;
      const events = Array.from({ length: count }, (_, i) => {
        const seq = after + i + 1;
        return { seq, session_id: "A", event_type: "assistant_text", payload: { text: "event-" + seq } };
      });
      return Response.json({
        session: { ...session, execution_state: reconnected ? "finished" : "running" },
        annotations: [], events,
      });
    },
  }));
  await view.findByText("event-1");
  reconnected = true;
  frame({ event: "session.event", sessionId: "A", turnId: "one", seq: 302, eventType: "assistant_text", payload: { text: "event-302" } });
  frame({ event: "subscribed", deskId: desk.id });
  await view.findByText("Done");
  assert.deepEqual(cursors, [0, 1, 301]);
  assert.equal(view.getAllByText("event-302").length, 1);
  const stream = view.container.querySelectorAll(".wb-event__body");
  assert.equal(stream.length, 302);
  assert.equal(stream[300]?.textContent, "event-301");
  assert.equal(stream[301]?.textContent, "event-302");
});

test("general desks and shared handover worktrees cannot broadcast", async (t) => {
  for (const kind of ["general", "code"]) {
    const sessions = [agent("A", "codex"), agent("B", "claude-code", kind === "code" ? "/wt/A" : "/wt/B")];
    const view = renderWorkspace(t, agentServer(sessions, { kind }));
    fireEvent.click(await view.findByText("Split view"));
    fireEvent.click(view.getByRole("tab", { name: /Session B/ }), { shiftKey: true });
    assert.equal(view.queryByPlaceholderText(/Broadcast prompt to both/), null);
    assert.equal(Boolean(view.queryByText("Compare")), kind === "code");
    assert.equal(Boolean(view.queryByText("Fan-out")), kind === "code");
    view.unmount();
  }
});

test("split drafts stay with the selected sessions and only rejected sends are retried", async (t) => {
  const attempts: string[] = [];
  const sessions = [agent("A", "codex"), agent("B", "claude-code"), agent("C", "gemini-cli")];
  const view = renderWorkspace(t, agentServer(sessions, {
    request(path) {
      if (!path.endsWith("/prompt")) return;
      attempts.push(path);
      if (attempts.length === 2) return Response.json({ detail: "Unavailable" }, { status: 503 });
      return Response.json({ turnId: path, state: "running" });
    },
  }));
  fireEvent.click(await view.findByText("Split view"));
  const selectRight = (id: string) => fireEvent.click(view.getByText("Session " + id), { shiftKey: true });
  selectRight("B");
  const draft = () => view.getByPlaceholderText(/Broadcast prompt to both/) as HTMLInputElement;
  fireEvent.change(draft(), { target: { value: "both" } });
  selectRight("C");
  assert.equal(draft().value, "");
  selectRight("B");
  assert.equal(draft().value, "both");
  fireEvent.click(view.getByText("Send both"));
  await view.findByText(/Unavailable/);
  fireEvent.click(view.getByText("Retry failed sends only"));
  await waitFor(() => assert.equal(draft().value, ""));
  assert.deepEqual(attempts, ["A", "B", "B"].map((id) => "/api/workbench/sessions/" + id + "/prompt"));
  fireEvent.change(draft(), { target: { value: "later" } });
  assert.equal((view.getByText("Send both").closest("button") as HTMLButtonElement).disabled, true);
});

test("the compare dialog preserves a created side on retry and checks both worktrees before dispatch", async (t) => {
  const sessions: Agent[] = [];
  const creates: unknown[] = [];
  const prompts: string[] = [];
  const view = renderWorkspace(t, agentServer(sessions, {
    request(path, body) {
      if (path.endsWith("/sessions")) {
        creates.push(body);
        if (creates.length === 2) return Response.json({ detail: "Not installed" }, { status: 409 });
        const id = String(body?.toolId);
        const session = agent(id, id, creates.length === 1 ? "/wt/left" : null);
        sessions.push(session);
        return Response.json({ session });
      }
      if (path.endsWith("/prompt")) {
        prompts.push(path);
        return Response.json({ turnId: path, state: "running" });
      }
    },
  }));
  fireEvent.click((await view.findAllByText("Compare"))[0]!);
  const input = await view.findByPlaceholderText(/Refactor auth middleware/);
  fireEvent.change(input, { target: { value: "implement" } });
  fireEvent.click(view.getByText("Start split compare"));
  await view.findByText(/claude-code: Not installed/);
  assert.equal((input as HTMLTextAreaElement).value, "implement");
  fireEvent.click(view.getByText("Continue with created sessions"));
  await view.findByText(/No prompt was sent/);
  assert.deepEqual(creates, ["codex", "claude-code", "claude-code"].map((toolId) => ({ toolId, createWorktree: true })));
  assert.deepEqual(prompts, []);
  sessions[1]!.worktree_path = "/wt/right";
  fireEvent.click(view.getByText("Continue with created sessions"));
  await view.findByText("Single pane");
  assert.equal(creates.length, 3);
  assert.deepEqual(prompts, ["codex", "claude-code"].map((id) => "/api/workbench/sessions/" + id + "/prompt"));
});

test("repeated subscription recovers both panes and a stream-accepted turn is never a retry target", async (t) => {
  const frame = fakeSocket(t);
  const sessions = [agent("A", "codex"), agent("B", "claude-code")];
  const reads: string[] = [];
  const attempts: string[] = [];
  let loseAck!: (error: Error) => void;
  const view = renderWorkspace(t, agentServer(sessions, {
    request(path) {
      const id = path.match(/\/sessions\/([^/?]+)/)?.[1];
      if (!id) return;
      if (path.includes("?afterSeq=")) reads.push(id);
      if (!path.endsWith("/prompt")) return;
      attempts.push(id);
      if (id === "A") return new Promise<Response>((_, reject) => { loseAck = reject; });
      if (attempts.length === 2) return Response.json({ detail: "Unable to start" }, { status: 409 });
      return Response.json({ turnId: "turnB", state: "running" });
    },
  }));
  fireEvent.click(await view.findByText("Split view"));
  fireEvent.click(view.getByText("Session B"), { shiftKey: true });
  await waitFor(() => assert.deepEqual(reads, ["A", "B"]));
  for (let i = 0; i < 2; i++) {
    reads.length = 0;
    frame({ event: "subscribed", deskId: desk.id });
    await waitFor(() => assert.deepEqual(reads, ["A", "B"]));
  }
  fireEvent.change(view.getByPlaceholderText(/Broadcast prompt to both/), { target: { value: "implement" } });
  fireEvent.click(view.getByText("Send both"));
  frame({
    event: "session.event", sessionId: "A", turnId: "turnA", seq: 1,
    eventType: "user_prompt", payload: { text: "implement" },
  });
  await act(async () => loseAck(new Error("Lost response")));
  fireEvent.click(await view.findByText("Retry failed sends only"));
  assert.deepEqual(attempts, ["A", "B", "B"]);
});

function gitStatus(id = "A") {
  return {
    branch: "feature-" + id, headCommit: "sha-" + id, remote: "origin", remoteUrl: "https://example.com/acme/repo",
    stagedFiles: ["both.ts", "one.ts"], stagedCount: 2,
    unstagedFiles: ["both.ts", "two.ts"], unstagedCount: 2,
    untrackedFiles: ["new.ts"], untrackedCount: 1, excludedPaths: [".env.local"],
    dirty: true, protectedBranch: false, ghAvailable: true, pullRequest: null,
  };
}

test("Fleet opens the clicked session's Git worktree and refuses sessions outside the desk", async (t) => {
  const reads: string[] = [];
  const view = renderWorkspace(t, agentServer([agent("A", "codex"), agent("B", "claude-code")], {
    request(path) {
      if (path.endsWith("/fleet")) return Response.json({
        sessions: ["other", "B"].map((sessionId) => ({
          sessionId, sessionTitle: sessionId, deskId: "desk", deskTitle: "Project", lane: "idle", toolId: "codex",
        })),
      });
      if (path.endsWith("/git/status")) {
        reads.push(path);
        return Response.json({ git: gitStatus("B") });
      }
    },
  }), "/workbench");
  const buttons = await view.findAllByText("Open");
  fireEvent.click(buttons[0]!);
  await view.findByText(/That session is no longer available/);
  assert.deepEqual(reads, []);
  fireEvent.click(view.getAllByText("Open")[1]!);
  await view.findByText("Push branch");
  assert.deepEqual(reads, ["/api/workbench/sessions/B/git/status"]);
  assert.equal(view.getAllByText("Session B").length, 2);
});

test("Ship previews the exact unique paths, refreshes on conflicts and does not commit a truncated list", async (t) => {
  const git = gitStatus();
  const attempts: unknown[] = [];
  const view = renderWorkspace(t, agentServer([agent("A", "codex")], {
    request(path, body) {
      if (path.endsWith("/git/status")) return Response.json({ git });
      if (path.endsWith("/git/commit")) {
        attempts.push(body);
        git.untrackedFiles.push("late.ts");
        git.untrackedCount++;
        return Response.json({ detail: "Files changed" }, { status: 409 });
      }
    },
  }), "/workbench/desk");
  await view.findByText("Files to commit (4)");
  assert.ok(view.getByText(".env.local"));
  assert.ok(view.getByText("both.ts new.ts one.ts two.ts"));
  fireEvent.change(view.getByPlaceholderText(/feat: describe/), { target: { value: "ship" } });
  const commit = () => view.getByText("Commit").closest("button")!;
  fireEvent.click(commit());
  await view.findByText(/Files changed.*confirm again/);
  await view.findByText("Files to commit (5)");
  fireEvent.click(view.getByText("Stage all changes in worktree"));
  assert.ok(view.getByText("both.ts one.ts"));
  fireEvent.click(commit());
  await waitFor(() => assert.equal(commit().disabled, false));
  assert.deepEqual(attempts, [
    { message: "ship", stageAll: true, expectedPaths: ["both.ts", "new.ts", "one.ts", "two.ts"] },
    { message: "ship", stageAll: false, expectedPaths: ["both.ts", "one.ts"] },
  ]);
  git.stagedCount = 201;
  fireEvent.click(view.getByRole("button", { name: "Refresh" }));
  await view.findByText(/The full list does not fit/);
  assert.equal(commit().disabled, true);
});

test("Ship invalidates stale push and PR confirmations and never publishes from stale staging evidence", async (t) => {
  const git = gitStatus();
  const writes: Array<Record<string, unknown> | undefined> = [];
  const view = renderWorkspace(t, agentServer([agent("A", "codex")], {
    request(path, body) {
      if (path.endsWith("/git/status")) return Response.json({ git });
      if (path.endsWith("/staging")) return Response.json({ bundles: [{
        id: "old", desk_id: "desk", source_session_id: "A", summary: "old evidence", evidence: [],
        branch_name: git.branch, head_commit: "sha-old", push_state: "draft",
      }] });
      if (path.endsWith("/git/push") || path.endsWith("/git/pr")) {
        writes.push(body);
        return Response.json({ detail: "Target changed" }, { status: 409 });
      }
    },
  }), "/workbench/desk");
  fireEvent.click(await view.findByText("Push branch"));
  assert.ok(view.getByText("sha-A → https://example.com/acme/repo"));
  git.headCommit = "sha-next";
  fireEvent.click(view.getByRole("button", { name: "Refresh" }));
  await view.findByText(/Review the latest Git status/);
  assert.equal(view.queryByText("Confirm push"), null);
  fireEvent.click(view.getByText("Push branch"));
  fireEvent.click(view.getByText("Confirm push"));
  await view.findByText(/Target changed.*confirm again/);
  assert.equal(view.queryByText("Confirm push"), null);
  fireEvent.click(view.getByText("Create Pull Request"));
  assert.equal((view.getByPlaceholderText(/What changed/) as HTMLTextAreaElement).value, "");
  const confirm = () => fireEvent.click(view.getByText(/I confirm publishing/));
  const publish = () => view.getByText("Create PR").closest("button")!;
  confirm();
  assert.equal(publish().disabled, false);
  git.remoteUrl = "https://example.com/acme/other";
  fireEvent.click(view.getByRole("button", { name: "Refresh" }));
  await view.findByText(/sha-next → https:\/\/example.com\/acme\/other/);
  assert.equal(publish().disabled, true);
  confirm();
  fireEvent.click(publish());
  await view.findByText(/Target changed.*confirm again/);
  assert.equal(publish().disabled, true);
  assert.deepEqual(writes, [
    { remote: "origin", confirmed: true, expectedBranch: "feature-A", expectedHead: "sha-next",
      expectedRemoteUrl: "https://example.com/acme/repo" },
    { title: "Project", body: "", draft: false, confirmed: true, expectedBranch: "feature-A",
      expectedHead: "sha-next", expectedRemoteUrl: git.remoteUrl },
  ]);
});

test("Ship only uses matching draft bundles and reports a successful PR with a bundle warning", async (t) => {
  const writes: unknown[] = [];
  const git = gitStatus();
  const view = renderWorkspace(t, agentServer([agent("A", "codex")], {
    request(path, body) {
      if (path.endsWith("/git/status")) return Response.json({ git });
      if (path.endsWith("/staging")) return Response.json({ bundles: [{
        id: "current", desk_id: "desk", source_session_id: "A", summary: "tested", evidence: [],
        branch_name: git.branch, head_commit: git.headCommit, push_state: "draft",
      }] });
      if (path.endsWith("/git/pr")) {
        writes.push(body);
        return Response.json({ url: "https://example.com/pull/1", bundleWarning: "Bundle already updated" });
      }
    },
  }), "/workbench/desk");
  fireEvent.click(await view.findByText("Create Pull Request"));
  fireEvent.click(view.getByText(/I confirm publishing/));
  fireEvent.click(view.getByText("Create PR"));
  await view.findByText("Bundle already updated");
  assert.ok(view.getByText(/Pull Request created/));
  assert.equal(view.queryByText("Create Pull Request"), null);
  assert.deepEqual(writes, [{
    title: "Project", body: "tested", draft: false, confirmed: true, stagingBundleId: "current",
    expectedBranch: git.branch, expectedHead: git.headCommit, expectedRemoteUrl: git.remoteUrl,
  }]);
});

test("a trusted setup script still needs an isolated worktree", async (t) => {
  const view = renderWorkspace(t, agentServer([agent("A", "codex", null)], {
    request(path) {
      if (path.endsWith("/bootstrap")) return Response.json({ bootstrap: {
        hasConfig: true, hasSetupScript: true, trusted: true, setupScript: "setup",
        includedFiles: [], sharedDirectories: [],
      } });
    },
  }), "/workbench/desk");
  await view.findByText(/Select a session with an isolated Git worktree/);
  assert.equal(view.queryByText("Run setup script"), null);
});

function editorFiles(path: string) {
  if (path.endsWith("/files")) return Response.json({
    entries: ["one.ts", "two.ts"].map((name) => ({ name, path: name, kind: "file" })),
  });
  const match = path.match(/\/sessions\/(\w+)\/files\/content\?path=(.*)/);
  if (match) return Response.json({ path: match[2], content: match[1] + "-" + match[2], sha256: "sha-" + match[2] });
}

test("the file editor retains drafts across tabs, session changes and rejected reloads", async (t) => {
  const requests: string[] = [];
  const view = renderWorkspace(t, agentServer([agent("A", "codex"), agent("B", "claude-code")], {
    request(path, body) {
      if (body) requests.push(path);
      return editorFiles(path);
    },
  }));
  const original = window.confirm;
  window.confirm = () => false;
  t.after(() => { window.confirm = original; });
  fireEvent.click(await view.findByText("Files"));
  fireEvent.click(await view.findByText("one.ts"));
  const first = await view.findByLabelText("one.ts");
  fireEvent.change(first, { target: { value: "unsaved A" } });
  fireEvent.click(view.getByText("Ask Agent"));
  assert.equal(view.queryByPlaceholderText(/Instruction for Agent/), null);
  fireEvent.click(view.getByText("Reload"));
  assert.equal((first as HTMLTextAreaElement).value, "unsaved A");
  fireEvent.click(view.getByText("Session B"));
  fireEvent.click(view.getByText("Files"));
  fireEvent.click(await view.findByText("one.ts"));
  assert.equal((await view.findByLabelText("one.ts") as HTMLTextAreaElement).value, "B-one.ts");
  fireEvent.click(view.getByText("Session A"));
  fireEvent.click(view.getByText("Files"));
  assert.equal((await view.findByLabelText("one.ts") as HTMLTextAreaElement).value, "unsaved A");
  assert.deepEqual(requests, []);
});

test("late file reads and saves never overwrite a different file or its expected hash", async (t) => {
  let finishRead!: (r: Response) => void;
  let finishSave!: (r: Response) => void;
  const saves: unknown[] = [];
  const view = renderWorkspace(t, agentServer([agent("A", "codex")], {
    request(path, body) {
      if (path.endsWith("content?path=one.ts") && !saves.length) return new Promise<Response>((r) => { finishRead = r; });
      if (path.endsWith("/files/content") && body) {
        saves.push(body);
        if (saves.length === 1) return new Promise<Response>((r) => { finishSave = r; });
        return Response.json({ detail: "changed externally" }, { status: 409 });
      }
      return editorFiles(path);
    },
  }));
  fireEvent.click(await view.findByText("Files"));
  fireEvent.click(await view.findByText("one.ts"));
  fireEvent.click(view.getByText("two.ts"));
  const second = await view.findByLabelText("two.ts") as HTMLTextAreaElement;
  fireEvent.change(second, { target: { value: "edit 2" } });
  await act(async () => finishRead(Response.json({ path: "one.ts", content: "stale", sha256: "old" })));
  assert.equal(second.isConnected, true);
  assert.equal(second.value, "edit 2");
  fireEvent.keyDown(second, { key: "s", ctrlKey: true });
  fireEvent.keyDown(second, { key: "s", ctrlKey: true });
  assert.equal(saves.length, 1);
  fireEvent.click(view.getByText("one.ts"));
  const first = await view.findByLabelText("one.ts") as HTMLTextAreaElement;
  fireEvent.change(first, { target: { value: "edit 1" } });
  await act(async () => finishSave(Response.json({ path: "two.ts", sha256: "new-two", lineCount: 1 })));
  fireEvent.keyDown(first, { key: "s", metaKey: true });
  await view.findByText(/File changed on disk/);
  assert.equal(first.value, "edit 1");
  assert.deepEqual(saves, [
    { path: "two.ts", content: "edit 2", expectedSha256: "sha-two.ts" },
    { path: "one.ts", content: "edit 1", expectedSha256: "sha-one.ts" },
  ]);
});

test("terminal search treats adjacent ANSI styles as a single literal match", async (t) => {
  const view = renderWorkspace(t, agentServer([agent("A", "codex")], {
    request(path) {
      if (path.includes("pty-tail")) return Response.json({ dataB64: btoa("ERROR: \x1b[31m[failed]\x1b[0m (2)") });
    },
  }));
  fireEvent.click(await view.findByText("Terminal"));
  await view.findByText("[failed]");
  fireEvent.click(view.getByText("Search"));
  fireEvent.change(view.getByPlaceholderText(/Search scrollback/), { target: { value: "error: [failed]" } });
  assert.ok(view.getByText("1 / 1"));
  const marked = view.container.querySelectorAll("mark[data-current=true]");
  assert.equal(Array.from(marked, (m) => m.textContent).join(""), "ERROR: [failed]");
});

test("Design Mode rebinds on iframe load and submits page context as tainted", async (t) => {
  const browser = { ...agent("browser", "browser", null), tool_kind: "interactive" };
  const sent: Array<Record<string, unknown> | undefined> = [];
  const view = renderWorkspace(t, agentServer([browser, agent("A", "codex")], {
    request(path, body) {
      if (path.endsWith("/prompt")) {
        sent.push(body);
        return Response.json({ turnId: "design", state: "running" });
      }
      if (path.endsWith("/git/status")) return Response.json({ git: gitStatus() });
    },
  }), "/workbench/desk");
  fireEvent.click(await view.findByText("Design Mode"));
  const frame = view.container.querySelector("iframe")!;
  const field = view.getByPlaceholderText(/checkout-btn/) as HTMLTextAreaElement;
  const loads = ["original", "reloaded"];
  for (const id of loads) {
    const child = new Window({ url: "http://localhost:4321/" });
    t.after(() => child.happyDOM.close());
    Object.defineProperty(frame, "contentDocument", { configurable: true, value: child.document });
    fireEvent.load(frame);
    const button = child.document.createElement("button");
    button.id = id;
    child.document.body.appendChild(button);
    fireEvent.click(button);
    assert.ok(field.value.includes("button#" + id));
  }
  fireEvent.click(view.getByText("Send UI context to Agent"));
  await waitFor(() => assert.equal(sent.length, 1));
  assert.match(String(sent[0]?.text), /button#reloaded/);
  assert.equal(sent[0]?.tainted, true);
  assert.equal(sent[0]?.wait, false);
});

test("Fan-out replays a timeout and 425 with one request ID, then retries only eligible failures", async (t) => {
  // Radix dispatches a native change event when its selected row changes.
  const originalEvent = globalThis.Event;
  Object.assign(globalThis, { Event: window.Event });
  t.after(() => { globalThis.Event = originalEvent; });
  const calls: Array<{ requestId: string; tasks: Array<{ prompt: string; createWorktree: boolean }> }> = [];
  const sessions = [agent("A", "codex")];
  const view = renderWorkspace(t, agentServer(sessions, {
    request(path, body) {
      if (!path.endsWith("/fanout")) return;
      const request = body as typeof calls[number];
      calls.push(request);
      if (calls.length === 1) throw new Error("timeout");
      if (calls.length === 2) return Response.json({ detail: "In progress" }, { status: 425 });
      if (calls.length === 3) {
        const session = agent("B", "codex");
        sessions.push(session);
        return Response.json({
          requestId: request.requestId,
          spawned: [{ taskIndex: 0, session, sessionId: session.id }, { taskIndex: 3, sessionId: "gone", turnId: "old", state: "deleted" }],
          failed: [
            { taskIndex: 1, detail: "Try again", retryable: true },
            { taskIndex: 2, detail: "Check session", sessionId: "C", retryable: false },
          ],
        });
      }
      if (calls.length === 4) return Response.json({ detail: "Quota exceeded" }, { status: 409 });
      const session = agent("D", "claude-code");
      sessions.push(session);
      return Response.json({ requestId: request.requestId, spawned: [{ taskIndex: 0, session, sessionId: session.id }], failed: [] });
    },
  }));
  fireEvent.click(await view.findByText("Fan-out"));
  fireEvent.click(view.getByText("Add subtask"));
  fireEvent.click(view.getByText("Add subtask"));
  const rows = () => view.getAllByPlaceholderText(/Describe what this isolated worker/) as HTMLTextAreaElement[];
  rows().forEach((el, i) => fireEvent.change(el, { target: { value: "task " + i } }));
  fireEvent.click(view.getByText("Launch 4 workers"));
  fireEvent.click(await view.findByText("Resume dispatch"));
  fireEvent.click(await view.findByText("Resume dispatch"));
  await view.findByText(/Check session/);
  assert.match(calls[0]!.requestId, /^[0-9a-f-]{36}$/);
  assert.ok(calls[0]!.tasks.every((task) => task.createWorktree === true));
  assert.deepEqual(calls[0], calls[1]);
  assert.deepEqual(calls[1], calls[2]);
  assert.deepEqual(rows().map((el) => el.value), ["task 1"]);
  fireEvent.click(view.getByText("Retry failed workers only"));
  await view.findByText("Quota exceeded");
  assert.equal(rows()[0]!.disabled, false);
  assert.notEqual(calls[2]!.requestId, calls[3]!.requestId);
  assert.deepEqual(calls[3]!.tasks, [calls[0]!.tasks[1]]);
  fireEvent.change(rows()[0]!, { target: { value: "revised" } });
  fireEvent.click(view.getByText("Retry failed workers only"));
  await view.findByText("Single pane");
  assert.notEqual(calls[3]!.requestId, calls[4]!.requestId);
  assert.equal(calls[4]!.tasks[0]?.prompt, "revised");
});

test("coordinator privileges require explicit opt-in for each external agent", async (t) => {
  const creates: Array<Record<string, unknown> | undefined> = [];
  const sessions = [agent("A", "codex")];
  const view = renderWorkspace(t, agentServer(sessions, {
    request(path, body) {
      if (!path.endsWith("/sessions")) return;
      creates.push(body);
      const session = agent("new" + creates.length, String(body?.toolId));
      sessions.push(session);
      return Response.json({ session });
    },
  }));
  fireEvent.click(await view.findByText("Add tool"));
  fireEvent.click(await view.findByText(/Allow an external MCP agent/));
  fireEvent.click(view.getByText("claude-code"));
  await waitFor(() => assert.equal(creates.length, 1));
  await waitFor(() => assert.equal(view.queryByText(/Allow an external MCP agent/), null));
  fireEvent.click(view.getByText("Add tool"));
  fireEvent.click(await view.findByText("gemini-cli"));
  await waitFor(() => assert.equal(creates.length, 2));
  assert.equal(creates[0]?.coordinator, true);
  assert.equal(creates[0]?.createWorktree, true);
  assert.equal(creates[1]?.coordinator, false);
});

// Existing scenarios exercise a regular desktop window with a docked inspector.
window.happyDOM.setViewport({ width: 1440 });

test("a Fleet diff link follows tabs, keeps file edits, and survives closing the linked session", async (t) => {
  const sessions = [agent("A", "codex"), agent("B", "claude-code")];
  const reviews: string[] = [];
  const changes: Array<{ sessionId?: string; view?: string }> = [];
  const previous = deskRoute.options.onStay;
  deskRoute.update({ onStay: ({ search }) => { changes.push(search); } });
  t.after(() => { deskRoute.update({ onStay: previous }); });
  const originalConfirm = window.confirm;
  let confirms = 0;
  window.confirm = () => { confirms++; return false; };
  t.after(() => { window.confirm = originalConfirm; });
  const view = renderWorkspace(t, agentServer(sessions, {
    request(path) {
      if (path.endsWith("/annotations")) {
        reviews.push(path);
        return Response.json({ annotations: [] });
      }
      if (path.includes("/sessions/B?cleanupWorktree=")) {
        sessions.pop();
        return new Response(null, { status: 204 });
      }
      return editorFiles(path);
    },
  }), "/workbench/desk?sessionId=B&view=diff");
  await view.findByText(/Working tree is clean/);
  assert.deepEqual(reviews, ["/api/workbench/sessions/B/annotations"]);
  const tab = (id: string) => view.getByRole("tab", { name: new RegExp("Session " + id) });
  fireEvent.click(tab("B"));
  await view.findByPlaceholderText(/Ask this tool/);
  assert.equal(changes.at(-1)?.sessionId, "B");
  assert.equal(changes.at(-1)?.view, undefined);
  fireEvent.click(view.getByText("Files"));
  fireEvent.click(await view.findByText("one.ts"));
  const input = await view.findByLabelText("one.ts") as HTMLTextAreaElement;
  assert.equal(input.value, "B-one.ts");
  fireEvent.change(input, { target: { value: "draft B" } });
  fireEvent.click(tab("A"));
  await waitFor(() => assert.equal(changes.at(-1)?.sessionId, "A"));
  assert.equal(confirms, 0);
  fireEvent.click(tab("B"));
  await waitFor(() => assert.equal(changes.at(-1)?.sessionId, "B"));
  fireEvent.click(view.getByText("Files"));
  const restored = await view.findByLabelText("one.ts") as HTMLTextAreaElement;
  assert.equal(restored.value, "draft B");
  fireEvent.change(restored, { target: { value: "B-one.ts" } });
  fireEvent.click(tab("B").querySelector("button")!);
  await waitFor(() => assert.equal(changes.at(-1)?.sessionId, "A"));
  await waitFor(() => assert.equal(view.queryAllByRole("tab", { name: /Session B/ }).length, 0));
  assert.equal(tab("A").getAttribute("aria-selected"), "true");
  assert.equal(confirms, 0);
});

test("a review link cannot select a session owned by another desk", async (t) => {
  const requests: string[] = [];
  const view = renderWorkspace(t, agentServer([agent("A", "codex"), { ...agent("B", "claude-code"), desk_id: "other" }], {
    request(path) {
      if (path.includes("/sessions/")) requests.push(path);
    },
  }), "/workbench/desk?sessionId=B&view=diff");
  await view.findByText(/That session is no longer available/);
  assert.deepEqual(requests, []);
});

test("the right pane can be promoted and handed over without duplicating or targeting its partner", async (t) => {
  const handovers: string[] = [];
  const b = { ...agent("B", "claude-code"), execution_state: "quota_limited", worktree_branch: "feature-B" };
  const view = renderWorkspace(t, agentServer([agent("A", "codex"), b], {
    request(path) {
      if (path.endsWith("/annotations")) return Response.json({ annotations: [] });
      if (path.endsWith("/handover")) {
        handovers.push(path);
        return Response.json({ detail: "Handover blocked" }, { status: 409 });
      }
    },
  }), "/workbench/desk?sessionId=A");
  fireEvent.click(await view.findByText("Split view"));
  const tab = (id: string) => view.getByRole("tab", { name: new RegExp("Session " + id) });
  const panes = () => [...view.container.querySelectorAll(".wb-panes > .wb-pane")].map((p) => p.getAttribute("data-session-id"));
  fireEvent.click(tab("B"), { shiftKey: true });
  await waitFor(() => assert.deepEqual(panes(), ["A", "B"]));
  const originalPane = view.container.querySelector('.wb-panes > [data-session-id="B"]');
  fireEvent.click(await view.findByText("Hand over engine"));
  await waitFor(() => assert.deepEqual(panes(), ["B", "A"]));
  assert.ok(originalPane?.isConnected);
  await waitFor(() => assert.match(view.container.querySelector(".wb-drawer")!.textContent!, /feature-B/));
  fireEvent.click(view.getByText("Hand over worktree"));
  await view.findByText("Handover blocked");
  assert.deepEqual(handovers, ["/api/workbench/sessions/B/handover"]);
  fireEvent.click(tab("A"));
  await waitFor(() => assert.deepEqual(panes(), ["A", "B"]));
});

test("a narrow general desk keeps its inspector closed and only splits into actual sessions", async (t) => {
  window.happyDOM.setViewport({ width: 1100 });
  t.after(() => { window.happyDOM.setViewport({ width: 1440 }); });
  const reads: string[] = [];
  const view = renderWorkspace(t, agentServer([agent("A", "codex"), agent("B", "claude-code")], {
    kind: "general",
    request(path) { if (path.endsWith("/diff")) reads.push(path); },
  }), "/workbench/desk?sessionId=A&view=diff");
  const split = await view.findByText("Split view");
  const body = view.container.querySelector(".wb-body")!;
  assert.equal(body.hasAttribute("data-drawer-open"), false);
  assert.ok(!view.container.querySelector(".wb-drawer"));
  assert.ok(!view.queryByText("Diff"));
  fireEvent.keyDown(window, { altKey: true, key: "d" });
  fireEvent.click(split);
  assert.deepEqual([...body.querySelectorAll(".wb-panes > .wb-pane")].map((p) => p.getAttribute("data-session-id")), ["A", "B"]);
  fireEvent.click(view.getByText("Inspect & Stage"));
  assert.equal(body.getAttribute("data-drawer-open"), "true");
  assert.ok(view.container.querySelector(".wb-drawer"));
  assert.deepEqual(reads, []);
});

test("composer drafts and annotation choices survive tabs, Diff and a failed send while away", async (t) => {
  const sessions = [agent("A", "codex"), agent("B", "claude-code")];
  const prompts: unknown[] = [];
  let respond!: (res: Response) => void;
  const view = renderWorkspace(t, agentServer(sessions, {
    request(path, body) {
      if (path.includes("/sessions/A?")) {
        return Response.json({ session: sessions[0], annotations: [{ id: "note", status: "open" }], events: [] });
      }
      if (path.endsWith("/prompt")) {
        prompts.push(body);
        return new Promise<Response>((resolve) => { respond = resolve; });
      }
    },
  }));
  const tab = (name: RegExp) => fireEvent.click(view.getByRole("tab", { name }));
  const input = () => view.getByPlaceholderText(/Ask this tool/) as HTMLTextAreaElement;
  const attach = /Include 1 open diff annotations/;
  fireEvent.click(await view.findByRole("button", { name: attach }));
  fireEvent.change(input(), { target: { value: "only A" } });
  tab(/Session B/);
  assert.equal(input().value, "");
  fireEvent.change(input(), { target: { value: "only B" } });
  tab(/Diff/);
  assert.ok(view.getByText("review-B"));
  tab(/Session B/);
  assert.equal(input().value, "only B");
  tab(/Session A/);
  assert.equal(input().value, "only A");
  assert.equal(view.getByRole("button", { name: attach }).getAttribute("aria-pressed"), "false");
  assert.deepEqual(prompts, []);
  fireEvent.keyDown(input(), { key: "Enter", metaKey: true });
  tab(/Session B/);
  await act(async () => respond(Response.json({ detail: "Retry later" }, { status: 503 })));
  assert.equal(view.queryByText("Retry later"), null);
  assert.equal(input().value, "only B");
  tab(/Session A/);
  assert.ok(await view.findByText("Retry later"));
  assert.equal(input().value, "only A");
  fireEvent.keyDown(input(), { key: "Enter", ctrlKey: true });
  fireEvent.change(input(), { target: { value: "another edit" } });
  fireEvent.change(input(), { target: { value: "only A" } });
  tab(/Session B/);
  await act(async () => respond(Response.json({ turnId: "ok", state: "running" })));
  tab(/Session A/);
  assert.equal(input().value, "only A");
  assert.deepEqual(prompts, Array(2).fill({ text: "only A", annotationIds: [], wait: false }));
});

test("composer suggestions fill but never send or replace a draft, with no terminal on hosted or built-in sessions", async (t) => {
  for (const hosted of [false, true]) {
    const session = { ...agent("A", hosted ? "codex" : "builtin"), view_mode: "terminal" };
    const prompts: unknown[] = [];
    const view = renderWorkspace(t, agentServer([session], {
      request(path, body) {
        if (path.endsWith("/desks")) return Response.json({
          desks: [{ ...desk, kind: hosted ? "general" : "code", execution_host: hosted ? "server_hosted" : "local_sidecar", sessions: [session] }],
        });
        if (path.endsWith("/prompt")) prompts.push(body);
      },
    }));
    const suggestion = "Help me plan the next steps";
    const first = await view.findByRole("button", { name: suggestion });
    assert.equal(view.container.querySelector(".wb-session-welcome h2")?.textContent, desk.title);
    assert.equal(view.container.querySelector(".wb-pane__controls")?.textContent?.includes("Terminal"), false);
    fireEvent.click(first);
    const input = view.getByPlaceholderText(/Ask this tool/) as HTMLTextAreaElement;
    assert.equal(input.value, suggestion);
    assert.equal(window.document.activeElement, input);
    const next = view.getByRole("button", { name: "Create a checklist" });
    fireEvent.click(next);
    assert.equal(input.value, suggestion);
    assert.deepEqual(prompts, []);
    view.unmount();
  }
});

test("composer scrolling follows live output only while the reader remains near the bottom", async (t) => {
  const frame = fakeSocket(t);
  const view = renderWorkspace(t, agentServer([agent("A", "codex")]));
  await view.findByText("Explain the project structure");
  const stream = view.container.querySelector(".wb-stream") as HTMLElement;
  let height = 830;
  Object.defineProperties(stream, {
    clientHeight: { value: 800 },
    scrollHeight: { get: () => height },
  });
  const append = (seq: number) => {
    height += 100;
    frame({ event: "session.event", sessionId: "A", eventType: "assistant_text", seq, payload: { text: "text-" + seq } });
    assert.ok(view.getByText("text-" + seq));
  };
  // A short history can be within the threshold even when explicitly scrolled to the top.
  stream.scrollTop = 0;
  fireEvent.scroll(stream);
  append(1);
  assert.equal(stream.scrollTop, 0);
  stream.scrollTop = 30;
  fireEvent.scroll(stream);
  append(2);
  assert.equal(stream.scrollTop, 30);
  stream.scrollTop = height - stream.clientHeight - 5;
  fireEvent.scroll(stream);
  append(3);
  assert.ok(stream.scrollTop >= height - stream.clientHeight);
});

test("composer cleanup drops deleted sessions and ignores late completions without clearing other drafts", async () => {
  const { SessionDrafts } = await import("../apps/web/src/components/workbench/session-drafts");
  const drafts = new SessionDrafts();
  drafts.edit("A", { prompt: "confidential", includeAnnotations: false });
  drafts.edit("B", { prompt: "keep" });
  let fail!: (reason: Error) => void;
  const sent = drafts.send("A", () => new Promise<void>((_, reject) => { fail = reject; }));
  drafts.retain(new Set(["B"]));
  fail(new Error("old session"));
  await sent;
  assert.deepEqual(drafts.get("A"), { prompt: "", includeAnnotations: true });
  assert.equal(drafts.get("B").prompt, "keep");
  await drafts.send("B", async () => {});
  assert.equal(drafts.get("B").prompt, "");
});

test("composer survives returning to the overview, retries history and releases a removed session", async (t) => {
  const { AgentStructuredView } = await import("../apps/web/src/components/workbench/AgentStructuredView");
  const session = agent("A", "codex");
  const sessions = [session];
  let online = false;
  const original = globalThis.fetch;
  globalThis.fetch = agentServer(sessions, {
    request(path) {
      if (!online && path.includes("/sessions/A?")) return Response.json({ detail: "History offline" }, { status: 503 });
    },
  });
  const qc = new QueryClient();
  qc.setQueryData(keys.me, { user: { name: "Owner" }, organizations: [] });
  t.after(() => { cleanup(); qc.clear(); globalThis.fetch = original; });
  function Switcher() {
    const { desks, refreshDesks } = useWorkbench();
    const [open, setOpen] = React.useState(true);
    const current = desks[0]?.sessions?.[0];
    return h(React.Fragment, null,
      h("button", { onClick: () => setOpen(!open) }, open ? "Overview" : "Reopen"),
      h("button", { onClick: () => void refreshDesks() }, "Reload desks"),
      open && current && h(AgentStructuredView, { session: current, onRequestHandover() {} }),
    );
  }
  const view = render(h(I18nextProvider, { i18n },
    h(QueryClientProvider, { client: qc },
      h(ApiProvider, { client: {} }, h(WorkbenchProvider, null, h(Switcher))),
    ),
  ));
  assert.ok(await view.findByText("History offline"));
  assert.equal(view.queryByText("Explain the project structure"), null);
  online = true;
  fireEvent.click(view.getByText("Retry"));
  await view.findByText("Explain the project structure");
  const input = () => view.getByPlaceholderText(/Ask this tool/) as HTMLTextAreaElement;
  fireEvent.change(input(), { target: { value: "unsent" } });
  fireEvent.click(view.getByText("Overview"));
  assert.equal(view.queryByPlaceholderText(/Ask this tool/), null);
  fireEvent.click(view.getByText("Reopen"));
  assert.equal(input().value, "unsent");
  sessions.pop();
  fireEvent.click(view.getByText("Reload desks"));
  await waitFor(() => assert.equal(view.queryAllByPlaceholderText(/Ask this tool/).length, 0));
  sessions.push(session);
  fireEvent.click(view.getByText("Reload desks"));
  assert.equal((await view.findByPlaceholderText(/Ask this tool/) as HTMLTextAreaElement).value, "");
});

function overviewFixture() {
  const sessions = [
    { ...agent("A", "codex"), title: "Update manuals", execution_state: "waiting_user" },
    { ...agent("B", "claude-code"), title: "Prepare invoices", execution_state: "finished" },
    { ...agent("C", "gemini-cli"), title: "Sync portal", execution_state: "queued" },
    { ...agent("D", "codex"), title: "Import users", execution_state: "idle" },
  ];
  const snapshot = {
    summary: {
      activeDesks: 1, totalSessions: 4, attentionCount: 1, runningCount: 1, reviewCount: 1, idleCount: 1,
      totalInputTokens: 0, totalOutputTokens: 0, totalCostUsd: 0,
    },
    sessions: sessions.map((session, i) => ({
      deskId: desk.id, deskTitle: desk.title, deskKind: desk.kind, executionHost: desk.execution_host,
      sessionId: session.id, sessionTitle: session.title, executionState: session.execution_state,
      toolId: session.tool_id, toolKind: session.tool_kind, linkedWorkId: null,
      branch: ["docs/mobile", "feature/billing", "fix/dashboard", "feature/accounts"][i],
      lane: ["attention", "review", "running", "idle"][i], latestSnippet: "", usage: {}, updatedAt: 1_800_000_000,
      worktreeDirty: session.id === "B", changedFiles: session.id === "B" ? 2 : 0, openAnnotations: 0,
    })),
  };
  return { sessions, snapshot };
}

test("Overview combines session and branch searches with status filters and distinguishes clear from reset", async (t) => {
  const { sessions, snapshot } = overviewFixture();
  const view = renderWorkspace(t, agentServer(sessions, {
    request(path) { if (path.endsWith("/fleet")) return Response.json(snapshot); },
  }), "/workbench");
  const search = await view.findByRole("searchbox", { name: /Search desks/ }) as HTMLInputElement;
  const type = (value: string) => fireEvent.change(search, { target: { value } });
  const visible = () => view.queryAllByRole("article").map((row) =>
    sessions.find((s) => row.textContent?.includes(s.title))?.id,
  );
  const filter = (name: RegExp) => view.getByRole("button", { name });
  type("  INVOICES ");
  assert.deepEqual(visible(), ["B"]);
  type("fix/DASH");
  assert.deepEqual(visible(), ["C"]);
  fireEvent.click(filter(/^Running\s*1$/));
  assert.deepEqual(visible(), ["C"]);
  fireEvent.click(filter(/^Needs attention\s*1$/));
  assert.deepEqual(visible(), []);
  assert.ok(view.getByText("No matching sessions."));
  fireEvent.click(filter(/^Clear search$/));
  assert.equal(search.value, "");
  assert.equal(filter(/^Needs attention\s*1$/).getAttribute("aria-pressed"), "true");
  assert.deepEqual(visible(), ["A"]);
  fireEvent.click(filter(/^To review\s*1$/));
  assert.deepEqual(visible(), ["B"]);
  fireEvent.click(filter(/^Other\s*1$/));
  assert.deepEqual(visible(), ["D"]);
  type("manuals");
  fireEvent.click(filter(/^Show all sessions$/));
  assert.equal(search.value, "");
  assert.equal(filter(/^All\s*4$/).getAttribute("aria-pressed"), "true");
  assert.deepEqual(visible().sort(), ["A", "B", "C", "D"]);
});

test("Overview preserves the last snapshot on a failed refresh and replaces it on retry", async (t) => {
  const { sessions, snapshot } = overviewFixture();
  let failed = false;
  const view = renderWorkspace(t, agentServer(sessions, {
    request(path) {
      if (path.endsWith("/fleet")) return failed
        ? Response.json({ detail: "Unavailable" }, { status: 503 })
        : Response.json(snapshot);
    },
  }), "/workbench");
  await view.findByText(/Prepare invoices/);
  const refresh = () => fireEvent.click(view.getByRole("button", { name: "Refresh" }));
  failed = true;
  refresh();
  await view.findByText(/Refresh failed/);
  assert.equal(view.queryAllByRole("article").length, 4);
  assert.ok(view.getByText(/Prepare invoices/));
  failed = false;
  snapshot.sessions[1]!.sessionTitle = "Invoices verified";
  refresh();
  await view.findByText(/Invoices verified/);
  assert.equal(view.queryAllByText(/Refresh failed|Prepare invoices/).length, 0);
});

test("Overview opens the selected changed-file count directly in that session's Diff", async (t) => {
  const { sessions, snapshot } = overviewFixture();
  const reads: string[] = [];
  const view = renderWorkspace(t, agentServer(sessions, {
    request(path) {
      if (path.endsWith("/fleet")) return Response.json(snapshot);
      if (path.endsWith("/annotations")) {
        reads.push(path);
        return Response.json({ annotations: [] });
      }
      if (path.endsWith("/diff")) {
        reads.push(path);
        const files = ["invoice.ts", "invoice.test.ts"].map((path) =>
          ({ path, status: "modified", additions: 1, deletions: 0, hunks: [] }),
        );
        return Response.json({ diff: { files, total_additions: 2, total_deletions: 0 } });
      }
    },
  }), "/workbench");
  fireEvent.click(await view.findByRole("button", { name: "2 changed" }));
  await view.findByTitle("invoice.test.ts");
  assert.equal(view.getByRole("tab", { name: /Diff/ }).getAttribute("aria-selected"), "true");
  assert.deepEqual([...new Set(reads)].sort(), ["/api/workbench/sessions/B/annotations", "/api/workbench/sessions/B/diff"]);
  fireEvent.click(view.getByRole("tab", { name: /Prepare invoices/ }));
  await view.findByPlaceholderText(/Ask this tool/);
  assert.equal(view.getByRole("tab", { name: /Prepare invoices/ }).getAttribute("aria-selected"), "true");
});

const fileOnlyTool = {
  tool_id: "builtin", name: "Built-in assistant", tool_kind: "agent_cli", capabilities: [],
  status: "unavailable", policyAllowed: true,
};

test("Worktree files retry a failed checkout and open an editable session without a model or PTY", async (t) => {
  const sessions: Agent[] = [];
  const creates: unknown[] = [];
  const calls: string[] = [];
  const view = renderWorkspace(t, agentServer(sessions, {
    request(path, body) {
      calls.push(path);
      if (path.includes("/tools?")) return Response.json({ tools: [fileOnlyTool] });
      if (path === "/api/workbench/desks/desk/sessions") {
        creates.push(body);
        if (creates.length === 1) return Response.json({ detail: "Base branch unavailable" }, { status: 409 });
        const session = { ...agent("checkout", "builtin"), title: "Project files" };
        sessions.push(session);
        return Response.json({ session });
      }
      return editorFiles(path);
    },
  }), "/workbench/desk");
  const start = await view.findByRole("button", { name: "Create a worktree and open files" }) as HTMLButtonElement;
  fireEvent.click(start);
  await view.findByText("Base branch unavailable");
  await waitFor(() => assert.equal(start.disabled, false));
  fireEvent.click(start);
  fireEvent.click(await view.findByText("one.ts"));
  const editor = await view.findByLabelText("one.ts") as HTMLTextAreaElement;
  assert.equal(editor.value, "checkout-one.ts");
  assert.equal(editor.readOnly, false);
  assert.equal(view.getByRole("tab", { name: "Files" }).getAttribute("aria-selected"), "true");
  assert.equal(view.queryAllByText("Base branch unavailable").length, 0);
  const expected = { toolId: "builtin", title: "Project files", createWorktree: true, coordinator: false, startPty: false };
  assert.deepEqual(creates, [expected, expected]);
  assert.deepEqual(calls.filter((path) => /\/(prompt|pty|chat|completions)\b/.test(path)), []);
});

test("Worktree files hide the checkout action when policy blocks the built-in tool", async (t) => {
  const view = renderWorkspace(t, agentServer([], {
    request(path) {
      if (path.includes("/tools?")) return Response.json({ tools: [{ ...fileOnlyTool, policyAllowed: false }, tools[0]] });
    },
  }), "/workbench/desk");
  // Wait for a ready tool from the same response before asserting the action is absent.
  await view.findByRole("button", { name: "codex" });
  assert.equal(view.queryAllByRole("button", { name: "Create a worktree and open files" }).length, 0);
});

test("Rail search filters projects, branches and tools, opens the first match and restores disclosure state", async (t) => {
  const sessions = [
    { ...agent("A", "codex"), title: "Prepare migration", worktree_branch: "fix/plans" },
    { ...agent("B", "gemini-cli"), title: "Reconcile invoices", worktree_branch: "patch/payments" },
  ];
  const view = renderWorkspace(t, agentServer(sessions, {
    request(path) {
      if (path.includes("/tools?")) return Response.json({
        tools: tools.map((tool) => tool.tool_id === "gemini-cli" ? { ...tool, name: "Cloud assistant" } : tool),
      });
    },
  }));
  const input = await view.findByRole("searchbox", { name: "Search projects or sessions" }) as HTMLInputElement;
  const search = (value: string) => fireEvent.change(input, { target: { value } });
  const titles = () => view.queryAllByRole("link", { name: /Prepare migration|Reconcile invoices/ });
  const toggle = () => view.getByRole("button", { name: "Toggle sessions in Project" });
  await view.findByRole("button", { name: "Toggle sessions in Project" });
  assert.equal(toggle().getAttribute("aria-expanded"), "false");
  fireEvent.keyDown(window, { key: "k", ctrlKey: true });
  assert.ok(document.activeElement === input);
  search("  PROject ");
  assert.equal(titles().length, 2);
  search("PATCH/pay");
  assert.equal(titles().length, 1);
  assert.match(titles()[0]!.textContent!, /Reconcile invoices/);
  search("cloud assi");
  assert.equal(titles().length, 1);
  const opened: string[] = [];
  titles()[0]!.addEventListener("click", (event) => {
    event.preventDefault();
    opened.push((event.currentTarget as HTMLAnchorElement).getAttribute("href")!);
  });
  fireEvent.keyDown(input, { key: "Enter" });
  assert.deepEqual(opened, ["/workbench/desk?sessionId=B"]);
  assert.equal(input.value, "");
  assert.equal(toggle().getAttribute("aria-expanded"), "false");
  fireEvent.click(toggle());
  search("migrat");
  assert.equal(titles().length, 1);
  search("not in this tree");
  assert.ok(view.getByText("No matching projects or sessions."));
  fireEvent.keyDown(input, { key: "Escape" });
  assert.equal(input.value, "");
  assert.equal(toggle().getAttribute("aria-expanded"), "true");
  assert.equal(titles().length, 2);
});

test("Rail search reveals archived file sessions and respects dialogs and consumed shortcuts", async (t) => {
  const project = { ...desk, title: "Archive", status: "archived", base_branch: "release",
    sessions: [{ ...agent("archiveFiles", "builtin"), title: "Project files" }] };
  const view = renderWorkspace(t, async () => Response.json({
    desks: [project], tools: [], items: [], links: [], bundles: [], diff: { files: [] }, events: [], annotations: [], entries: [],
    session: project.sessions[0],
  }));
  const archived = await view.findByRole("button", { name: /Archived/ });
  const input = view.getByRole("searchbox", { name: "Search projects or sessions" }) as HTMLInputElement;
  archived.focus();
  const consumed = new window.KeyboardEvent("keydown", { key: "k", ctrlKey: true, cancelable: true });
  consumed.preventDefault();
  window.dispatchEvent(consumed);
  assert.ok(document.activeElement === archived);
  const dialog = document.createElement("div");
  dialog.setAttribute("role", "dialog");
  document.body.appendChild(dialog);
  try {
    fireEvent.keyDown(window, { key: "k", metaKey: true });
    assert.ok(document.activeElement === archived);
  } finally {
    dialog.remove();
  }
  fireEvent.keyDown(window, { key: "K", metaKey: true });
  assert.ok(document.activeElement === input);
  fireEvent.change(input, { target: { value: "release" } });
  assert.equal(archived.getAttribute("aria-expanded"), "true");
  const link = view.getByRole("link", { name: /Project files/ });
  assert.ok(link.querySelector('[role="img"][aria-label="Files"]'));
  const target = new URL(link.getAttribute("href")!, window.location.href);
  assert.equal(target.searchParams.get("sessionId"), "archiveFiles");
  assert.equal(target.searchParams.get("view"), "files");
  fireEvent.click(view.getByRole("button", { name: "Clear search" }));
  assert.equal(archived.getAttribute("aria-expanded"), "false");
  assert.equal(view.queryAllByRole("link", { name: /Project files/ }).length, 0);
});

test("reopening a managed file session restores the editor and supports resizable side-by-side review", async (t) => {
  const session = { ...agent("code", "builtin"), title: "Project files" };
  const view = renderWorkspace(t, agentServer([session], {
    request(path) {
      if (path.endsWith("/annotations")) return Response.json({ annotations: [] });
      if (path.includes("/tools?")) return Response.json({ tools: [fileOnlyTool] });
      return editorFiles(path);
    },
  }), "/workbench/desk?sessionId=code");
  fireEvent.click(await view.findByText("one.ts"));
  const editor = await view.findByLabelText("one.ts");
  fireEvent.change(editor, { target: { value: "const value = 42;" } });
  fireEvent.click(view.getByText("Split view"));
  await view.findByText(/Working tree is clean/);
  assert.equal((view.getByLabelText("one.ts") as HTMLTextAreaElement).value, "const value = 42;");
  const divider = view.getByRole("separator", { name: "Resize panes" });
  fireEvent.keyDown(divider, { key: "ArrowRight" });
  assert.equal(divider.getAttribute("aria-valuenow"), "55");
  fireEvent.keyDown(divider, { key: "Home" });
  assert.equal(divider.getAttribute("aria-valuenow"), "30");
  fireEvent.doubleClick(divider);
  assert.equal(divider.getAttribute("aria-valuenow"), "50");
  fireEvent.click(view.getByText("Single pane"));
  fireEvent.click(view.getByRole("tab", { name: /Chat/ }));
  await view.findByPlaceholderText(/Ask this tool a question/);
  fireEvent.keyDown(window, { key: "p", ctrlKey: true });
  const search = await view.findByRole("textbox", { name: "Search files…" });
  await waitFor(() => assert.equal(document.activeElement === search, true));
  assert.equal((view.getByLabelText("one.ts") as HTMLTextAreaElement).value, "const value = 42;");
});

test("opening Diff directly fetches the patch once and updates the badge from that snapshot", async (t) => {
  let calls = 0;
  const view = renderWorkspace(t, agentServer([agent("code", "codex")], {
    request(path) {
      if (path.endsWith("/annotations")) return Response.json({ annotations: [] });
      if (path.endsWith("/diff")) {
        calls++;
        return Response.json({ diff: { files: [
          { path: "demo.ts", status: "modified", additions: 1, deletions: 0, hunks: [] },
        ], total_additions: 1, total_deletions: 0 } });
      }
    },
  }), "/workbench/desk?sessionId=code&view=diff");
  await view.findByRole("tab", { name: /Diff\s*1/ });
  assert.equal(calls, 1);
});

const chatTask = {
  id: "private-work-id", number: 42, title: "Improve onboarding", description: "Read the brief.\nConfirm the scope.",
  status: "in_progress", priority: "high", dueDate: "2027-01-31", labels: [], channelId: "private-channel",
  assignee: { type: "human", id: "private-assignee" }, orgId: "private-org", linkedDeskId: desk.id, updated: null,
  criteria: [{ text: "Check empty state", done: true }, { text: "Confirm first login", done: false }],
};

test("task prompts separate the three intents, quote available evidence and avoid unrelated identifiers", async () => {
  const { buildTaskPrompt, buildFollowUp } = await import("../apps/web/src/components/workbench/task-prompts");
  const prompts = (["plan", "review", "progress"] as const).map((intent) => buildTaskPrompt(chatTask, intent, i18n.t));
  assert.equal(new Set(prompts).size, 3);
  for (const prompt of prompts) {
    assert.match(prompt, /> #42 Improve onboarding/);
    assert.match(prompt, /> In progress · P1 High/);
    assert.match(prompt, /> Read the brief\.\n> Confirm the scope\./);
    assert.match(prompt, /1 of 2 checked/);
    assert.match(prompt, /> - \[x\] Check empty state/);
    assert.match(prompt, /> - \[ \] Confirm first login/);
    assert.doesNotMatch(prompt, /private-/);
  }
  const empty = buildTaskPrompt({ ...chatTask, description: "", criteria: [] }, "review", i18n.t);
  assert.match(empty, /No acceptance criteria recorded/);
  assert.match(empty, /No description provided/);
  const long = "🔎".repeat(35000);
  for (const prompt of [buildTaskPrompt({ ...chatTask, description: long }, "progress", i18n.t), buildFollowUp(long, i18n.t)]) {
    assert.ok(prompt.length < 32000);
    assert.match(prompt, /Long excerpt shortened/);
    assert.doesNotThrow(() => encodeURIComponent(prompt));
  }
});

test("task drafts require an explicit choice and manual send, preserve edits and keep team context out of ordinary prompts", async (t) => {
  const { AgentStructuredView } = await import("../apps/web/src/components/workbench/AgentStructuredView");
  const session = agent("A", "codex");
  const requests: unknown[] = [];
  const original = globalThis.fetch;
  globalThis.fetch = agentServer([session], {
    request(path, body) {
      if (path.includes("/sessions/A?")) return Response.json({
        session, events: [], annotations: [{ id: "private-note", status: "open" }],
      });
      if (path.endsWith("/prompt")) {
        requests.push(body);
        return Response.json({ detail: "Tool unavailable" }, { status: 503 });
      }
    },
  });
  const qc = new QueryClient();
  qc.setQueryData(keys.me, { user: { name: "Owner" }, organizations: [] });
  t.after(() => { cleanup(); qc.clear(); globalThis.fetch = original; });
  function TaskConversation() {
    const current = useWorkbench().desks[0]?.sessions?.[0];
    const [open, setOpen] = React.useState(true);
    return h(React.Fragment, null,
      h("button", { onClick: () => setOpen(!open) }, "Toggle conversation"),
      current && open && h(AgentStructuredView, { session: current, task: chatTask, onRequestHandover() {} }),
    );
  }
  const view = render(h(I18nextProvider, { i18n },
    h(QueryClientProvider, { client: qc },
      h(ApiProvider, { client: {} }, h(WorkbenchProvider, null, h(TaskConversation))),
    ),
  ));
  const input = () => view.getByPlaceholderText(/Ask this tool/) as HTMLTextAreaElement;
  const action = (name: string) => view.getByRole("button", { name }) as HTMLButtonElement;
  await view.findByText("Include 1 open diff annotations");
  assert.equal(input().value, "");
  assert.equal(action("Check criteria").disabled, false);
  fireEvent.change(input(), { target: { value: "my own words" } });
  assert.equal(action("Check criteria").disabled, true);
  fireEvent.click(action("Check criteria"));
  assert.equal(input().value, "my own words");
  fireEvent.change(input(), { target: { value: "" } });
  fireEvent.click(action("Draft update"));
  const edited = input().value + "\nMention QA separately.";
  assert.match(edited, /Draft a short update/);
  assert.match(edited, /Confirm first login/);
  fireEvent.change(input(), { target: { value: edited } });
  fireEvent.click(action("Toggle conversation"));
  fireEvent.click(action("Toggle conversation"));
  assert.equal(input().value, edited);
  assert.deepEqual(requests, []);
  assert.equal(action("Include 1 open diff annotations").getAttribute("aria-pressed"), "false");
  fireEvent.click(action("Send"));
  await view.findByText("Tool unavailable");
  assert.equal(input().value, edited);
  assert.deepEqual(requests, [{ text: edited, annotationIds: [], tainted: true, wait: false }]);
  fireEvent.change(input(), { target: { value: "" } });
  fireEvent.change(input(), { target: { value: "unrelated" } });
  fireEvent.keyDown(input(), { ctrlKey: true, key: "Enter" });
  await view.findByText("Tool unavailable");
  assert.deepEqual(requests[1], { text: "unrelated", annotationIds: [], wait: false });
});

test("copy keeps raw Markdown and follow-up quotes only the selected reply without sending or replacing a draft", async (t) => {
  const session = agent("A", "codex");
  const reply = "**Result**\n\n- First\n- Second\n\n| Input | Output |\n| --- | --- |\n| a | b |";
  const copied: string[] = [];
  const prompts: unknown[] = [];
  const original = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: {
    clipboard: { writeText: async (text: string) => { copied.push(text); } },
  } });
  t.after(() => {
    if (original) Object.defineProperty(globalThis, "navigator", original);
    else Reflect.deleteProperty(globalThis, "navigator");
  });
  const view = renderWorkspace(t, agentServer([session], {
    request(path, body) {
      if (path.includes("/sessions/A?")) return Response.json({
        session, annotations: [],
        events: ["earlier response", reply].map((text, i) => ({
          seq: i + 1, session_id: session.id, event_type: "assistant_text", payload: { text }, tainted: false,
        })),
      });
      if (path.endsWith("/prompt")) {
        prompts.push(body);
        return Response.json({ turnId: "follow-up", state: "running" });
      }
    },
  }));
  await view.findByText("Result");
  assert.equal(view.container.querySelectorAll(".wb-reply li").length, 2);
  assert.equal(view.container.querySelectorAll(".wb-reply th").length, 2);
  fireEvent.click(view.getAllByRole("button", { name: "Copy reply" })[1]!);
  await view.findByText("Reply copied");
  assert.deepEqual(copied, [reply]);
  const follow = view.getAllByRole("button", { name: "Ask a follow-up" })[1] as HTMLButtonElement;
  fireEvent.click(follow);
  const input = view.getByPlaceholderText(/Ask this tool/) as HTMLTextAreaElement;
  assert.equal(window.document.activeElement, input);
  assert.ok(input.selectionEnd > input.selectionStart);
  assert.match(input.value, /> \*\*Result\*\*/);
  assert.doesNotMatch(input.value, /earlier response/);
  const next = "What about the second step?" + input.value.slice(input.selectionEnd);
  fireEvent.change(input, { target: { value: next } });
  assert.equal(follow.disabled, true);
  assert.deepEqual(prompts, []);
  fireEvent.click(view.getByRole("button", { name: "Send" }));
  await waitFor(() => assert.equal(input.value, ""));
  assert.deepEqual(prompts, [{ text: next, annotationIds: [], tainted: true, wait: false }]);
});

test("layout requests keep plugin definitions, examples and app data out of the private chat", async () => {
  const { buildLayoutRequest } = await import("../apps/web/src/components/workbench/RequestLayout");
  const prompt = buildLayoutRequest("Put acceptance first.\nShow review work.", i18n.t);
  assert.equal(prompt, "Design a workbench for me.\nPut acceptance first.\nShow review work.");
  assert.doesNotMatch(prompt, /vorto-workbench|json|panels|scope|version/i);
});

test("layout requests send once on explicit click, keep the chosen agent and open that DM at the accepted message", async (t) => {
  const { RequestLayout, buildLayoutRequest } = await import("../apps/web/src/components/workbench/RequestLayout");
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 }, mutations: { retry: false, gcTime: 0 } } });
  t.after(() => { cleanup(); qc.clear(); });
  const person = { id: "owner", name: "private-name" };
  const org = { id: "team", name: "private-org", role: "owner", permissions: ["talk_to_agents"] };
  const candidates = [
    { id: "first", name: "First", canTalk: true, assistantKind: "main" },
    { id: "selected", name: "Designer", canTalk: true, instructions: "private-instructions", messageMaxLength: 4000 },
    { id: "denied", name: "Denied", canTalk: false },
    { id: "offline", name: "Offline", canTalk: true, hasCredential: false },
    { id: "former", name: "Former", former: "archived" },
    { id: "someone", name: "Personal", assistantKind: "personal", ownerUserId: "another" },
    { id: "codex", name: "Codex", canTalk: true, personalCodex: true },
    { id: "cli", name: "CLI", canTalk: true, harnessId: "opencode" },
    { id: "shared", name: "Shared", canTalk: true, localSubscription: true, planShared: true },
    { id: "computer", name: "Computer", canTalk: true, brain: { kind: "claude_code" } },
  ];
  qc.setQueryData(keys.me, { user: person, organizations: [org] });
  qc.setQueryData(keys.authConfig, { messageMaxLength: 32000 });
  qc.setQueryData(keys.agents(org.id), candidates);
  const targets: unknown[] = [];
  const posts: unknown[] = [];
  const api = {
    agents: { list: async () => candidates },
    dms: { open: async (id: string, target: unknown) => { targets.push([id, target]); return { channelId: "existing" }; } },
    chat: {
      post: async (id: string, channelId: string, input: { body: string }) => {
        posts.push([id, channelId, input.body]);
        if (posts.length === 1) throw new Error("Network unavailable");
        return {
          id: "message-1", channelId, threadId: null, author: { type: "person", id: person.id },
          body: input.body, mentionedAgentIds: [], agentRunId: null, createdAt: "2026-12-01T12:00:00Z",
        };
      },
      messages: async () => [],
    },
  };
  const root = createRootRoute();
  const history = createMemoryHistory({ initialEntries: ["/workbench"] });
  const router = createRouter({ history, routeTree: root.addChildren([
    createRoute({ path: "/workbench", getParentRoute: () => root }),
    createRoute({ path: "/org/$orgId/dm/agent/$agentId", getParentRoute: () => root }),
  ]) });
  const view = render(h(I18nextProvider, { i18n }, h(QueryClientProvider, { client: qc },
    h(ApiProvider, { client: api }, h(RouterContextProvider, { router }, h(RequestLayout, { orgId: org.id }))),
  )));
  const select = view.getByRole("combobox") as HTMLSelectElement;
  assert.deepEqual(Array.from(select.options, (option) => option.value), ["", "first", "selected"]);
  const input = view.getByRole("textbox") as HTMLTextAreaElement;
  const send = view.getByRole("button", { name: "Send to chat" }) as HTMLButtonElement;
  const headerLength = Array.from(buildLayoutRequest("", i18n.t)).length;
  fireEvent.change(select, { target: { value: "first" } });
  fireEvent.change(input, { target: { value: "🎨".repeat(8000 - headerLength) } });
  assert.equal(send.disabled, false);
  fireEvent.change(input, { target: { value: input.value + "x" } });
  assert.equal(send.disabled, true);
  assert.equal((view.getByRole("button", { name: "Copy request" }) as HTMLButtonElement).disabled, true);
  fireEvent.change(select, { target: { value: "selected" } });
  fireEvent.change(input, { target: { value: "a".repeat(4001 - headerLength) } });
  assert.equal(send.disabled, true);
  fireEvent.change(select, { target: { value: "" } });
  const preference = "Put progress above the discussion.";
  fireEvent.change(input, { target: { value: preference } });
  assert.equal(send.disabled, true);
  fireEvent.change(select, { target: { value: "selected" } });
  fireEvent.keyDown(input, { key: "Enter", ctrlKey: true });
  assert.deepEqual(targets, []);
  assert.deepEqual(posts, []);
  assert.equal(send.disabled, false);
  fireEvent.click(send);
  await view.findByRole("alert");
  assert.equal(input.value, preference);
  assert.equal(history.location.pathname, "/workbench");
  await act(async () => { qc.setQueryData(keys.agents(org.id), [...candidates].reverse()); });
  assert.equal(select.value, "selected");
  fireEvent.click(send);
  fireEvent.click(send);
  await waitFor(() => assert.equal(history.location.pathname, "/org/team/dm/agent/selected"));
  assert.equal(new URLSearchParams(history.location.search).get("m"), "message-1");
  const expected = buildLayoutRequest(preference, i18n.t);
  assert.doesNotMatch(expected, /private-/);
  assert.deepEqual(targets, Array(2).fill(["team", { agentId: "selected" }]));
  assert.deepEqual(posts, Array(2).fill(["team", "existing", expected]));
});

test("layout requests recheck a cached main assistant and keep the member's own native assistant available", async (t) => {
  const { RequestLayout } = await import("../apps/web/src/components/workbench/RequestLayout");
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  t.after(() => { cleanup(); qc.clear(); });
  const main = { id: "main", name: "Main", assistantKind: "main", canTalk: true };
  const personal = { id: "personal", name: "Private", assistantKind: "personal", ownerUserId: "me", canTalk: true };
  const org = { id: "team", role: "owner", permissions: ["talk_to_agents"] };
  const me = { user: { id: "me" }, organizations: [org] };
  qc.setQueryData(keys.me, me);
  qc.setQueryData(keys.agents(org.id), [main, personal]);
  qc.setQueryData(keys.authConfig, { messageMaxLength: 20000 });
  let opened = 0;
  const api = {
    agents: { list: async () => [{ ...main, harnessId: "claude_code" }, personal] },
    dms: { open: async () => { opened++; throw new Error("Unexpected DM"); } },
  };
  const router = createRouter({ history: createMemoryHistory(), routeTree: createRootRoute() });
  const view = render(h(I18nextProvider, { i18n }, h(QueryClientProvider, { client: qc },
    h(ApiProvider, { client: api }, h(RouterContextProvider, { router }, h(RequestLayout, { orgId: org.id }))),
  )));
  fireEvent.change(view.getByRole("textbox"), { target: { value: "Review first." } });
  fireEvent.change(view.getByRole("combobox"), { target: { value: "main" } });
  fireEvent.click(view.getByRole("button", { name: "Send to chat" }));
  await view.findByText(/External engines/);
  assert.equal(view.queryByRole("combobox"), null);
  assert.equal(opened, 0);
  await act(async () => { qc.setQueryData(keys.me, { ...me, organizations: [{ ...org, role: "member" }] }); });
  const select = await view.findByRole("combobox") as HTMLSelectElement;
  assert.deepEqual(Array.from(select.options, (option) => option.value), ["", "personal"]);
  await act(async () => { qc.setQueryData(keys.agents(org.id), [{ ...personal, hasCredential: false }]); });
  await view.findByText(/Ask the workspace owner/);
  assert.equal(view.queryByRole("combobox"), null);
  assert.equal((view.getByRole("button", { name: "Send to chat" }) as HTMLButtonElement).disabled, true);
  await act(async () => {
    qc.setQueryData(keys.me, me);
    qc.setQueryData(keys.agents(org.id), [{ ...main, hasCredential: false }]);
  });
  await view.findByRole("button", { name: "Model settings" });
  assert.equal(opened, 0);
});

test("layout requests stay copy-only without DM permission, even with a cached assistant", async (t) => {
  const { RequestLayout, buildLayoutRequest } = await import("../apps/web/src/components/workbench/RequestLayout");
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const original = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  const copied: string[] = [];
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: {
    clipboard: { writeText: async (body: string) => { copied.push(body); } },
  } });
  t.after(() => {
    cleanup();
    qc.clear();
    if (original) Object.defineProperty(globalThis, "navigator", original);
    else Reflect.deleteProperty(globalThis, "navigator");
  });
  qc.setQueryData(keys.me, { user: { id: "viewer" }, organizations: [{ id: "team", role: "member", permissions: [] }] });
  qc.setQueryData(keys.authConfig, { messageMaxLength: 32000 });
  qc.setQueryData(keys.agents("team"), [{ id: "cached", name: "Cached assistant", canTalk: true }]);
  const router = createRouter({ history: createMemoryHistory(), routeTree: createRootRoute() });
  const view = render(h(I18nextProvider, { i18n }, h(QueryClientProvider, { client: qc },
    h(ApiProvider, { client: {} }, h(RouterContextProvider, { router }, h(RequestLayout, { orgId: "team" }))),
  )));
  const preference = "Show criteria first.";
  fireEvent.change(view.getByRole("textbox"), { target: { value: preference } });
  assert.equal(view.queryAllByRole("combobox").length, 0);
  assert.equal((view.getByRole("button", { name: "Send to chat" }) as HTMLButtonElement).disabled, true);
  assert.deepEqual(copied, []);
  fireEvent.click(view.getByRole("button", { name: "Copy request" }));
  await view.findByText("Request copied");
  assert.deepEqual(copied, [buildLayoutRequest(preference, i18n.t)]);
});

test("kanban uses stage and board rank, opens the original issue and drops filtered tasks", async (t) => {
  const { TaskOverview } = await import("../apps/web/src/components/workbench/TaskOverview");
  t.after(cleanup);
  const sample = { assignee: null, priority: "normal", criteria: [], dueDate: null, boardRank: 0 };
  const tasks = [
    { ...sample, id: "a", number: 11, title: "Later", status: "todo", boardRank: 11 },
    { ...sample, id: "b", number: 12, title: "Review", status: "in_review", assignee: { id: "qa", type: "agent" } },
    { ...sample, id: "c", number: 13, title: "First", status: "todo", criteria: [{ done: true }, { done: false }] },
    { ...sample, id: "d", number: 14, title: "Discarded", status: "canceled" },
  ];
  const opened: unknown[] = [];
  const board = (issues: typeof tasks) => h(I18nextProvider, { i18n }, h(TaskOverview, {
    view: "kanban", issues, who: (a) => a?.id ?? "Nobody", onOpen: (issue) => opened.push(issue),
  }));
  const view = render(board(tasks));
  const columns = view.container.querySelectorAll("[data-column]");
  assert.deepEqual(Array.from(columns, c => c.getAttribute("data-column")), ["todo", "in_progress", "in_review", "done", "canceled"]);
  assert.deepEqual(Array.from(columns[0]!.querySelectorAll("strong"), el => el.textContent), ["First", "Later"]);
  assert.deepEqual(tasks.map(item => item.id), ["a", "b", "c", "d"]);
  assert.match(columns[0]!.textContent!, /1\/2/);
  assert.match(columns[2]!.textContent!, /qa/);
  assert.match(columns[4]!.textContent!, /Discarded/);
  assert.equal(opened.length, 0);
  fireEvent.click(view.getByText("First"));
  assert.equal(opened.length, 1);
  assert.equal(opened[0], tasks[2]);
  view.rerender(board([tasks[1]!]));
  assert.equal(view.queryAllByRole("button").length, 1);
  assert.equal(view.queryAllByText("First").length, 0);
});

test("agenda preserves local calendar days, groups equal deadlines and keeps undated tasks last", async (t) => {
  const { TaskOverview } = await import("../apps/web/src/components/workbench/TaskOverview");
  const { ymd } = await import("@vortoone/ui");
  t.after(cleanup);
  const today = ymd(new Date());
  const sample = { assignee: null, priority: "normal", criteria: [], status: "todo" };
  const tasks = [
    { ...sample, id: "a", number: 1, title: "Unscheduled", dueDate: null },
    { ...sample, id: "b", number: 2, title: "Current", dueDate: today },
    { ...sample, id: "c", number: 3, title: "Pending", dueDate: "2000-02-29" },
    { ...sample, id: "d", number: 4, title: "Closed", dueDate: "2000-02-29", status: "done" },
    { ...sample, id: "e", number: 5, title: "Canceled", dueDate: "2000-02-28", status: "canceled" },
    { ...sample, id: "f", number: 6, title: "Unknown day", dueDate: "2001-02-29" },
  ];
  const opened: unknown[] = [];
  const view = render(h(I18nextProvider, { i18n }, h(TaskOverview, {
    view: "agenda", issues: tasks, who: () => "Nobody", onOpen: (issue) => opened.push(issue),
  })));
  const days = view.container.querySelectorAll("[data-day]");
  assert.deepEqual(Array.from(days, group => group.getAttribute("data-day")), ["2000-02-28", "2000-02-29", today, "none"]);
  assert.match(days[1]!.querySelector("time")!.textContent!, /Feb 29/);
  assert.equal(days[1]!.querySelectorAll("button").length, 2);
  assert.match(days[2]!.textContent!, /Today/);
  assert.match(days[3]!.textContent!, /No due date/);
  assert.equal(days[3]!.querySelectorAll("button").length, 2);
  assert.match(view.getByText("Overdue").closest("button")!.textContent!, /Pending/);
  assert.equal(view.queryAllByRole("button").length, tasks.length);
  fireEvent.click(view.getByText("Unscheduled"));
  assert.equal(opened[0], tasks[0]);
});
