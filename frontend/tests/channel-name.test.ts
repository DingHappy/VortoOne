import assert from "node:assert/strict";
import test from "node:test";
import { channelTitle, validChannelTitle } from "../packages/client/src/lib/channel-name";

test("team channels keep Chinese, spaces and mixed-case names", () => {
  const title = channelTitle("  #项目 进展 UI  ", true);
  assert.equal(title, "项目 进展 UI");
  assert.equal(validChannelTitle(title, true), true);
});

test("team channel limits count characters and reject embedded control characters", () => {
  assert.equal(validChannelTitle("💡".repeat(80), true), true);
  assert.equal(validChannelTitle("研".repeat(81), true), false);
  assert.equal(validChannelTitle(channelTitle("  ###  ", true), true), false);
  assert.equal(validChannelTitle("项目\n进展", true), false);
});

test("old servers still receive the existing short name format", () => {
  const title = channelTitle("Reunião Marketing", false);
  assert.equal(title, "reuniao-marketing");
  assert.equal(validChannelTitle(title, false), true);
  assert.equal(validChannelTitle(channelTitle("项目讨论", false), false), false);
});
