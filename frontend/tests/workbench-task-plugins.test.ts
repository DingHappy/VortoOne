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
    surface?: "team" | "personal";
    list?: () => Promise<Issue[]>;
    workbenchAction?: (org: string, id: string, input: unknown) => Promise<Issue>;
    activity?: (orgId: string, id: string) => Promise<unknown[]>;
    get?: (orgId: string, number: number) => Promise<Issue>;
  } = {},
) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity, staleTime: Infinity }, mutations: { gcTime: Infinity } } });
  const org = { id: "team", name: "Group", role: "member", permissions: [] };
  const layout: WorkspaceLayout = {
    version: 1,
    title: "My workspace",
    scope: "team",
    view: "split",
    panels: ["deliverables"],
    ...options.layout,
  };
  const surface = options.surface ?? "personal";
  localStorage.setItem(layoutKey(owner.id, org.id, surface), JSON.stringify(layout));
  qc.setQueryData(keys.me, { user: owner, organizations: [org] });
  qc.setQueryData(keys.authConfig, {});
  const listKey = keys.issueList(org.id, "", "");
  qc.setQueryData(listKey, issues);
  qc.setQueryData(keys.agents(org.id), []);
  qc.setQueryData(keys.formerAgents(org.id), []);
  qc.setQueryData(keys.members(org.id), [{ userId: "me", name: "Alex" }]);
  qc.setQueryData(keys.roles(org.id), { roles: [] });
  qc.setQueryData(keys.channels(org.id), [{ id: "chat", name: "design" }]);
  for (const issue of issues) qc.setQueryData(keys.issueActivity(org.id, issue.id), []);
  const client = {
    issues: {
      get: options.get,
      workbenchAction: options.workbenchAction,
      list: options.list ?? (async () => issues),
      activity: options.activity ?? (async () => []),
    },
  };
  const router = createRouter({ history: createMemoryHistory(), routeTree: createRootRoute() });
  t.after(() => {
    cleanup();
    qc.clear();
    localStorage.clear();
  });
  const workspace = (orgId: string, userId: string, workId?: string) =>
    h(TaskWorkspace, { org: { ...org, id: orgId }, userId, surface, workId });
  const screen = render(
    options.preview ? h(TaskPreview, { org, userId: owner.id, layout }) : workspace(org.id, owner.id, options.workId),
    {
      wrapper: ({ children }) =>
        h(
          I18nextProvider,
          { i18n },
          h(
            QueryClientProvider,
            { client: qc },
            h(ApiProvider, { client }, h(RouterContextProvider, { router }, children)),
          ),
        ),
    },
  );
  return {
    screen,
    changeUser(orgId: string, userId: string, rows: Issue[]) {
      qc.setQueryData(keys.issueList(orgId, "", ""), rows);
      screen.rerender(workspace(orgId, userId));
    },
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

for (const action of ["search", "select"]) {
  test(`following a team link keeps the visible scope on ${action} until the user changes it`, (t) => {
    const assignee = { type: "person", id: "other" } as const;
    const first = task(1, { assignee });
    const second = task(2, { assignee });
    const { screen, changeUser } = setup(t, [first, second, task(3)], { workId: first.id, layout: { scope: "mine" } });
    const rows = () => Array.from(screen.container.querySelectorAll(".task-row strong"), (el) => el.textContent);
    const search = () => screen.getByRole("searchbox");
    assert.deepEqual(rows(), [first.title, second.title, "Task 3"]);
    if (action === "search") {
      fireEvent.change(search(), { target: { value: "#2" } });
      assert.deepEqual(rows(), [second.title]);
    } else fireEvent.click(screen.getByText(second.title));
    assert.equal(screen.container.querySelector(".task-detail h3")?.textContent, second.title);
    if (action === "search") fireEvent.click(screen.getByRole("button", { name: en.workbench.fleet.clear }));
    assert.deepEqual(rows(), [first.title, second.title, "Task 3"]);
    const tabs = screen.container.querySelectorAll(".task-tabs button");
    fireEvent.click(tabs[0]!);
    assert.deepEqual(rows(), ["Task 3"]);
    fireEvent.click(tabs[1]!);
    fireEvent.change(search(), { target: { value: "#2" } });
    changeUser("team", "other", [task(9, { assignee }), task(8)]);
    assert.equal((search() as HTMLInputElement).value, "");
    assert.deepEqual(rows(), ["Task 9"]);
    fireEvent.click(screen.container.querySelectorAll(".task-tabs button")[1]!);
    changeUser("next-team", "other", [task(10, { assignee }), task(11)]);
    assert.deepEqual(rows(), ["Task 10"]);
  });
}

test("team refresh skips the background and reads the latest selection at the original 30-second deadline", async (t) => {
  t.mock.timers.enable({ apis: ["setInterval"] });
  let hidden = true;
  const previous = Object.getOwnPropertyDescriptor(document, "hidden");
  Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
  t.after(() => {
    if (previous) Object.defineProperty(document, "hidden", previous);
    else Reflect.deleteProperty(document, "hidden");
  });
  const reads: string[] = [];
  const { screen } = setup(t, [task(1), task(2)], {
    surface: "team",
    list: async () => {
      reads.push("list");
      return [task(1), task(2), task(3)];
    },
    activity: async (orgId, id) => {
      reads.push(orgId + "/" + id);
      return [];
    },
  });
  await act(async () => {
    t.mock.timers.tick(30_000);
  });
  assert.deepEqual(reads, []);
  hidden = false;
  await act(async () => {
    t.mock.timers.tick(29_000);
  });
  fireEvent.click(screen.getByText("Task 2"));
  assert.deepEqual(reads, []);
  await act(async () => {
    t.mock.timers.tick(1_000);
  });
  await screen.findByText("Task 3");
  assert.deepEqual(reads, ["list", "team/task-2"]);
  screen.unmount();
  await act(async () => {
    t.mock.timers.tick(30_000);
  });
  assert.equal(reads.length, 2);
});

test("saving and clearing a filter from details returns to fresh results without a false access error", async (t) => {
  let calls = 0;
  const high = task(2, { priority: "high" });
  const { screen } = setup(t, [task(1), high], {
    layout: { view: "kanban" },
    list: async () => (++calls === 1 ? [task(1), high, task(3, { priority: "urgent" })] : [task(1), high, task(4)]),
  });
  const toggleFilter = () => {
    fireEvent.click(screen.getByRole("button", { name: en.workbench.board.customize }));
    fireEvent.click(screen.getByRole("button", { name: en.workbench.board.highPriority }));
    fireEvent.click(screen.getByRole("button", { name: en.workbench.board.save }));
  };
  fireEvent.click(screen.getByText("Task 1"));
  toggleFilter();
  await screen.findByText("Task 3");
  assert.equal(screen.queryAllByText(en.workbench.board.unavailable).length, 0);
  assert.equal(screen.queryAllByText("Task 1").length, 0);
  fireEvent.click(screen.getByText("Task 2"));
  toggleFilter();
  await screen.findByText("Task 4");
  assert.equal(screen.queryAllByText("Task 1").length, 1);
  assert.equal(screen.queryAllByText("Task 3").length, 0);
  assert.equal(calls, 2);
});

test("the task management link is named even when its caption is hidden on an empty compact workspace", (t) => {
  const { screen } = setup(t, [], { surface: "team" });
  const caption = screen.container.querySelector<HTMLElement>(".task-controls > a > span")!;
  caption.hidden = true;
  const link = screen.getByRole("link", { name: en.workbench.board.board });
  assert.equal(link.getAttribute("href"), "/org/team/issues");
});

test("blocked tasks show localized reasons without rendering raw detail text", (t) => {
  const reason = "waiting_input";
  const { screen } = setup(
    t,
    [task(8, { blocked: { reason, since: "2026-02-01T00:00:00Z", text: "Private prompt" } }), task(9)],
    { layout: { filters: ["blocked"] } },
  );
  assert.equal(screen.container.querySelectorAll(".task-row").length, 1);
  assert.ok(screen.container.textContent!.includes(en.work.blocked.waiting_input));
  assert.doesNotMatch(screen.container.textContent!, /waiting_input|Private prompt/);
});

test("the team board starts, checks and delivers a task with the host revision and exact criterion text", async (t) => {
  const criterion = { id: "a", text: "Check deliverables", done: false, doneBy: null };
  const pending = task(10, { status: "todo", workbenchActions: ["start"], criteria: [criterion] });
  const active = task(10, { status: "in_progress", updatedAt: "v2", workbenchActions: ["criterion", "submit"], criteria: [criterion] });
  const checked = { ...active, updatedAt: "v3", criteria: [{ ...criterion, done: true, doneBy: owner }] };
  const final = task(10, { updatedAt: "v4", workbenchActions: ["comment"] });
  const sent: unknown[] = [];
  let current = pending;
  const { screen } = setup(t, [pending], {
    layout: { panels: ["criteria"] },
    surface: "team",
    list: async () => [current],
    workbenchAction: async (org, id, input) => {
      assert.equal(org, "team");
      assert.equal(id, pending.id);
      sent.push(input);
      return (current = [active, checked, final][sent.length - 1]!);
    },
  });
  const button = (name: string) => screen.getByRole("button", { name });
  fireEvent.click(button("Start work"));
  fireEvent.click(await screen.findByRole("checkbox", { name: criterion.text }));
  await waitFor(() => assert.ok((screen.getByRole("checkbox") as HTMLInputElement).checked));
  fireEvent.change(screen.getByLabelText("Delivery and feedback", { selector: "textarea" }), { target: { value: "  Delivered  " } });
  fireEvent.click(button("Submit for review"));
  await screen.findByText("Post feedback");
  assert.deepEqual(sent, [
    { action: "start", expectedUpdatedAt: pending.updatedAt },
    { action: "criterion", expectedUpdatedAt: "v2", done: true, text: criterion.text, criterionId: "a" },
    { action: "submit", expectedUpdatedAt: "v3", text: "Delivered" },
  ]);
});

test("a review needs a reason to return and a fresh confirmation after the task changes", async (t) => {
  let current = task(4, { workbenchActions: ["return", "accept", "comment"] });
  const sent: unknown[] = [];
  const { screen, replace } = setup(t, [current], {
    list: async () => [current],
    workbenchAction: async (_, __, input) => {
      sent.push(input);
      return (current = { ...current, status: "done", workbenchActions: [] });
    },
  });
  const button = (name: string) => screen.getByRole("button", { name }) as HTMLButtonElement;
  const note = screen.getByLabelText("Delivery and feedback", { selector: "textarea" });
  assert.ok(button("Return for changes").disabled);
  fireEvent.change(note, { target: { value: "Fix the last item" } });
  assert.ok(!button("Return for changes").disabled);
  await replace([current = { ...current, updatedAt: "v2" }]);
  await screen.findByText("Keep draft for this version");
  assert.ok(button("Return for changes").disabled);
  fireEvent.click(button("Keep draft for this version"));
  assert.equal((note as HTMLTextAreaElement).value, "Fix the last item");
  fireEvent.change(note, { target: { value: "" } });
  fireEvent.click(button("Accept work"));
  assert.ok(button("Confirm and complete"));
  await replace([current = { ...current, updatedAt: "v3" }]);
  await screen.findByText("Accept work");
  fireEvent.click(button("Accept work"));
  assert.equal(sent.length, 0);
  fireEvent.click(button("Confirm and complete"));
  await waitFor(() => assert.deepEqual(sent, [{ action: "accept", expectedUpdatedAt: "v3" }]));
});

test("a proposed layout cannot submit, accept, comment or change acceptance criteria", (t) => {
  const { screen } = setup(t, [task(5, {
    criteria: [{ id: "a", text: "Review me", done: false, doneBy: null }],
    workbenchActions: ["accept", "submit", "comment", "criterion"],
  })], { preview: true, layout: { panels: ["criteria"] } });
  assert.ok(screen.getByText("Review me"));
  assert.equal(screen.container.querySelector(".task-handoff, input[type=checkbox]"), null);
});
