import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { buildCollageSlots } from "../apps/web/src/lib/channel-avatar";

test("channel avatar collage uses a 2x2 four-grid for 2, 3, and 4+ members", () => {
  assert.deepEqual(buildCollageSlots([]), []);
  assert.deepEqual(buildCollageSlots(["a"]), ["a"]);
  // 2 members: top-left + top-right in a 2x2 four-grid instead of stretched vertical halves.
  assert.deepEqual(buildCollageSlots(["a", "b"]), ["a", "b", null, null]);
  // 3 members: three square quadrants plus one subtle empty quadrant.
  assert.deepEqual(buildCollageSlots(["a", "b", "c"]), ["a", "b", "c", null]);
  // 4+ members: capped to 4 square quadrants.
  assert.deepEqual(buildCollageSlots(["a", "b", "c", "d"]), ["a", "b", "c", "d"]);
  assert.deepEqual(buildCollageSlots(["a", "b", "c", "d", "e"]), ["a", "b", "c", "d"]);
});

test("channel avatar CSS keeps multi-member tiles as a 2x2 square grid without stretched vertical halves", () => {
  const css = readFileSync(new URL("../apps/web/src/components/channel-avatar.css", import.meta.url), "utf8");
  assert.match(css, /\.ch-avatar--quad\s*\{[^}]*grid-template-columns:\s*repeat\(2,\s*minmax\(0,\s*1fr\)\)/s);
  assert.match(css, /\.ch-avatar--quad\s*\{[^}]*grid-template-rows:\s*repeat\(2,\s*minmax\(0,\s*1fr\)\)/s);
  assert.doesNotMatch(css, /data-count="2"/);
  assert.doesNotMatch(css, /grid-row:\s*1\s*\/\s*-1/);
});
