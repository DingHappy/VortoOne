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
Object.assign(globalThis, {
  React, window, document: window.document, self: window, location: window.location, WebSocket: undefined,
  getComputedStyle: window.getComputedStyle.bind(window),
  requestAnimationFrame: window.requestAnimationFrame.bind(window),
  cancelAnimationFrame: window.cancelAnimationFrame.bind(window),
});
for (const name of [
  "Event", "Node", "Element", "HTMLElement", "HTMLInputElement", "HTMLFormElement", "HTMLSelectElement", "CustomEvent",
  "NodeFilter", "DocumentFragment", "MutationObserver", "ResizeObserver",
] as const) Object.assign(globalThis, { [name]: window[name] });
const unregister = register({ tsconfig: fileURLToPath(new URL("../apps/web/tsconfig.json", import.meta.url)) });
after(async () => {
  await unregister();
  await window.happyDOM.close();
});

const { render, cleanup, fireEvent, waitFor } = await import("@testing-library/react");
const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
const { ApiProvider, keys } = await import("@vortoone/client");
const { WorkbenchProvider } = await import("../apps/web/src/components/workbench/WorkbenchProvider");
const { NewDeskDialog } = await import("../apps/web/src/components/workbench/NewDeskDialog");
const i18n = i18next.createInstance();
await i18n.init({ lng: "en", resources: { en: { translation: en } } });

const local = { execution_host: "local_sidecar", kind: "code", repo_root: "/private/alpha" };
const common = { status: "ready", policyAllowed: true };
const agent = { ...common, tool_id: "codex", tool_kind: "agent_cli", name: "Codex" };
const builtin = { ...agent, tool_id: "builtin", name: "VortoOne" };

function setup(t: TestContext, options: { noAgent?: boolean; fail?: boolean; folder?: boolean; member?: boolean } = {}) {
  const original = globalThis.fetch;
  const opened: string[] = [];
  const posts: { path: string; body: Record<string, unknown> }[] = [];
  globalThis.fetch = async (url, init) => {
    const path = String(url);
    if (init?.method === "POST") {
      posts.push({ path, body: JSON.parse(String(init.body)) });
      if (path.endsWith("/sessions") && options.fail) return Response.json({ detail: "Invalid base" }, { status: 400 });
      return Response.json({ desk: { id: "new" }, session: { id: "s" } });
    }
    return Response.json({
      desks: [local, local, { ...local, execution_host: "server_hosted", repo_root: "/server/secret" }],
      tools: [
        { ...common, name: "Browser", tool_id: "browser", tool_kind: "interactive" },
        { ...common, name: "Terminal", tool_id: "terminal", tool_kind: "terminal" },
        { ...agent, tool_id: "missing", status: "cli_missing" },
        { ...agent, tool_id: "blocked", policyAllowed: false },
        { ...builtin, status: options.noAgent ? "unavailable" : "ready" },
        ...(options.noAgent ? [] : [agent]),
      ],
      items: [],
    });
  };
  const qc = new QueryClient();
  qc.setQueryData(keys.me, { organizations: [{ id: "team", role: options.member ? "member" : "owner" }] });
  t.after(() => {
    cleanup();
    qc.clear();
    globalThis.fetch = original;
  });
  const view = render(h(I18nextProvider, { i18n },
    h(QueryClientProvider, { client: qc }, h(ApiProvider, { client: {} },
      h(WorkbenchProvider, null, h(NewDeskDialog, {
        open: true,
        defaultKind: options.folder ? "general" : "code",
        onOpenChange: () => {},
        onCreated: (id: string) => opened.push(id),
      })),
    )),
  ));
  const submit = () => fireEvent.click(view.getByRole("button", { name: "Create desk" }));
  return { view, posts, opened, submit };
}

test("a recent Git repo suggests the desk name and starts an isolated coding tool without coordination", async (t) => {
  const { view, submit, posts, opened } = setup(t);
  const recent = await view.findByRole("button", { name: "/private/alpha" });
  assert.equal(view.queryByRole("button", { name: "/server/secret" }), null);
  submit();
  assert.ok(view.getByText("Enter the path to a local Git repository."));
  assert.equal(posts.length, 0);
  fireEvent.click(recent);
  assert.equal(view.getByLabelText<HTMLInputElement>("Desk name").value, "alpha");
  submit();
  await waitFor(() => assert.deepEqual(opened, ["new"]));
  assert.deepEqual(posts, [
    { path: "/api/workbench/desks", body: { kind: "code", executionHost: "local_sidecar", title: "alpha", workingDir: "/private/alpha", repoRoot: "/private/alpha" } },
    { path: "/api/workbench/desks/new/sessions", body: { toolId: "codex", createWorktree: true, coordinator: false, startPty: false } },
  ]);
});

