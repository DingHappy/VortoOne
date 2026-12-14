import assert from "node:assert/strict";
import test from "node:test";
import type { TFunction } from "i18next";
import type { RemovalPreview } from "../packages/client/src/api/types";
import { removalLines } from "../packages/client/src/lib/removal";

// Echoes the key and the values it was given, so each line says which string it is and with what.
const t = ((key: string, values?: Record<string, unknown>) =>
  values ? `${key} ${JSON.stringify(values)}` : key) as unknown as TFunction;

const WHO = { name: "Ana", org: "Acme", mine: false, meId: "owner" };
const base: RemovalPreview = { heir: null, agents: [], losePlan: [], computers: [], routines: 2 };
const keys = (lines: string[]) => lines.map((line) => line.split(" ")[0]);

test("without a successor their routines only pause, as before", () => {
  assert.deepEqual(keys(removalLines(t, base, WHO)), [
    "members.remove.access",
    "members.remove.routines",
    "members.remove.messages",
  ]);
});

test("with a successor each kind that goes to them gets a line, then what they can't see", () => {
  const p: RemovalPreview = {
    ...base,
    heir: { userId: "m_bo", name: "Bo" },
    handover: { missions: 1, cards: 3, routines: 2, requests: 0, channels: 0, skipped: 4 },
  };
  const lines = removalLines(t, p, WHO);
  assert.deepEqual(keys(lines), [
    "members.remove.access",
    "members.remove.handover.missions",
    "members.remove.handover.cards",
    "members.remove.handover.routines",
    "members.remove.handover.skipped",
    "members.remove.messages",
  ]);
  assert.match(lines[2], /"count":3,"name":"Ana","heir":"Bo"/);
  assert.match(lines[4], /"count":4,"heir":"Bo"/);
});

test("a successor with nothing to take over is told so", () => {
  const p: RemovalPreview = {
    ...base,
    routines: 0,
    heir: { userId: "m_bo", name: "Bo" },
    handover: { missions: 0, cards: 0, routines: 0, requests: 0, channels: 0, skipped: 0 },
  };
  assert.deepEqual(keys(removalLines(t, p, WHO)), [
    "members.remove.access",
    "members.remove.handover.nothing",
    "members.remove.messages",
  ]);
});

test("their Drive moves only when ticked with a successor; otherwise it is kept 7 days, then deleted", () => {
  const heir = { userId: "m_bo", name: "Bo" };
  const none = { missions: 0, cards: 0, routines: 0, requests: 0, channels: 0, skipped: 0 };
  const p: RemovalPreview = { ...base, routines: 0, driveFiles: 3 };
  const drive = (q: RemovalPreview, who: Partial<typeof WHO> & { drive?: boolean }) =>
    keys(removalLines(t, q, { ...WHO, ...who })).filter((key) => key.includes(".drive"));
  assert.deepEqual(drive(p, {}), ["members.remove.handover.driveKept"]);
  assert.deepEqual(drive({ ...p, heir, handover: none }, {}), ["members.remove.handover.driveKept"]);
  assert.deepEqual(drive({ ...p, heir, handover: none }, { drive: true }), ["members.remove.handover.driveMoved"]);
  assert.deepEqual(drive(p, { drive: true }), ["members.remove.handover.driveKept"]); // no successor: nothing moves
  assert.deepEqual(drive(p, { mine: true }), []); // leaving: not shown
  assert.deepEqual(drive({ ...p, driveFiles: 0 }, {}), []);
});
