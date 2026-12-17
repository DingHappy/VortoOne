import assert from "node:assert/strict";
import test from "node:test";
import type { CodexAgentOverview, CodexOverviewWork } from "../packages/client/src/api/types";
import { codexFocus, focusTitle, needsAttention, topicRoots } from "../packages/client/src/lib/codex-focus";

const agent = { id: "id-alex", name: "Alex" };
const work = (id: string, status = "in_review"): CodexOverviewWork => ({
  id, number: Number(id), title: "Same title", channelId: "channel", status, assignee: { type: "agent", id: agent.id },
});
const session = (id: string, patch: Partial<CodexAgentOverview["sessions"][number]> = {}) => ({
  id, title: id, archived: false, threadId: null, createdAt: null, updatedAt: null, ...patch,
});

test("an authorized channel delivery is visible before any private session has been opened", () => {
  const older = { ...work("2"), updatedAt: "2026-12-11T13:00:00Z" };
  const newer = { ...work("3"), updatedAt: "2026-12-12T13:00:00Z" };
  const other = { ...work("4"), assignee: { type: "agent" as const, id: "someone-else" } };
  const person = { ...work("5"), assignee: { type: "person" as const, id: agent.id } };
  const { groups } = codexFocus({ agent, works: [older, newer, other, person], sessions: [] });
  assert.deepEqual(groups.attention, [newer, older].map(work => ({ work, sessions: [] })));
  assert.deepEqual(groups.available, [other, person].map(work => ({ work, sessions: [] })));
});

test("one work row holds all live sessions and a waiting session takes priority over progress", () => {
  const task = work("1", "in_progress");
  const running = session("a", { work: task, runtimeStatus: "running" });
  const waiting = session("b", { work: task, runtimeStatus: "waiting" });
  const archived = session("c", { work: task, runtimeStatus: "waiting", archived: true });
  const { groups, unlinked } = codexFocus({ agent, works: [task], sessions: [running, waiting, archived] });
  assert.deepEqual(groups.attention, [{ work: task, sessions: [running, waiting] }]);
  assert.deepEqual(groups.active, []);
  assert.deepEqual(unlinked, []);
});

test("sessions with no accessible work stay openable and idle sessions never imply completion", () => {
  const waiting = session("waiting", { runtimeStatus: "waiting" });
  const running = session("running", { running: true });
  const idle = session("idle", { runtimeStatus: "idle", work: work("7") });
  const { groups, unlinked } = codexFocus({ agent, works: [], sessions: [waiting, running, idle, session("old", { archived: true })] });
  assert.deepEqual(groups.attention, [{ session: waiting }]);
  assert.deepEqual(groups.active, [{ session: running }]);
  assert.deepEqual(groups.recent, []);
  assert.deepEqual(unlinked, [idle]);
});

test("sorts active and finished work independently, and never guesses ownership on old servers", () => {
  const closed = work("6", "done");
  const current = work("7", "in_progress");
  const unknown = { ...work("8"), assignee: undefined };
  const { groups } = codexFocus({ agent, works: [closed, current, unknown], sessions: [] });
  assert.deepEqual(groups.recent, [{ work: closed, sessions: [] }]);
  assert.deepEqual(groups.active, [{ work: current, sessions: [] }]);
  assert.deepEqual(groups.available, [{ work: unknown, sessions: [] }]);
});

test("keeps a short focus title unchanged", () => {
  assert.equal(focusTitle("工作概览"), "工作概览");
});

test("shows only the first sentence of a Chinese instruction", () => {
  assert.equal(
    focusTitle("补齐模型切换测试。请在 frontend/tests/example.test.ts 修改用例"),
    "补齐模型切换测试",
  );
});

test("keeps periods in a filename when shortening an English instruction", () => {
  assert.equal(focusTitle("Fix api.test.ts regressions. Add more cases"), "Fix api.test.ts regressions");
});

test("shows only the first line of a multiline focus title", () => {
  assert.equal(focusTitle("补齐模型切换测试\n添加回归用例\n核对用例覆盖范围"), "补齐模型切换测试");
});

test("truncates an 80-character Chinese title to 55 characters and an ellipsis", () => {
  assert.equal(focusTitle("长".repeat(80)), `${"长".repeat(55)}…`);
});

test("titles retain nonempty labels and never split astral characters", () => {
  assert.equal(focusTitle("  。第二条"), "。第二条");
  assert.equal(focusTitle("🌱".repeat(58)), `${"🌱".repeat(55)}…`);
});

test("failed and blocked project work stays visible even when the board folds its status", () => {
  const failed = { ...work("5", "todo"), phase: "unchanged" as const };
  const paused = { ...work("6", "in_progress"), phase: "quota" as const };
  const other = { ...failed, id: "7", assignee: { type: "agent" as const, id: "other" } };
  const queued = { ...work("8", "todo"), phase: "queued" as const };
  const { groups } = codexFocus({ agent, works: [failed, paused, other, queued], sessions: [] });
  assert.deepEqual(groups.attention, [failed, paused].map(work => ({ work, sessions: [] })));
  assert.deepEqual(groups.active, [{ work: queued, sessions: [] }]);
  assert.deepEqual(groups.available, [{ work: other, sessions: [] }]);
});

test("a vague follow-up can show its exact visible topic root without merging two tasks", () => {
  const root = { ...work("4"), messageId: "root" };
  const reply = { ...work("5"), messageId: "reply", threadId: "root" };
  const roots = topicRoots([root, reply]);
  assert.equal(roots(reply), root);
  assert.equal(roots(root), undefined);
  assert.equal(roots({ ...reply, channelId: "elsewhere" }), undefined);
  assert.equal(topicRoots([reply])(reply), undefined);
  assert.equal(topicRoots([root, { ...root, id: "other" }])(reply), undefined);
  assert.equal(codexFocus({ agent, works: [root, reply], sessions: [] }).groups.attention.length, 2);
});

test("a blocked execution comes before newer ordinary deliveries", () => {
  const review = { ...work("1"), updatedAt: "2026-12-13T00:00:00Z" };
  const blocked = { ...work("2", "in_progress"), phase: "waiting" as const };
  const { groups } = codexFocus({ agent, works: [review, blocked], sessions: [] });
  assert.deepEqual(groups.attention, [blocked, review].map(work => ({ work, sessions: [] })));
});

test("unresolved checks require attention even when the Board still has a delivery to review", () => {
  for (const phase of ["verification", "dependencies", "not_run"] as const) {
    assert.equal(needsAttention({ ...work("7"), phase }), true);
    assert.equal(needsAttention({ ...work("7", "done"), phase }), false);
  }
});
