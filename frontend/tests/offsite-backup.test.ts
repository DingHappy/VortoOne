import assert from "node:assert/strict";
import test from "node:test";
import type { TFunction } from "i18next";
import type { OffsiteBackup } from "../packages/client/src/api/types";
import { offsiteLines, offsiteStatus, offsiteTone } from "../packages/client/src/lib/offsite-backup";

// Echoes the key and the values it was given.
const t = ((key: string, values?: Record<string, unknown>) =>
  values ? `${key} ${JSON.stringify(values)}` : key) as unknown as TFunction;

const NOW = new Date("2026-12-14T12:00:00Z");
const off: OffsiteBackup = {
  state: "off",
  paused: false,
  problem: "",
  keep: 30,
  hour: 3,
  store: { endpoint: "", bucket: "", prefix: "vortoone-backups/" },
  backup: null,
  drill: null,
  running: false,
  fullDrillRemindedAt: null,
};
const on: OffsiteBackup = {
  ...off,
  state: "on",
  store: {
    endpoint: "https://oss-cn-hangzhou.aliyuncs.com",
    bucket: "family",
    prefix: "vortoone-backups/",
  },
};
const okRun = {
  ok: true,
  at: "2026-12-14T03:05:00Z",
  lastOk: "2026-12-14T03:05:00Z",
  failures: 0,
  error: null,
};

test("off, paused and incomplete say so and list nothing", () => {
  assert.equal(offsiteStatus(off), "off");
  assert.equal(offsiteStatus({ ...off, paused: true }), "paused");
  assert.equal(offsiteStatus({ ...on, state: "incomplete", problem: "公钥不对" }), "incomplete");
  assert.equal(offsiteTone("off"), "neutral");
  assert.equal(offsiteTone("paused"), "neutral");
  assert.equal(offsiteTone("incomplete"), "waiting");
  assert.deepEqual(offsiteLines(t, "en", off, NOW), []);
  assert.deepEqual(offsiteLines(t, "en", { ...on, state: "incomplete" }, NOW), []);
});

test("on and never run yet: where, and when the first one runs", () => {
  assert.equal(offsiteStatus(on), "waiting");
  assert.equal(offsiteTone("waiting"), "neutral");
  const lines = offsiteLines(t, "en", on, NOW);
  assert.match(lines[0], /storage\.offsite\.where .*"bucket":"family".*"keep":30.*"hour":3/);
  assert.match(lines[1], /storage\.offsite\.backupNone/);
  assert.equal(lines[2], "storage.offsite.drillNone");
});

test("working: the last backup with its size, the last check with the copies", () => {
  const b = {
    ...on,
    backup: { ...okRun, bytes: 2048 },
    drill: { ...okRun, copies: 7 },
  };
  assert.equal(offsiteStatus(b), "working");
  assert.equal(offsiteTone("working"), "done");
  const [, backup, drill] = offsiteLines(t, "en", b, NOW);
  assert.match(backup, /^storage\.offsite\.backupOk .*"size":"2/);
  assert.match(drill, /^storage\.offsite\.drillOk .*"count":7/);
});

test("a failed backup or check waits on the owner and says why and since when", () => {
  const failed = {
    ok: false,
    at: "2026-12-14T09:00:00Z",
    lastOk: "2026-12-12T03:05:00Z",
    failures: 3,
    error: "InternalError",
  };
  const b = {
    ...on,
    backup: { ...failed, bytes: null },
    drill: { ...okRun, copies: 2 },
  };
  assert.equal(offsiteStatus(b), "failing");
  assert.equal(offsiteTone("failing"), "waiting");
  const backup = offsiteLines(t, "en", b, NOW)[1];
  assert.match(backup, /storage\.offsite\.backupFailed .*"error":"InternalError".*"count":3/);
  assert.match(backup, /storage\.offsite\.lastOk/);
  const never = offsiteLines(t, "en", { ...b, backup: { ...failed, lastOk: null, bytes: null } }, NOW)[1];
  assert.match(never, /storage\.offsite\.neverOk$/);
  const check = {
    ...on,
    backup: { ...okRun, bytes: 1 },
    drill: { ...failed, copies: null },
  };
  assert.equal(offsiteStatus(check), "failing");
  assert.match(offsiteLines(t, "en", check, NOW)[2], /storage\.offsite\.drillFailed/);
});

test("while a backup runs it says so instead of the last one", () => {
  const b = { ...on, running: true, backup: { ...okRun, bytes: 1 } };
  assert.equal(offsiteLines(t, "en", b, NOW)[1], "storage.offsite.running");
});
