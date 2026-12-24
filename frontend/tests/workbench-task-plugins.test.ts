import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test, type TestContext } from "node:test";
import { fileURLToPath } from "node:url";
import type { Issue } from "@vortoone/client";
import { Window } from "happy-dom";
import i18next from "i18next";
import React, { createElement as h } from "react";
import { I18nextProvider } from "react-i18next";
import { register } from "tsx/esm/api";
import type { WorkspaceLayout } from "../apps/web/src/components/workbench/layout";
import { en } from "../packages/i18n/src/en.ts";

const window = new Window({ url: "http://localhost:4321/" });
process.env.NODE_ENV = "test";
Object.assign(globalThis, {
  React,
  window,
  document: window.document,
  self: window,
  location: window.location,
  localStorage: window.localStorage,
  getComputedStyle: window.getComputedStyle.bind(window),
  requestAnimationFrame: window.requestAnimationFrame.bind(window),
  cancelAnimationFrame: window.cancelAnimationFrame.bind(window),
  scrollTo: window.scrollTo.bind(window),
});
for (const name of [
  "Event",
  "Node",
  "Element",
  "HTMLElement",
  "HTMLInputElement",
  "HTMLFormElement",
  "HTMLSelectElement",
  "CustomEvent",
  "NodeFilter",
  "DocumentFragment",
  "MutationObserver",
  "ResizeObserver",
] as const)
  Object.assign(globalThis, { [name]: window[name] });

const unregister = register({ tsconfig: fileURLToPath(new URL("../apps/web/tsconfig.json", import.meta.url)) });
after(async () => {
  await unregister();
  await window.happyDOM.close();
});
const { render, cleanup, fireEvent, act, waitFor } = await import("@testing-library/react");
const { createMemoryHistory, createRootRoute, createRouter, RouterContextProvider } =
  await import("@tanstack/react-router");
const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
const { ApiProvider, keys } = await import("@vortoone/client");
const { PANELS, VIEWS, layoutKey } = await import("../apps/web/src/components/workbench/layout");
const { TASK_PANELS } = await import("../apps/web/src/components/workbench/TaskPanels");
const { TASK_VIEWS } = await import("../apps/web/src/components/workbench/TaskViews");
// Node renders the real workspace and router here, without Vite's stylesheet loader.
const css = registerHooks({
  load(url, context, next) {
    if (url.endsWith(".css")) return { format: "module", source: "", shortCircuit: true };
    return next(url, context);
  },
});
const { TaskWorkspace, TaskPreview } = await import("../apps/web/src/components/workbench/TaskWorkspace");
css.deregister();
const i18n = i18next.createInstance();
await i18n.init({ lng: "en", resources: { en: { translation: en } } });

const owner = { type: "person", id: "me" } as const;
function task(number: number, fields: Partial<Issue> = {}): Issue {
  return {
    id: "task-" + number,
    number,
    title: "Task " + number,
    description: "Brief " + number,
    assignee: owner,
    createdBy: owner,
    status: "in_review",
    priority: "normal",
    dueDate: null,
    createdAt: "2025-02-01T01:00:00Z",
    updatedAt: "2025-02-01T01:00:00Z",
    channelId: null,
    source: { type: "manual" },
    boardRank: number,
    columnId: null,
    criteria: [],
    labels: [],
    artifacts: [],
    pullRequests: [],
    githubUrl: null,
    ...fields,
  };
}

