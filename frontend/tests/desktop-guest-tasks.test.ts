import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test, type TestContext } from "node:test";
import { fileURLToPath } from "node:url";
import { Window } from "happy-dom";
import React, { createElement as h } from "react";
import i18next from "i18next";
import { I18nextProvider } from "react-i18next";
import { register } from "tsx/esm/api";
import { en } from "../packages/i18n/src/en.ts";
import type {
  GuestTaskDetail,
  Workspace,
} from "../apps/web/src/lib/desktop-guest";

const window = new Window({ url: "http://localhost:4321/desktop/join" });
process.env.NODE_ENV = "test";
Object.assign(window, { __vortooneDesktop: { platform: "mac" } });
Object.assign(globalThis, {
  React,
  window,
  document: window.document,
  self: window,
  location: window.location,
  history: window.history,
  getComputedStyle: window.getComputedStyle.bind(window),
  requestAnimationFrame: window.requestAnimationFrame.bind(window),
  cancelAnimationFrame: window.cancelAnimationFrame.bind(window),
});
for (const key of [
  "Node",
  "Element",
  "HTMLElement",
  "HTMLInputElement",
  "HTMLFormElement",
  "HTMLButtonElement",
  "DOMRect",
  "MouseEvent",
  "PointerEvent",
  "HTMLTextAreaElement",
  "HTMLSelectElement",
  "Event",
  "CustomEvent",
  "MutationObserver",
  "ResizeObserver",
  "NodeFilter",
  "DocumentFragment",
] as const)
  Object.assign(globalThis, { [key]: window[key] });

const unregister = register({
  tsconfig: fileURLToPath(
    new URL("../apps/web/tsconfig.json", import.meta.url),
  ),
});
after(async () => {
  await unregister();
  await window.happyDOM.close();
});
const { render, cleanup, fireEvent, act, waitFor } =
  await import("@testing-library/react");
const css = registerHooks({
  load(url, context, next) {
    if (url.endsWith(".css"))
      return { format: "module", source: "", shortCircuit: true };
    if (url.endsWith("?url&no-inline"))
      return {
        format: "module",
        source: "export default ''",
        shortCircuit: true,
      };
    return next(url, context);
  },
});
const { DesktopJoinPage } =
  await import("../apps/web/src/pages/DesktopJoinPage");
const { NewIssueDialog, canCreateTask } =
  await import("../apps/web/src/pages/NewIssueDialog");
const { useRelayAccess } =
  await import("../apps/web/src/components/devices/OfficialRelay");
const { OrgProvider } = await import("../apps/web/src/components/org-context");
const { QueryClient, QueryClientProvider } =
  await import("@tanstack/react-query");
const {
  createRootRoute,
  createRouter,
  createMemoryHistory,
  RouterContextProvider,
} = await import("@tanstack/react-router");
const { ApiProvider, keys, useMembers } = await import("@vortoone/client");
css.deregister();
const i18n = i18next.createInstance();
await i18n.init({ lng: "en", resources: { en: { translation: en } } });
const owner = { id: "owner", type: "person", name: "Florence" } as const;
const me = { id: "member", type: "person", name: "Hazel" } as const;
function detail(id = "report", title = "Quarterly report"): GuestTaskDetail {
  return {
    viewerId: me.id,
    task: {
      id,
      title,
      number: 54,
      status: "todo",
      priority: "normal",
      dueDate: "2028-10-22",
      createdBy: me,
      assignedBy: owner,
      assignee: me,
      description: "Write the summary",
      actions: ["start", "comment", "criterion"],
      createdAt: "2028-10-20T01:01:00.000Z",
      updatedAt: "2028-10-20T01:01:00.000Z",
      criteria: [
        { id: "first", text: "Complete budget", done: false },
        { id: "private", text: "Private", done: false, hidden: true },
      ],
    },
    comments: [
      {
        id: "note",
        author: owner,
        text: "Check totals",
        createdAt: "2028-10-20T01:01:00.000Z",
      },
    ],
  };
}

function workspace(route: string): Workspace {
  return {
    route,
    name: route,
    generation: "first",
    state: "direct",
    paired: true,
    tasks: true,
    dm: false,
    delta: false,
    receipts: false,
    code: "",
    pending: 0,
    outboxVersion: 0,
    storageError: false,
  };
}

