import assert from "node:assert/strict";
import { after, test, type TestContext } from "node:test";
import { fileURLToPath } from "node:url";
import { Window } from "happy-dom";
import i18next from "i18next";
import React, { createElement as h } from "react";
import { I18nextProvider } from "react-i18next";
import { register } from "tsx/esm/api";
import { en } from "../packages/i18n/src/en.ts";
import zh from "../packages/i18n/src/locales/zh-Hans.json" with { type: "json" };

const window = new Window({ url: "http://localhost:4321/" });
process.env.NODE_ENV = "test";
Object.assign(globalThis, {
  React,
  window,
  self: window,
  document: window.document,
  location: window.location,
  localStorage: window.localStorage,
  HTMLTextAreaElement: window.HTMLTextAreaElement,
  HTMLElement: window.HTMLElement,
  Element: window.Element,
  Node: window.Node,
  HTMLFormElement: window.HTMLFormElement,
  HTMLSelectElement: window.HTMLSelectElement,
  HTMLInputElement: window.HTMLInputElement,
  NodeFilter: window.NodeFilter,
  DocumentFragment: window.DocumentFragment,
  MutationObserver: window.MutationObserver,
  ResizeObserver: window.ResizeObserver,
  CustomEvent: window.CustomEvent,
  requestAnimationFrame: window.requestAnimationFrame.bind(window),
  cancelAnimationFrame: window.cancelAnimationFrame.bind(window),
  getComputedStyle: window.getComputedStyle.bind(window),
  scrollTo: window.scrollTo.bind(window),
});
const unregister = register({ tsconfig: fileURLToPath(new URL("../apps/web/tsconfig.json", import.meta.url)) });
after(async () => {
  await unregister();
  await window.happyDOM.close();
});

const { render, cleanup, fireEvent, waitFor, act } = await import("@testing-library/react");
const { createMemoryHistory, createRootRoute, createRoute, createRouter, RouterProvider, useSearch } =
  await import("@tanstack/react-router");
const { QueryClient, QueryClientProvider } = await import("@tanstack/react-query");
const { ApiProvider } = await import("@vortoone/client");
const { Composer } = await import("@vortoone/ui");
const { useComposerDraft, readComposerDraft } = await import("../apps/web/src/hooks/useComposerDraft");
const { OrgProvider } = await import("../apps/web/src/components/org-context");
const { TaskDiscussionActions, TaskThreadGate, useTaskPanels } =
  await import("../apps/web/src/components/TaskDiscussion");
const { issueSearch } = await import("../apps/web/src/lib/open-param");
const { issueDiscussionDraft, mayDiscussIssue, prepareIssueDiscussion, takeIssueDiscussion } =
  await import("../apps/web/src/lib/issue-discussion");
const i18n = i18next.createInstance();
await i18n.init({ lng: "en", resources: { en: { translation: en } } });

const issue = {
  id: "work-43",
  number: 43,
  title: "Private title",
  description: "Private body",
  criteria: [{ done: true }, { done: false }],
  assignee: { type: "agent", id: "ada" },
};
const scope = { userId: "me", orgId: "org", agentId: "ada" };

function renderTask(
  t: TestContext,
  options: {
    permissions?: string[];
    thread?: string;
    picker?: boolean;
    restrictedAgent?: boolean;
    route?: boolean;
    create?: (orgId: string, issueId: string) => Promise<{ rootId: string }>;
  },
) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const calls: string[] = [];
  const client = {
    issues: {
      conversation: async (orgId: string, issueId: string) => {
        calls.push(`create:${orgId}/${issueId}`);
        return options.create?.(orgId, issueId) ?? { rootId: "new" };
      },
    },
    agents: {
      list: async () => {
        calls.push("agents");
        return [
          { id: "blocked", name: "Blocked", handle: "blocked", canTalk: false },
          { id: "ada", name: "Ada", handle: "ada", canTalk: !options.restrictedAgent, personalCodex: true },
          ...(options.restrictedAgent ? [{ id: "other", name: "Other", handle: "other", canTalk: true }] : []),
        ];
      },
    },
  };
  const org = { id: scope.orgId, role: "member", permissions: options.permissions ?? ["talk_to_agents", "edit_wiki"] };
  const root = createRootRoute();
  const screen = () =>
    options.picker
      ? h(TaskDiscussionActions, {
          issue,
          open: true,
          onOpenChange: () => {},
          onCriteria: () => calls.push("criteria"),
        })
      : h(TaskThreadGate, {
          issue: { ...issue, conversation: options.thread ? { rootId: options.thread } : null },
          onClose: () => calls.push("close"),
          children: (id: string) => h("div", null, `thread:${id}`),
        });
  function Panels() {
    const { show, teamOpen, choosingAgent } = useTaskPanels(issue.number, useSearch({ strict: false }));
    return h(
      React.Fragment,
      null,
      h(TaskDiscussionActions, {
        issue,
        open: choosingAgent,
        onCriteria: () => {},
        onOpenChange: (open) => show(open ? "talk" : undefined),
      }),
      teamOpen && h(TaskThreadGate, { issue, onClose: () => show(), children: (id: string) => id }),
    );
  }
  const router = createRouter({
    history: createMemoryHistory({ initialEntries: [options.route ? "/org/org/issues/43?talk=true" : "/"] }),
    routeTree: root.addChildren([
      createRoute({
        path: "/org/$orgId/issues/$number",
        getParentRoute: () => root,
        component: Panels,
        validateSearch: issueSearch,
      }),
      createRoute({ path: "/", getParentRoute: () => root, component: screen }),
      createRoute({ path: "/workbench", getParentRoute: () => root, component: () => null }),
      createRoute({ path: "/org/$orgId/dm/agent/$agentId", getParentRoute: () => root, component: () => null }),
    ]),
  });
  t.after(() => {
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
          h(OrgProvider, { org, me: { user: { id: scope.userId } } }, h(RouterProvider, { router })),
        ),
      ),
    ),
  );
  return { view, calls, router };
}

