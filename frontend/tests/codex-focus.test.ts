import assert from "node:assert/strict";
import test from "node:test";
import type { CodexAgentOverview, CodexOverviewWork } from "../packages/client/src/api/types";
import { codexFocus } from "../packages/client/src/lib/codex-focus";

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
