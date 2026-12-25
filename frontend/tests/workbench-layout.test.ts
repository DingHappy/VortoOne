import assert from "node:assert/strict";
import { test } from "node:test";
import type { Issue, IssueActivity } from "@vortoone/client";
import { issueEventText } from "@vortoone/client/lib/issues";
import { createInstance } from "i18next";
import {
  assignment,
  layoutKey,
  openAssignments,
  parseLayout,
  PRESETS,
  SCOPES,
  taskMatches,
  VIEWS,
} from "../apps/web/src/components/workbench/layout";
import { saveLayout } from "../apps/web/src/components/workbench/use-layout";

const proposal = { version: 1, title: "交付验收", scope: "review", panels: ["criteria", "brief"] };
const parse = (fields: object) => parseLayout(JSON.stringify({ ...proposal, ...fields }));

test("workbench accepts only named views, scopes and ordered built-in panels", () => {
  assert.deepEqual(parse({}), proposal);
  for (const scope of SCOPES)
    for (const view of VIEWS) {
      const spec = { ...proposal, scope, view, panels: PRESETS[scope] };
      assert.deepEqual(parse(spec), spec);
    }
  for (const bad of [
    { version: 2 },
    { orgId: "elsewhere" },
    { tool: "send" },
    { url: "https://example.org" },
    { scope: "admin" },
    { scope: ["mine"] },
    { panels: ["brief", "brief"] },
    { panels: [] },
    { panels: ["conversation", "shell"] },
    { panels: [{ id: "activity" }] },
    { title: " " },
    { title: "a".repeat(33) },
    { title: "abc\u202edef" },
    { view: "other" },
    { view: null },
  ])
    assert.equal(parse(bad), null);
  for (const raw of [
    null,
    "",
    "null",
    "[]",
    "{",
    " ".repeat(2050) + JSON.stringify(proposal),
    JSON.stringify(proposal).replace("{", '{"__proto__":{},'),
  ])
    assert.equal(parseLayout(raw), null);
});

test("workbench separates the signed-in person, team and view, and never stores a rejected layout", (t) => {
  const key = layoutKey("u", "org", "team");
  assert.equal(
    new Set([
      key,
      layoutKey("u", "org", "personal"),
      layoutKey("u2", "org", "team"),
      layoutKey("u", "org2", "team"),
      layoutKey("one.two", "three", "team"),
      layoutKey("one", "two.three", "team"),
    ]).size,
    6,
  );
  const store = new Map();
  const events = new EventTarget();
  let updates = 0;
  events.addEventListener("vortoone:workbench-layout", () => updates++);
  const previous = ["localStorage", "window"].map((k) => [k, Object.getOwnPropertyDescriptor(globalThis, k)] as const);
  t.after(() => {
    for (const [k, d] of previous) {
      if (d) Object.defineProperty(globalThis, k, d);
      else Reflect.deleteProperty(globalThis, k);
    }
  });
  Object.defineProperty(globalThis, "window", { configurable: true, value: events });
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      getItem: (k) => store.get(k) ?? null,
      setItem: (k, v) => store.set(k, v),
      removeItem: (k) => store.delete(k),
    },
  });
  const layout = parse({})!;
  assert.equal(store.size, 0);
  assert.ok(saveLayout(key, layout));
  assert.equal(saveLayout(key, { ...layout, panels: [] }), false);
  assert.deepEqual(parseLayout(store.get(key)), layout);
  assert.equal(updates, 1);
  assert.ok(saveLayout(key, null));
  assert.equal(store.size, 0);
  assert.equal(updates, 2);
});

const issue = {
  status: "in_review",
  assignee: { type: "person", id: "me" },
  createdBy: { type: "person", id: "owner" },
  createdAt: "2026-12-22T00:00:00Z",
} as Issue;