type Request = Record<string, string>;
function setup(
  ctx: TestContext,
  handle: (route: string, request: Request) => unknown,
  workspaces: Workspace[] = [workspace("alpha")],
) {
  const original = globalThis.fetch;
  const requests: Request[] = [];
  const unexpected: unknown[] = [];
  let active = workspaces[0]!.route;
  let version = 0;
  const snapshot = () => ({ active, workspaces, version: String(++version) });
  let release: (() => void) | undefined;
  globalThis.fetch = async (url, init) => {
    if (url !== "/api/app/desktop/guest") {
      unexpected.push(url);
      throw Error("No external requests");
    }
    const payload = JSON.parse(String(init?.body));
    if (payload.action === "watch") {
      await new Promise<void>((resolve) => {
        release = resolve;
        init?.signal?.addEventListener("abort", () => resolve(), {
          once: true,
        });
      });
      return Response.json(snapshot());
    }
    if (payload.action === "open") active = payload.route;
    if (payload.action === "open" || payload.action === "list")
      return Response.json(snapshot());
    if (payload.action === "outbox")
      return Response.json({
        version: 0,
        items: [],
        channels: [],
        members: {},
      });
    if (payload.action === "request") {
      const request = payload.request;
      requests.push(request);
      if (request.op === "channels")
        return Response.json({
          result: { channels: [{ id: "room", name: "Everyone" }] },
        });
      if (request.op === "messages")
        return Response.json({ result: { messages: [], more: false } });
      const value = await handle(payload.route, request);
      if (!value) unexpected.push(payload);
      if (typeof value === "string") return Response.json({ problem: value });
      return Response.json({ result: value });
    }
    unexpected.push(payload);
    return Response.json({ problem: "forbidden" });
  };
  ctx.after(() => {
    cleanup();
    globalThis.fetch = original;
    assert.deepEqual(unexpected, []);
  });
  const view = render(h(I18nextProvider, { i18n }, h(DesktopJoinPage)));
  return {
    ...view,
    requests,
    writes: () => requests.filter((r) => r.op === "task_action"),
    update: async (change: Partial<Workspace>) => {
      Object.assign(workspaces[0]!, change);
      await act(async () => {
        release!();
      });
    },
  };
}

test("paired desktop starts, checks criteria, discusses and submits a task using host revisions", async (ctx) => {
  const data = detail();
  const view = setup(ctx, (_, request) => {
    if (request.op === "tasks") return { tasks: [data.task], viewerId: me.id };
    if (request.op === "task_action") {
      switch (request.action) {
        case "start":
          data.task.status = "in_progress";
          data.task.actions = ["criterion", "submit", "comment"];
          break;
        case "criterion":
          data.task.criteria[0]!.done = true;
          break;
        case "comment":
          data.comments.push({
            id: "added",
            author: me,
            text: request.text!,
            createdAt: data.task.updatedAt,
          });
          break;
        case "submit":
          data.task.status = "in_review";
          data.task.actions = ["comment"];
          break;
      }
      data.task.updatedAt = new Date(
        Date.parse(data.task.updatedAt) + 1000,
      ).toISOString();
    }
    return data;
  });
  assert.ok(await view.findByText("Write the summary"));
  assert.ok(view.getByText("Check totals"));
  assert.ok(view.getByText("Florence", { selector: ".task-facts b" }));
  assert.ok(view.getByText("2028-10-22", { selector: "b" }));
  assert.ok((view.getByLabelText("Private") as HTMLInputElement).disabled);
  assert.deepEqual(
    view.requests.map((r) => r.op),
    ["tasks", "task_detail"],
  );
  const timestamp = data.task.updatedAt;
  fireEvent.click(view.getByText("Start work"));
  await view.findByText("Submit for review");
  assert.deepEqual(view.writes()[0], {
    op: "task_action",
    action: "start",
    taskId: "report",
    expectedUpdatedAt: timestamp,
  });
  const second = data.task.updatedAt;
  fireEvent.click(view.getByLabelText("Complete budget"));
  await waitFor(() =>
    assert.ok(
      (view.getByLabelText("Complete budget") as HTMLInputElement).checked,
    ),
  );
  assert.deepEqual(view.writes()[1], {
    op: "task_action",
    action: "criterion",
    taskId: "report",
    expectedUpdatedAt: second,
    criterionId: "first",
    text: "Complete budget",
    done: "1",
  });
  fireEvent.change(view.getByLabelText("Team feedback"), {
    target: { value: "Budget ready" },
  });
  fireEvent.click(view.getByText("Post feedback"));
  await view.findByText("Budget ready", { selector: "p" });
  fireEvent.click(view.getByText("Submit for review"));
  fireEvent.change(view.getByLabelText("Delivery note (optional)"), {
    target: { value: "Ready to review" },
  });
  fireEvent.click(view.getByText("Confirm · Submit for review"));
  await waitFor(() => assert.equal(view.writes().length, 4));
  assert.equal(view.writes()[3]!.text, "Ready to review");
  assert.equal(view.writes()[3]!.action, "submit");
  await waitFor(() =>
    assert.equal(view.queryAllByText("Submit for review").length, 0),
  );
});