test("issue links separate team threads, message notifications, and the private picker", () => {
  assert.deepEqual(issueSearch({ talk: true }), { talk: true });
  assert.deepEqual(issueSearch({ discussion: "true", talk: true }), { discussion: true });
  assert.deepEqual(issueSearch({ m: "msg", talk: true }), { m: "msg" });
  assert.deepEqual(issueSearch({ talk: "false", discussion: 1 }), {});
});

test("switching between links to the same task always closes the previous panel without creating a thread", async (t) => {
  const { view, calls, router } = renderTask(t, { route: true });
  const navigate = (search: ReturnType<typeof issueSearch>) =>
    act(async () => {
      await router.navigate({ to: "/org/$orgId/issues/$number", params: { orgId: "org", number: "43" }, search });
    });
  const labels = en.issues.conversation;
  await view.findByText(labels.prepare);
  await navigate({ discussion: true });
  await view.findByText(labels.create);
  assert.equal(view.queryAllByText(labels.prepare).length, 0);
  fireEvent.click(view.getByRole("button", { name: labels.close }));
  await waitFor(() => assert.equal(router.state.location.searchStr, ""));
  assert.equal(view.queryAllByText(labels.create).length, 0);
  await navigate({ m: "message" });
  await view.findByText(labels.create);
  await navigate({ talk: true });
  await view.findByText(labels.prepare);
  assert.equal(view.queryAllByText(labels.create).length, 0);
  await navigate({});
  assert.equal(view.queryAllByText(labels.prepare).length, 0);
  fireEvent.click(view.getByRole("button", { name: labels.askPrivately }));
  await view.findByText(labels.prepare);
  fireEvent.click(view.getByRole("button", { name: labels.askPrivately }));
  await waitFor(() => assert.equal(router.state.location.searchStr, ""));
  assert.equal(view.queryAllByText(labels.prepare).length, 0);
  assert.deepEqual(calls, ["agents"]);
});

test("an existing team thread opens without creation, even for a reader", async (t) => {
  const { view, calls } = renderTask(t, { thread: "original", permissions: [] });
  await view.findByText("thread:original");
  assert.deepEqual(calls, []);
});

test("an empty thread needs a deliberate click and can be retried", async (t) => {
  let tries = 0;
  const { view, calls } = renderTask(t, {
    create: async () => {
      if (++tries === 1) throw new Error("offline");
      return { rootId: "new" };
    },
  });
  const start = await view.findByRole("button", { name: en.issues.conversation.create });
  assert.deepEqual(calls, []);
  fireEvent.click(start);
  const retry = await view.findByRole("button", { name: en.common.retry });
  assert.deepEqual(calls, ["create:org/work-43"]);
  fireEvent.click(retry);
  await view.findByText("thread:new");
  assert.equal(calls.length, 2);
});

test("a reader cannot start a task conversation", async (t) => {
  const { view, calls } = renderTask(t, { permissions: [] });
  await view.findByText(en.issues.conversation.readOnly);
  assert.equal(view.queryAllByText(en.issues.conversation.create).length, 0);
  assert.deepEqual(calls, []);
});