test("visible tasks and review tasks are independent from being assigned to the signed-in person", () => {
  assert.equal(taskMatches(issue, "mine", "me"), true);
  assert.equal(taskMatches(issue, "team", "someone"), true);
  assert.equal(taskMatches(issue, "review", "someone"), true);
  assert.equal(taskMatches({ ...issue, status: "done" }, "review", "me"), false);
  assert.equal(taskMatches(issue, "mine", "someone"), false);
  assert.equal(taskMatches({ ...issue, assignee: null }, "mine", "me"), false);
  assert.equal(taskMatches({ ...issue, assignee: { type: "agent", id: "me" } }, "mine", "me"), false);
});

test("home counts unfinished assignments to this person only, including reviews", () => {
  assert.equal(openAssignments([
    issue, { ...issue, status: "todo" }, { ...issue, status: "in_progress" },
    { ...issue, status: "done" }, { ...issue, status: "canceled" }, { ...issue, assignee: null },
    { ...issue, assignee: { type: "agent", id: "me" } },
    { ...issue, assignee: { type: "person", id: "someone" } },
  ], "me"), 3);
});

test("assignment attribution uses the latest matching change, never a previous owner", () => {
  const change = {
    event: "assigned",
    textParams: issue.assignee,
    author: { type: "person", id: "lead" },
    createdAt: "2026-12-23T09:00:00Z",
  } as IssueActivity;
  assert.equal(assignment(issue, [])?.author.id, "owner");
  assert.equal(assignment({ ...issue, assignee: null }, [change]), null);
  assert.equal(
    assignment(issue, [change, { ...change, createdAt: issue.createdAt, event: "unassigned" }])?.author.id,
    "lead",
  );
  assert.equal(assignment(issue, [{ ...change, textParams: { id: "someone", type: "person" } }]), null);
});

test("activities translate current board transitions and older status fields", async () => {
  const i18n = createInstance();
  await i18n.init({
    lng: "zh",
    resources: {
      zh: {
        translation: {
          issues: {
            status: { in_review: "审核中" },
            event: { status_changed: "将状态改为{{status}}" },
          },
        },
      },
    },
  });
  for (const textParams of [{ from: "todo", to: "in_review" }, { status: "in_review" }]) {
    assert.equal(issueEventText(i18n.t, { text: "moved", textCode: "status_changed", textParams }), "将状态改为审核中");
  }
});

test("filter plugins intersect local calendar days, active states and priority without accepting extra options", async () => {
  const { FILTERS, matchesFilters, PANEL_ICONS, VIEW_ICONS } =
    await import("../apps/web/src/components/workbench/layout");
  const { icons } = await import("../packages/ui/src/icons/Icon");
  for (const icon of [...Object.values(PANEL_ICONS), ...Object.values(VIEW_ICONS)]) assert.ok(icons[icon], icon);
  for (const id of FILTERS) assert.deepEqual(parse({ filters: [id] })?.filters, [id]);
  for (const bad of [["unknown"], ["dueToday", "overdue"], ["blocked", "blocked"], "mine", null, [{}]]) {
    assert.equal(parse({ filters: bad }), null);
  }
  const yesterday = { ...issue, dueDate: "2026-12-23", priority: "urgent" } as Issue;
  const today = "2026-12-24";
  assert.ok(matchesFilters(yesterday, ["overdue", "highPriority", "openOnly"], today));
  assert.ok(!matchesFilters({ ...yesterday, status: "done" }, ["overdue"], today));
  assert.ok(!matchesFilters({ ...yesterday, status: "canceled" }, ["openOnly"], today));
  assert.ok(matchesFilters({ ...yesterday, dueDate: today }, ["dueToday"], today));
  assert.ok(!matchesFilters({ ...yesterday, dueDate: null }, ["dueToday"], today));
  assert.ok(!matchesFilters(yesterday, ["blocked"], today));
  assert.ok(matchesFilters({ ...yesterday, blocked: { reason: "Waiting", since: today } }, ["blocked"], today));
});