test("desktop review requires a return reason, avoids replay after a lost response, refreshes to the host state", async (ctx) => {
  const data = detail();
  data.task.status = "in_review";
  data.task.actions = ["return", "accept"];
  const view = setup(ctx, (_, r) => {
    if (r.op === "tasks")
      return { tasks: r.scope === "mine" ? [] : [data.task], viewerId: me.id };
    if (r.op === "task_action") {
      data.task.actions = [];
      data.task.status = "in_progress";
      data.task.updatedAt = "2028-10-20T01:05:00.000Z";
      return "unavailable";
    }
    return data;
  });
  await view.findByText("No tasks assigned to you yet.");
  fireEvent.click(view.getByText("Team tasks"));
  fireEvent.click(await view.findByText("Accept work"));
  assert.equal(view.writes().length, 0);
  fireEvent.click(view.getByText("Cancel"));
  fireEvent.click(view.getByText("Return for changes"));
  const confirm = view.getByText(
    "Confirm · Return for changes",
  ) as HTMLButtonElement;
  assert.ok(confirm.disabled);
  fireEvent.change(view.getByRole("textbox"), {
    target: { value: "Fix totals" },
  });
  fireEvent.click(confirm);
  await view.findByText(/Update unconfirmed/);
  await waitFor(() => assert.equal(view.queryAllByRole("textbox").length, 0));
  assert.equal(view.writes().length, 1);
  assert.equal(view.writes()[0]?.text, "Fix totals");
  assert.equal(view.writes()[0]?.action, "return");
  assert.ok(
    (view.getByLabelText("Complete budget") as HTMLInputElement).disabled,
  );
});

test("chat drafts survive task visits, reconnect refreshes permissions without sending hidden receipts", async (ctx) => {
  const data = detail();
  const view = setup(ctx, (_, r) => {
    if (r.op === "tasks") return { tasks: [data.task], viewerId: me.id };
    if (r.op === "task_detail") return data;
  });
  const input = await view.findByLabelText("Team feedback");
  fireEvent.change(input, { target: { value: "Feedback draft" } });
  fireEvent.click(view.getByText("Messages"));
  await view.findByRole("heading", { name: "# Everyone" });
  fireEvent.change(view.getByLabelText("Message"), {
    target: { value: "Chat draft" },
  });
  fireEvent.click(view.getByText("Team workspace"));
  assert.equal(
    ((await view.findByLabelText("Team feedback")) as HTMLTextAreaElement)
      .value,
    "Feedback draft",
  );
  await view.update({ state: "offline", tasks: false, generation: "" });
  await view.findByText(/Reconnect to view/);
  assert.equal(view.queryAllByText("Start work").length, 0);
  assert.equal(view.queryAllByText("Write the summary").length, 0);
  data.task.actions = ["comment"];
  await view.update({ state: "relay", tasks: true, generation: "next" });
  assert.equal(
    ((await view.findByLabelText("Team feedback")) as HTMLTextAreaElement)
      .value,
    "Feedback draft",
  );
  assert.equal(view.queryAllByText("Start work").length, 0);
  assert.equal(view.writes().length, 0);
  fireEvent.click(view.getByText("Messages"));
  await view.findByRole("heading", { name: "# Everyone" });
  assert.equal(
    (view.getByLabelText("Message") as HTMLTextAreaElement).value,
    "Chat draft",
  );
});

test("old hosts remain on chat, no unsupported task operations", async (ctx) => {
  const view = setup(ctx, () => undefined, [
    { ...workspace("old"), tasks: undefined },
  ]);
  await view.findByRole("heading", { name: "# Everyone" });
  assert.equal(view.queryAllByText("Team workspace").length, 0);
  assert.ok(view.requests.every((r) => !r.op?.startsWith("task")));
});

test("a late detail from the previous host cannot populate another host with the same task ID", async (ctx) => {
  const pending = Promise.withResolvers<GuestTaskDetail>();
  const view = setup(
    ctx,
    (route, r) => {
      if (r.op === "tasks")
        return {
          tasks: [detail("same", route + " report").task],
          viewerId: me.id,
        };
      if (r.op === "task_detail")
        return route === "alpha"
          ? pending.promise
          : detail("same", route + " report");
    },
    [workspace("alpha"), workspace("beta")],
  );
  await waitFor(() =>
    assert.ok(view.requests.some((r) => r.op === "task_detail")),
  );
  fireEvent.change(view.getByLabelText("Switch workspace"), {
    target: { value: "beta" },
  });
  await view.findByRole("heading", { name: "beta report" });
  await act(async () => {
    pending.resolve(detail("same", "alpha report"));
  });
  assert.equal(view.queryAllByText(/alpha report/).length, 0);
  assert.ok(view.getByRole("heading", { name: "beta report" }));
  assert.equal(view.writes().length, 0);
});

