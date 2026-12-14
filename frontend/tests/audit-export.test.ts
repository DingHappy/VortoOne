import assert from "node:assert/strict";
import test from "node:test";
import type { TFunction } from "i18next";
import type { AuditRow } from "../packages/client/src/api/types";
import {
  auditExportPeriod,
  auditKeepChoices,
  auditKeepPeriod,
  auditPhrase,
} from "../packages/client/src/lib/audit";

// Echoes the key and the values it was given.
const t = ((key: string, values?: Record<string, unknown>) =>
  values ? `${key} ${JSON.stringify(values)}` : key) as unknown as TFunction;

const row = (action: string, details: Record<string, unknown>): AuditRow =>
  ({
    id: "a1",
    at: "2026-12-14T10:00:00+00:00",
    actor: { type: "person", id: "m_ana", name: "Ana" },
    action,
    target: { type: "audit", id: null },
    details,
    outcome: "done",
    runId: null,
    channelId: null,
    channel: null,
    onBehalfOf: null,
    approval: null,
    secret: null,
  }) as unknown as AuditRow;

test("whole years read as years, the rest as months", () => {
  assert.equal(auditKeepPeriod(t, 6), 'audit.keep.months {"count":6}');
  assert.equal(auditKeepPeriod(t, 24), 'audit.keep.years {"count":2}');
  assert.equal(auditKeepPeriod(t, 18), 'audit.keep.months {"count":18}');
});

test("the choices run from 6 months to 7 years and keep a length set some other way", () => {
  assert.deepEqual(auditKeepChoices(6), [6, 12, 24, 36, 60, 84]);
  assert.deepEqual(auditKeepChoices(18), [6, 12, 18, 24, 36, 60, 84]);
  assert.deepEqual(auditKeepChoices(12, 12, 36), [12, 24, 36]);
});

test("the export starts at the last 30 days, both days included", () => {
  assert.deepEqual(auditExportPeriod(new Date("2026-12-14T23:00:00Z")), { since: "2026-11-15", until: "2026-12-14" });
  assert.deepEqual(auditExportPeriod(new Date("2026-03-01T00:00:00Z")), { since: "2026-01-31", until: "2026-03-01" });
});

test("an export and a retention change read as their own sentences", () => {
  const exported = row("audit.exported", {
    item: "space.view_audit",
    export: { since: "2026-11-01", until: "2026-11-30", format: "csv", rows: 42, scope: "team" },
  });
  assert.equal(
    auditPhrase(t, exported),
    'audit.change.audit.exported {"since":"2026-11-01","until":"2026-11-30","rows":42}',
  );
  const kept = row("audit.retention_set", { item: "space.view_audit", retention: { from: 6, to: 24 } });
  assert.equal(
    auditPhrase(t, kept),
    'audit.change.audit.retentionSet {"period":"audit.keep.years {\\"count\\":2}"}',
  );
});
