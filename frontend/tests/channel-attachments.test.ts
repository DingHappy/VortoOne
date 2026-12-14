import assert from "node:assert/strict";
import test from "node:test";
import { attachmentLink, channelAttachmentId, sharesFiles } from "../packages/client/src/lib/channel-attachments";

const ID = `chatt_${"a".repeat(32)}`;

test("only team channels and DMs between people share files", () => {
  assert.equal(sharesFiles(`ch_${"0".repeat(32)}`), true);
  assert.equal(sharesFiles(`pd_${"0".repeat(32)}`), true);
  assert.equal(sharesFiles("main-chat-channel"), false);
  assert.equal(sharesFiles(`ch_${"0".repeat(31)}`), false);
});

test("a file's link is the iPhone's form and reads back to its id", () => {
  const link = attachmentLink(ID, "plan.md");
  assert.equal(link, `[📎 plan.md](vorto-artifact://${ID})`);
  const href = /\]\(([^)]+)\)$/.exec(link)?.[1] ?? "";
  assert.equal(channelAttachmentId(href), ID);
});

test("a name cannot break the link, an empty one falls back to the id", () => {
  assert.equal(attachmentLink(ID, "a]b[c\nd"), `[📎 a b c d](vorto-artifact://${ID})`);
  assert.equal(attachmentLink(ID, "  "), `[📎 ${ID}](vorto-artifact://${ID})`);
});

test("other links are not files sent in a conversation", () => {
  assert.equal(channelAttachmentId("vorto-artifact://art_001"), null);
  assert.equal(channelAttachmentId(`vorto-artifact://${ID}/x`), null);
  assert.equal(channelAttachmentId(`https://example.com/${ID}`), null);
});
