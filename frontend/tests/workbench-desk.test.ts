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
  React,
  window,
  document: window.document,
  self: window,
  location: window.location,
  Node: window.Node,
  Element: window.Element,
  HTMLElement: window.HTMLElement,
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

const { render, cleanup, fireEvent } = await import("@testing-library/react");
const { createMemoryHistory, createRootRoute, createRouter, RouterContextProvider } =
  await import("@tanstack/react-router");
const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
const { ApiProvider, keys } = await import("@vortoone/client");
const { WorkbenchProvider, useWorkbench } = await import("../apps/web/src/components/workbench/WorkbenchProvider");
const { WorkbenchRail } = await import("../apps/web/src/components/workbench/WorkbenchRail");
const { DeskWorkspace } = await import("../apps/web/src/components/workbench/DeskWorkspace");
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

function renderWorkspace(t: TestContext, fetch: typeof globalThis.fetch) {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = fetch;
  const qc = new QueryClient();
  qc.setQueryData(keys.me, { user: { name: "Owner" }, organizations: [{ id: "team", role: "owner" }] });
  const router = createRouter({
    history: createMemoryHistory({ initialEntries: ["/"] }),
    routeTree: createRootRoute(),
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
        h(ApiProvider, { client: {} }, h(WorkbenchProvider, null, h(RouterContextProvider, { router }, h(Workspace)))),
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