test("paging, task-specific drafts and a host refusing discussion while allowing a submission", async (ctx) => {
  const first = detail();
  const second = detail("second", "Older task");
  second.task.actions = ["submit"];
  second.task.status = "in_progress";
  second.task.number = 53;
  const view = setup(ctx, (_, r) => {
    if (r.op === "tasks")
      return r.before
        ? { viewerId: me.id, tasks: [second.task] }
        : { viewerId: me.id, tasks: [first.task], before: "54" };
    if (r.op === "task_action") {
      second.task.actions = [];
      second.task.updatedAt = "2028-10-20T01:04:00.000Z";
    }
    return r.taskId === "second" ? second : first;
  });
  fireEvent.change(await view.findByLabelText("Team feedback"), {
    target: { value: "Only for task one" },
  });
  fireEvent.click(view.getByText("Load more tasks"));
  fireEvent.click(await view.findByText("#53 Older task"));
  fireEvent.click(await view.findByText("Submit for review"));
  assert.equal(view.queryAllByRole("textbox").length, 0);
  fireEvent.click(view.getByText("Confirm · Submit for review"));
  await view.findByText("Synced with the team.");
  assert.equal(view.writes()[0]?.taskId, "second");
  assert.equal(view.writes()[0]?.text, undefined);
  fireEvent.click(view.getByText("#54 Quarterly report"));
  assert.equal(
    ((await view.findByLabelText("Team feedback")) as HTMLTextAreaElement)
      .value,
    "Only for task one",
  );
});

test("first pairing opens the task board, manual refresh and reopening DesktopJoinPage fetch the current host", async (ctx) => {
  const data = detail();
  const view = setup(
    ctx,
    (_, r) =>
      r.op === "tasks" ? { tasks: [data.task], viewerId: me.id } : data,
    [
      {
        ...workspace("alpha"),
        paired: false,
        tasks: false,
        state: "connecting",
        generation: "",
      },
    ],
  );
  await view.findByText("Connecting to the workspace…");
  assert.equal(view.requests.length, 0);
  await view.update({
    state: "direct",
    paired: true,
    tasks: true,
    generation: "first",
  });
  await view.findByRole("heading", { name: "Quarterly report" });
  assert.equal(
    view
      .getByRole("button", { name: "Team workspace" })
      .getAttribute("aria-pressed"),
    "true",
  );
  assert.equal(
    view.getByRole("button", { name: "My tasks" }).getAttribute("aria-pressed"),
    "true",
  );
  data.task.title = "New assignment";
  data.task.updatedAt = "2028-10-20T01:07:00.000Z";
  fireEvent.click(view.getByRole("button", { name: "Refresh tasks" }));
  await view.findByRole("heading", { name: "New assignment" });
  assert.equal(view.requests.filter((r) => r.op === "tasks").length, 2);
  data.task.title = "Latest assignment";
  view.rerender(
    h(I18nextProvider, { i18n }, h(DesktopJoinPage, { key: "reload" })),
  );
  await view.findByRole("heading", { name: "Latest assignment" });
  assert.equal(view.requests.filter((r) => r.op === "tasks").length, 3);
  assert.equal(view.writes().length, 0);
});

test("approval is explicit, one in-flight operation is allowed and inaccessible data disappears", async (ctx) => {
  const data = detail();
  data.task.status = "in_review";
  data.task.actions = ["accept"];
  const delivered = Promise.withResolvers<GuestTaskDetail>();
  let access = true;
  const view = setup(ctx, (_, r) => {
    if (!access) return "forbidden";
    if (r.op === "tasks") return { tasks: [data.task], viewerId: me.id };
    if (r.op === "task_action") return delivered.promise;
    return data;
  });
  fireEvent.click(await view.findByText("Accept work"));
  const confirm = view.getByText("Confirm · Accept work");
  assert.equal(view.writes().length, 0);
  fireEvent.click(confirm);
  fireEvent.click(confirm);
  await waitFor(() => assert.equal(view.writes().length, 1));
  assert.equal(view.writes()[0]?.action, "accept");
  data.task.actions = [];
  data.task.status = "done";
  data.task.updatedAt = "2028-10-20T01:10:00.000Z";
  await act(async () => {
    delivered.resolve(data);
  });
  await view.findByText("Synced with the team.");
  access = false;
  fireEvent.click(view.getByRole("button", { name: "Refresh tasks" }));
  await view.findByText(/Cannot load tasks/);
  assert.equal(view.queryAllByText("Write the summary").length, 0);
  assert.equal(view.queryAllByText("Check totals").length, 0);
  assert.equal(view.writes().length, 1);
});

