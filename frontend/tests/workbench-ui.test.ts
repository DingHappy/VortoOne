import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, it } from "node:test";
import { en } from "../packages/i18n/src/en.ts";
import { cleanTerminalText, parseAnsi, stripAnsi } from "../apps/web/src/components/workbench/ansi.ts";
import {
  countAnnotationsByFile,
  parsePreviewUrl,
  selectDiffLine,
  selectPrimaryTab,
} from "../apps/web/src/components/workbench/review-helpers.ts";
import { preferredSpace, resolveEnterpriseOrgId } from "../apps/web/src/lib/space-mode.ts";

function flattenKeys(obj: Record<string, unknown>, prefix = ""): string[] {
  const keys: string[] = [];
  for (const [k, v] of Object.entries(obj)) {
    const next = prefix ? `${prefix}.${k}` : k;
    if (v && typeof v === "object" && !Array.isArray(v)) {
      keys.push(...flattenKeys(v as Record<string, unknown>, next));
    } else {
      keys.push(next);
    }
  }
  return keys.sort();
}

describe("space-mode preference (ADR-043)", () => {
  it("defaults new users to workbench and remembers enterprise when explicitly visited", () => {
    assert.equal(preferredSpace(null), "workbench");
    assert.equal(preferredSpace(undefined), "workbench");
    assert.equal(preferredSpace(""), "workbench");
    assert.equal(preferredSpace("workbench"), "workbench");
    assert.equal(preferredSpace("enterprise"), "enterprise");
    assert.equal(preferredSpace("unknown-value"), "workbench");
  });

  it("resolves the enterprise orgId preferring stored lastOrg", () => {
    const me = {
      organizations: [
        { id: "org_a" },
        { id: "org_b" },
      ],
    } as Parameters<typeof resolveEnterpriseOrgId>[0];

    assert.equal(resolveEnterpriseOrgId(me, "org_b"), "org_b");
    assert.equal(resolveEnterpriseOrgId(me, "org_missing"), "org_a");
    assert.equal(resolveEnterpriseOrgId(me, null), "org_a");
    assert.equal(resolveEnterpriseOrgId({ organizations: [] }, "org_a"), null);
    assert.equal(resolveEnterpriseOrgId(null, "org_a"), null);
  });
});

describe("ANSI terminal parser (RawTerminalView)", () => {
  it("parses SGR colors, bold, reset, and strips OSC title sequences", () => {
    const input = "\x1b]0;claude-code\x07\x1b[1;32mPASS\x1b[0m \x1b[31mFAIL\x1b[39m done";
    const spans = parseAnsi(input);
    assert.deepEqual(spans, [
      { text: "PASS", fg: "green", bold: true },
      { text: " " },
      { text: "FAIL", fg: "red" },
      { text: " done" },
    ]);
    assert.equal(stripAnsi(input), "PASS FAIL done");
  });

  it("normalizes carriage-return progress overwrites cleanly", () => {
    const raw = "Downloading 10%\rDownloading 50%\rDownloading 100%\r\nDone";
    assert.equal(cleanTerminalText(raw), "Downloading 100%\nDone");
  });
});

describe("Diff line selection & Browser loopback preview safety (PR-5)", () => {
  it("keeps Diff and staging attached to the last selected session in a single pane", () => {
    const first = { sessionId: "A", showDiff: false };
    const second = selectPrimaryTab(first, "B");
    const review = selectPrimaryTab(second, "diff");
    assert.deepEqual(review, { sessionId: "B", showDiff: true });
    assert.deepEqual(selectPrimaryTab(review, "diff"), review);
    assert.deepEqual(selectPrimaryTab(review, "A"), first);
    assert.deepEqual(selectPrimaryTab(review, null), { sessionId: null, showDiff: false });
    assert.deepEqual(selectPrimaryTab(review, "files"), {
      sessionId: "B",
      showDiff: false,
      showFiles: true,
    });
  });

  it("selects single lines and expands Shift+click ranges on the same file and side", () => {
    const line10 = { kind: "add" as const, old_lineno: null, new_lineno: 10, text: "const x = 1;" };
    const line14 = { kind: "add" as const, old_lineno: null, new_lineno: 14, text: "return x;" };
    const delLine = { kind: "del" as const, old_lineno: 9, new_lineno: null, text: "const old = 0;" };

    const first = selectDiffLine(null, "src/app.ts", line10, false);
    assert.deepEqual(first, {
      filePath: "src/app.ts",
      side: "new",
      startLine: 10,
      endLine: 10,
      snippet: "const x = 1;",
    });

    const expanded = selectDiffLine(first, "src/app.ts", line14, true);
    assert.equal(expanded?.startLine, 10);
    assert.equal(expanded?.endLine, 14);
    assert.equal(expanded?.side, "new");

    // Clicking a deleted line switches side to "old" instead of mixing sides.
    const switched = selectDiffLine(expanded, "src/app.ts", delLine, true);
    assert.deepEqual(switched, {
      filePath: "src/app.ts",
      side: "old",
      startLine: 9,
      endLine: 9,
      snippet: "const old = 0;",
    });
  });

  it("counts open and sent annotations per file while excluding resolved/outdated", () => {
    const counts = countAnnotationsByFile([
      { file_path: "a.py", status: "open" },
      { file_path: "a.py", status: "sent" },
      { file_path: "a.py", status: "resolved" },
      { file_path: "b.py", status: "outdated" },
    ] as Parameters<typeof countAnnotationsByFile>[0]);

    assert.deepEqual(counts, { "a.py": 2 });
  });

  it("permits inline iframe preview only for http loopback URLs", () => {
    assert.deepEqual(parsePreviewUrl("127.0.0.1:5173/app"), {
      valid: true,
      normalized: "http://127.0.0.1:5173/app",
      isLoopback: true,
    });
    assert.deepEqual(parsePreviewUrl("http://localhost:3000"), {
      valid: true,
      normalized: "http://localhost:3000/",
      isLoopback: true,
    });
    assert.deepEqual(parsePreviewUrl("https://example.com/docs"), {
      valid: true,
      normalized: "https://example.com/docs",
      isLoopback: false,
    });
    assert.equal(parsePreviewUrl("javascript:alert(1)").valid, false);
    assert.equal(parsePreviewUrl("").valid, false);
  });
});

describe("workbench i18n key parity (en vs zh-Hans)", () => {
  it("keeps identical workbench.* translation keys across en and zh-Hans", () => {
    const zhRaw = JSON.parse(
      readFileSync(new URL("../packages/i18n/src/locales/zh-Hans.json", import.meta.url), "utf8"),
    ) as { workbench?: Record<string, unknown> };
    assert.ok(zhRaw.workbench, "zh-Hans.json must define workbench keys");

    const enKeys = flattenKeys(en.workbench as unknown as Record<string, unknown>);
    const zhKeys = flattenKeys(zhRaw.workbench);
    assert.deepEqual(zhKeys, enKeys);
    assert.ok(enKeys.length >= 90, `expected rich workbench i18n coverage, got ${enKeys.length}`);
  });
});