test("the task picker previews work and hands one private draft to the right account, team and agent", async (t) => {
  const { view, calls, router } = renderTask(t, { picker: true });
  const prepare = await view.findByRole("button", { name: en.issues.conversation.prepare });
  const link = view.getByRole("link", { name: en.issues.conversation.preview });
  const href = new URL(link.getAttribute("href")!, window.location.href);
  assert.equal(href.pathname, "/workbench");
  assert.deepEqual(Object.fromEntries(href.searchParams), { orgId: "org", workId: "work-43" });
  fireEvent.click(view.getByRole("button", { name: "Acceptance criteria 1 of 2" }));
  assert.deepEqual(calls, ["agents", "criteria"]);
  assert.equal(router.state.location.pathname, "/");
  fireEvent.click(prepare);
  await waitFor(() => assert.equal(router.state.location.pathname, "/org/org/dm/agent/ada"));
  const { search, state } = router.state.location;
  assert.equal(search.sessionId, "default");
  assert.equal(JSON.stringify(state).includes(issue.id), false);
  for (const wrong of [{ userId: "other" }, { orgId: "other" }, { agentId: "blocked" }]) {
    assert.equal(takeIssueDiscussion(state.issueDiscussion, { ...scope, ...wrong }), undefined);
  }
  const text = takeIssueDiscussion(state.issueDiscussion, scope);
  assert.match(text!, /task #43 using your current permissions/);
  assert.doesNotMatch(text!, /work-43|Private title|Private body/);
  assert.equal(takeIssueDiscussion(state.issueDiscussion, scope), undefined);
  assert.deepEqual(issueDiscussionDraft({ text: "" }, text!), { text });
  for (const draft of [
    { text: "mine" },
    { text: "", missionReply: { missionId: "m", label: "plan" } },
    {
      text: "",
      workTarget: {
        ...scope,
        issueId: "other",
        number: 1,
        channelId: "channel",
        threadId: "thread",
        messageId: "task",
        status: "in_progress",
        taskId: "task",
      },
    },
  ]) {
    assert.equal(issueDiscussionDraft(draft, text!), draft);
  }
  assert.deepEqual(calls, ["agents", "criteria"]);
});

test("the private picker and DM both respect the same assistant visibility as the sidebar", () => {
  const member = { role: "member", permissions: ["talk_to_agents"] };
  const owner = { ...member, role: "owner" };
  const assistant = { assistantKind: "personal", ownerUserId: "me", canTalk: true };
  assert.equal(mayDiscussIssue(member, "me", assistant), true);
  assert.equal(mayDiscussIssue(member, "other", assistant), false);
  assert.equal(mayDiscussIssue(owner, "me", assistant), false);
  assert.equal(mayDiscussIssue(member, "me", { assistantKind: "main" }), false);
  assert.equal(mayDiscussIssue(member, "me", { channelJoinable: true }), false);
  assert.equal(mayDiscussIssue(owner, "me", { assistantKind: "main" }), true);
  assert.equal(mayDiscussIssue(member, "me", { former: true }), false);
});

test("repeated effects leave one numbered reference in the native Chinese composer and persisted draft", (t) => {
  const text = zh.issues.conversation.prompt.replace("{{number}}", "43");
  assert.match(text, /现有的权限查看任务 #43/);
  assert.doesNotMatch(text, /\{\{|work-43/);
  const key = prepareIssueDiscussion(scope, text);
  let applied = 0;
  function Draft() {
    const [value, onChange, editor] = useComposerDraft(scope.userId, "issue-private-dm");
    React.useEffect(() => {
      const handoff = takeIssueDiscussion(key, scope);
      if (!handoff) return;
      applied++;
      editor.update((current) => issueDiscussionDraft(current, handoff));
    }, [editor]);
    return h(Composer, {
      value,
      onChange,
      label: "Message",
      sendLabel: "Send",
      onSend: () => assert.fail("A task draft must never send itself"),
    });
  }
  t.after(() => {
    cleanup();
    window.localStorage.clear();
  });
  const view = render(h(React.StrictMode, null, h(Draft)));
  assert.equal(applied, 1);
  assert.equal(view.container.querySelectorAll("textarea").length, 1);
  assert.equal(view.getByLabelText("Message").value, text);
  view.unmount();
  assert.equal(readComposerDraft(scope.userId, "issue-private-dm")?.text, text);
});

test("an inaccessible assignee is never silently replaced with another team agent", async (t) => {
  const { view, calls, router } = renderTask(t, { picker: true, restrictedAgent: true });
  const button = await view.findByRole("button", { name: en.issues.conversation.prepare });
  assert.ok(button.hasAttribute("disabled"));
  assert.equal(view.queryAllByText(/Ada/).length, 0);
  fireEvent.click(button);
  assert.equal(router.state.location.pathname, "/");
  assert.deepEqual(calls, ["agents"]);
});

test("a direct picker link cannot bypass team permissions", async (t) => {
  const { view, calls } = renderTask(t, { picker: true, permissions: [] });
  await view.findByText(en.issues.conversation.unavailable);
  assert.equal(view.queryAllByText(en.issues.conversation.prepare).length, 0);
  assert.deepEqual(calls, []);
});