function setup(
  t: TestContext,
  issues: Issue[],
  options: {
    layout?: Partial<WorkspaceLayout>;
    workId?: string;
    preview?: boolean;
    get?: (orgId: string, number: number) => Promise<Issue>;
  } = {},
) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0, staleTime: Infinity } } });
  const org = { id: "team", name: "Group", role: "member", permissions: [] };
  const layout: WorkspaceLayout = {
    version: 1,
    title: "My workspace",
    scope: "team",
    view: "split",
    panels: ["deliverables"],
    ...options.layout,
  };
  localStorage.setItem(layoutKey(owner.id, org.id, "personal"), JSON.stringify(layout));
  const listKey = keys.issueList(org.id, "", "");
  qc.setQueryData(listKey, issues);
  qc.setQueryData(keys.agents(org.id), []);
  qc.setQueryData(keys.formerAgents(org.id), []);
  qc.setQueryData(keys.members(org.id), [{ userId: "me", name: "Alex" }]);
  qc.setQueryData(keys.roles(org.id), { roles: [] });
  qc.setQueryData(keys.channels(org.id), [{ id: "chat", name: "design" }]);
  for (const issue of issues) qc.setQueryData(keys.issueActivity(org.id, issue.id), []);
  const client = { issues: { get: options.get, list: async () => issues, activity: async () => [] } };
  const router = createRouter({ history: createMemoryHistory(), routeTree: createRootRoute() });
  t.after(() => {
    cleanup();
    qc.clear();
    localStorage.clear();
  });
  const screen = render(
    h(
      I18nextProvider,
      { i18n },
      h(
        QueryClientProvider,
        { client: qc },
        h(
          ApiProvider,
          { client },
          h(
            RouterContextProvider,
            { router },
            options.preview
              ? h(TaskPreview, { org, userId: owner.id, layout })
              : h(TaskWorkspace, { org, userId: owner.id, surface: "personal", workId: options.workId }),
          ),
        ),
      ),
    ),
  );
  return {
    screen,
    replace: (rows: Issue[]) =>
      act(async () => {
        qc.setQueryData(listKey, rows);
      }),
  };
}