const org = { id: "host", role: "owner" as const, name: "Main" };
const invitee = {
  userId: "member-234",
  name: "Terry",
  email: "terry@example.test",
  role: "member",
};
const hostMe = { user: owner, organizations: [org] };

function renderHost(
  ctx: TestContext,
  children: React.ReactNode,
  client: object,
) {
  const qc = new QueryClient({
    defaultOptions: {
      queries: { gcTime: Infinity, retry: false, staleTime: Infinity },
      mutations: { gcTime: 0 },
    },
  });
  qc.setQueryData(keys.members(org.id), [
    { userId: owner.id, name: owner.name, role: "owner" },
  ]);
  qc.setQueryData(keys.me, hostMe);
  qc.setQueryData(keys.roles(org.id), { roles: [] });
  qc.setQueryData(keys.agents(org.id), []);
  qc.setQueryData(keys.formerAgents(org.id), []);
  qc.setQueryData(keys.issueProjects(org.id), { projects: [] });
  qc.setQueryData(keys.authConfig, {});
  const router = createRouter({
    routeTree: createRootRoute(),
    history: createMemoryHistory({ initialEntries: ["/"] }),
  });
  ctx.after(() => {
    cleanup();
    qc.clear();
  });
  const view = render(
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
            OrgProvider,
            { org, me: hostMe },
            h(RouterContextProvider, { router }, children),
          ),
        ),
      ),
    ),
  );
  return { ...view, qc };
}

test("pairing status invalidates the active host directory even for an instant invitation", async (ctx) => {
  const initial = {
    enabled: true,
    status: "online" as const,
    devices: [],
    pending: [],
    channelIds: ["chat"],
    channels: [{ id: "chat", name: "Chat" }],
    inviteExpiresAt: 0,
    loginUrl: "",
    linkCode: "",
    error: "",
  };
  function Relay() {
    const { state } = useRelayAccess(async () => initial);
    const members = useMembers(org.id);
    return h(
      "span",
      null,
      state ? members.data?.map((m) => m.name).join(", ") : "Loading",
    );
  }
  let reads = 0;
  const view = renderHost(ctx, h(Relay), {
    orgs: {
      members: async () => {
        reads++;
        return [invitee];
      },
    },
  });
  await view.findByText(owner.name);
  const key = [...keys.org(org.id), "official-relay", owner.id];
  const devices = [
    { id: "new-device", name: "Desktop", kind: "member", email: invitee.email },
  ];
  act(() => {
    view.qc.setQueryData(key, { ...initial, devices });
  });
  await view.findByText(invitee.name);
  await act(async () => {
    view.qc.setQueryData(key, { ...initial, devices, inviteExpiresAt: 123 });
  });
  assert.equal(reads, 1);
});

test("opening a task after the invitation closes refreshes the picker and assigns the registered member ID", async (ctx) => {
  const saved: unknown[] = [];
  const view = renderHost(
    ctx,
    h(NewIssueDialog, {
      open: true,
      columns: [],
      columnId: null,
      onClose() {},
    }),
    {
      orgs: { members: async () => [invitee] },
      issues: {
        create: async (_org: string, input: unknown) => {
          saved.push(input);
          return { id: "task", number: 5 };
        },
      },
    },
  );
  fireEvent.keyDown(await view.findByLabelText(en.issues.form.assignee), {
    key: "ArrowDown",
  });
  fireEvent.click(await view.findByText(invitee.name));
  assert.equal(view.queryAllByText(invitee.email).length, 0);
  fireEvent.change(view.getByLabelText(en.issues.form.title), {
    target: { value: "Quarterly report" },
  });
  fireEvent.click(view.getByText(en.issues.form.create));
  await waitFor(() => assert.equal(saved.length, 1));
  assert.deepEqual((saved[0] as { assignee: unknown }).assignee, {
    type: "person",
    id: invitee.userId,
  });
});

test("new tasks use board editing permission independently of posting in chat", () => {
  assert.ok(canCreateTask(org));
  assert.equal(
    canCreateTask({ ...org, role: "member", permissions: ["post"] }),
    false,
  );
  assert.ok(
    canCreateTask({ ...org, role: "member", permissions: ["edit_wiki"] }),
  );
});