test("a grant is opt-in, tied to the project, and cleared when choosing a different path", async (t) => {
  const { view, submit, posts, opened } = setup(t);
  fireEvent.click(await view.findByRole("button", { name: "/private/alpha" }));
  fireEvent.click(view.getByText("Advanced options"));
  const grant = view.getByRole("checkbox");
  assert.equal(grant.getAttribute("aria-checked"), "false");
  fireEvent.click(grant);
  assert.equal(grant.getAttribute("aria-checked"), "true");
  fireEvent.change(view.getByLabelText("Repository path"), { target: { value: "/private/beta" } });
  assert.equal(grant.getAttribute("aria-checked"), "false");
  fireEvent.click(grant);
  fireEvent.change(view.getByLabelText("Base branch (optional)"), { target: { value: "main" } });
  submit();
  await waitFor(() => assert.deepEqual(opened, ["new"]));
  assert.equal(posts[0]?.body.title, "beta");
  assert.equal(posts[0]?.body.baseBranch, "main");
  assert.deepEqual(posts[1]?.body, { toolId: "codex", createWorktree: true, coordinator: true, startPty: false });
});

test("switching to hosted drops the local name, path, branch and tool", async (t) => {
  const { view, submit, posts, opened } = setup(t);
  fireEvent.click(await view.findByRole("button", { name: "/private/alpha" }));
  fireEvent.change(view.getByLabelText("Desk name"), { target: { value: "private title" } });
  fireEvent.click(view.getByText("Advanced options"));
  fireEvent.click(view.getByRole("checkbox"));
  fireEvent.change(view.getByLabelText("Base branch (optional)"), { target: { value: "private-branch" } });
  fireEvent.click(view.getByRole("radio", { name: "Hosted" }));
  assert.equal(view.queryByText("alpha"), null);
  submit();
  await waitFor(() => assert.deepEqual(opened, ["new"]));
  assert.deepEqual(posts.map((post) => post.body), [
    { kind: "general", executionHost: "server_hosted", title: "Untitled desk" },
    { toolId: "builtin", createWorktree: false, coordinator: false, startPty: false },
  ]);
});

test("folder mode keeps a custom title and does not fall back to the terminal or browser", async (t) => {
  const { view, submit, posts, opened } = setup(t, { folder: true, noAgent: true });
  const folder = await view.findByLabelText("Folder path (optional)");
  fireEvent.change(folder, { target: { value: "C:\\dev\\beta\\" } });
  assert.equal(view.getByLabelText<HTMLInputElement>("Desk name").value, "beta");
  fireEvent.change(view.getByLabelText("Desk name"), { target: { value: "Custom" } });
  fireEvent.change(folder, { target: { value: "/work/new" } });
  submit();
  await waitFor(() => assert.deepEqual(opened, ["new"]));
  assert.deepEqual(posts.map((post) => post.body), [
    { kind: "general", executionHost: "local_sidecar", title: "Custom", workingDir: "/work/new" },
  ]);
});

test("members without a configured model can only create an empty hosted desk", async (t) => {
  const { view, submit, posts, opened } = setup(t, { member: true, noAgent: true });
  assert.ok(await view.findByText(en.workbench.newDesk.noModel));
  assert.equal(view.queryByRole("radio"), null);
  assert.equal(view.queryByLabelText("Repository path"), null);
  submit();
  await waitFor(() => assert.deepEqual(opened, ["new"]));
  assert.deepEqual(posts.map((post) => post.body), [{ kind: "general", executionHost: "server_hosted", title: "Untitled desk" }]);
});

test("on launch failure the user can inspect the existing desk without creating a duplicate", async (t) => {
  const { view, submit, posts, opened } = setup(t, { fail: true });
  fireEvent.click(await view.findByRole("button", { name: "/private/alpha" }));
  submit();
  assert.ok(await view.findByText("Invalid base"));
  assert.deepEqual(opened, []);
  assert.equal(view.queryByRole("button", { name: "Create desk" }), null);
  fireEvent.click(view.getByRole("button", { name: "Open desk" }));
  assert.deepEqual(opened, ["new"]);
  assert.equal(posts.length, 2);
});