test("every bundled plugin has a renderer and the workspace follows the requested panel order", (t) => {
  assert.deepEqual(Object.keys(TASK_VIEWS).sort(), [...VIEWS].sort());
  assert.deepEqual(Object.keys(TASK_PANELS).sort(), [...PANELS].sort());
  const order = [...PANELS].reverse();
  const { screen } = setup(t, [task(1, { channelId: "chat", criteria: [{ id: "step", text: "QA", done: true }] })], {
    layout: { panels: order },
  });
  const panels = screen.container.querySelectorAll("[data-panel]");
  assert.deepEqual(
    Array.from(panels, (panel) => panel.getAttribute("data-panel")),
    order,
  );
  assert.match(screen.container.querySelector('[data-panel="criteria"]')!.textContent!, /1 \/ 1/);
  assert.equal(screen.getByRole("progressbar").getAttribute("value"), "1");
  assert.match(screen.container.querySelector('[data-panel="brief"]')!.textContent!, /Brief 1.*#design/);
  assert.match(screen.container.querySelector('[data-panel="deliverables"]')!.textContent!, /No deliverables/);
  assert.equal(screen.queryAllByText(en.workbench.board.talk).length, 0);
});

test("deliverables show only authorized children and internal task links, even for an explicitly linked filtered task", async (t) => {
  const parent = task(4, {
    status: "done",
    artifacts: [{ id: "f", title: "Checklist", createdBy: owner }],
    pullRequests: [{ number: 45, openedBy: owner, url: "https://example.org/untrusted" }],
    subIssues: [{ id: "hidden", number: 99, title: "Stale child", assignee: owner, status: "todo" }],
  });
  const other = task(2);
  const child = task(5, { parentIssueId: parent.id, status: "done" });
  const { screen, replace } = setup(t, [other, parent, child], {
    workId: parent.id,
    layout: { filters: ["openOnly"], scope: "review" },
  });
  const panel = screen.container.querySelector('[data-panel="deliverables"]')!;
  assert.match(panel.textContent!, /Checklist.*PR #45.*#5 Task 5/);
  assert.doesNotMatch(panel.outerHTML, /untrusted|Stale child|Task 2/);
  assert.deepEqual(
    Array.from(panel.querySelectorAll("a"), (a) => a.getAttribute("href")),
    ["/org/team/issues/5", "/org/team/issues/4"],
  );
  assert.equal(screen.container.querySelectorAll(".task-row").length, 1);
  assert.match(screen.container.querySelector(".task-applied-filters")!.textContent!, /#4/);
  await replace([other]);
  await waitFor(() => assert.equal(screen.container.querySelectorAll("[data-panel]").length, 0));
  const detail = screen.container.querySelector(".task-detail")!;
  assert.ok(detail.textContent!.includes(en.workbench.board.unavailable));
  assert.doesNotMatch(detail.textContent!, /Task 2|Checklist|Stale child/);
});

for (const view of ["kanban", "agenda"] as const) {
  test(`${view} applies all filters before counts, opens only a selected task and returns to the same view`, async (t) => {
    const inScope = task(7, { dueDate: "2000-02-01", priority: "high" });
    const { screen } = setup(
      t,
      [
        inScope,
        task(1, { dueDate: "2000-02-01" }),
        task(2, { priority: "urgent" }),
        task(3, { dueDate: "2000-02-01", priority: "urgent", status: "done" }),
      ],
      { layout: { view, filters: ["overdue", "highPriority"], panels: ["criteria"] } },
    );
    const badges = screen.container.querySelectorAll(".task-applied-filters span");
    assert.deepEqual(
      Array.from(badges, (s) => s.textContent),
      [en.workbench.board.overdue, en.workbench.board.highPriority],
    );
    assert.deepEqual(
      Array.from(screen.container.querySelectorAll(".task-tabs small"), (el) => el.textContent),
      ["1", "1", "1"],
    );
    assert.equal(screen.container.querySelectorAll(".task-overview-item").length, 1);
    assert.equal(screen.container.querySelectorAll("[data-panel]").length, 0);
    fireEvent.click(screen.getByText(inScope.title));
    assert.equal(screen.container.querySelector(".task-detail h3")?.textContent, inScope.title);
    fireEvent.click(screen.getByRole("button", { name: en.workbench.board.back }));
    assert.equal(screen.container.querySelector(".task-overview")?.getAttribute("data-view"), view);
  });
}

test("message deliverables load only on demand and suppress stale or sensitive detail fields", async (t) => {
  const item = task(6, { channelId: "chat", source: { type: "message", channelId: "chat", messageId: "msg" } });
  const reads: string[] = [];
  const { screen } = setup(t, [item], {
    layout: { view: "agenda" },
    get: async (orgId, number) => {
      reads.push(orgId + "/" + number);
      return {
        ...item,
        id: reads.length === 1 ? "obsolete-task" : item.id,
        channelDispatch: {
          state: "in_review",
          revision: 3,
          result: "Private draft",
          artifact: {
            project: "Private project",
            base: "a",
            head: "b",
            digest: "c",
            files: ["Private file"],
            verified: false,
          },
        },
      };
    },
  });
  assert.deepEqual(reads, []);
  fireEvent.click(screen.getByText(item.title));
  await screen.findByRole("alert");
  assert.doesNotMatch(screen.container.textContent!, /Private|v3/);
  fireEvent.click(screen.getByRole("button", { name: en.workbench.fleet.refresh }));
  await screen.findByText("v3");
  assert.deepEqual(reads, ["team/6", "team/6"]);
  assert.match(screen.container.textContent!, /1 file changed/);
  assert.doesNotMatch(screen.container.innerHTML, /Private|No deliverables/);
});

test("preview uses authorized tasks, keeps the proposal scope and cannot replace an existing layout", async (t) => {
  const { screen } = setup(t, [task(3, { priority: "high" }), task(1)], {
    preview: true,
    layout: { scope: "team", view: "kanban", filters: ["highPriority"], panels: ["activity", "criteria"] },
  });
  const key = layoutKey(owner.id, "team", "personal");
  const original = JSON.stringify({ version: 1, title: "Original", scope: "mine", view: "split", panels: ["brief"] });
  localStorage.setItem(key, original);
  assert.equal(screen.queryByText("Task 1"), null);
  assert.equal(screen.queryByText(en.workbench.board.customize), null);
  assert.equal(screen.queryByText(en.workbench.board.design), null);
  fireEvent.click(screen.getByText("Task 3"));
  assert.deepEqual(
    Array.from(screen.container.querySelectorAll("[data-panel]"), (el) => el.getAttribute("data-panel")),
    ["activity", "criteria"],
  );
  assert.equal(screen.queryByText(en.workbench.board.talk), null);
  assert.equal(localStorage.getItem(key), original);
});
