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
  assert.ok(await view.findByText("Remote"));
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
    fireEvent.click(view.getByText("Session B"), { shiftKey: true });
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
