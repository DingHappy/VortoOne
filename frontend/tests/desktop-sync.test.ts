import assert from "node:assert/strict";
import test from "node:test";
import {
  type Notice,
  mergePage,
  pushedPage,
  prepareSend,
} from "../apps/web/src/lib/desktop-sync";

const message = (id: string) => ({
  id,
  text: id,
  mine: false,
  author: "A",
  createdAt: "2026-12-18T01:00:00Z",
});
const room = { route: "a", generation: "fresh", channel: "team", peer: "" };
const token = "a".repeat(32);
const page = {
  messages: [message("b"), message("c")],
  delta: true,
  more: false,
  cursor: "b".repeat(32),
};
const push: Notice = {
  route: room.route,
  generation: room.generation,
  channelId: room.channel,
  type: "channel_changed",
  previousCursor: token,
  page,
};

test("only a contiguous event for this workspace, session, channel and peer is applied", () => {
  assert.equal(pushedPage(room, token, push), page);
  assert.equal(
    pushedPage({ ...room, peer: "member" }, token, {
      ...push,
      type: "dm_changed",
      memberId: "member",
    }),
    page,
  );
  assert.equal(pushedPage(room, "", push), undefined);
  for (const patch of [
    { previousCursor: "c".repeat(32) },
    { route: "other" },
    { generation: "previous" },
    { channelId: "other" },
    { memberId: "member" },
    { type: "dm_changed" as const },
    { page: undefined },
    { page: { ...page, delta: false } },
    { page: { ...page, cursor: "malformed" } },
  ]) {
    assert.equal(pushedPage(room, token, { ...push, ...patch }), undefined);
  }
});

test("push reconciles a racing send, preserves older pages and accepts authoritative resets", () => {
  const old = [message("older"), message("a"), message("c")];
  const merged = mergePage(old, page);
  assert.deepEqual(
    merged.map((m) => m.id),
    ["older", "a", "b", "c"],
  );
  assert.deepEqual(mergePage(merged, page), merged);
  assert.equal(mergePage(merged, { ...page, messages: [] }), merged);
  assert.deepEqual(mergePage(merged, { ...page, delta: false }), page.messages);
  assert.deepEqual(
    mergePage(merged, { messages: page.messages, more: true }),
    merged,
  );
});

test("retry after lost acknowledgement reuses the same client ID only for the unchanged draft", () => {
  const first = prepareSend(undefined, " 你好 ");
  assert.equal(prepareSend(first, "你好").clientId, first.clientId);
  assert.notEqual(prepareSend(first, "您好").clientId, first.clientId);
  assert.notEqual(prepareSend(undefined, "你好").clientId, first.clientId);
});

import {
  acknowledgementRanges,
  receiptLabel,
  updateReceipts,
} from "../apps/web/src/lib/desktop-sync";

test("a read acknowledgement cannot be demoted by late delivery and counts never cross rooms", () => {
  const old = { a: { delivered: 2, read: 1 } };
  const current = updateReceipts(old, {
    delta: true,
    messages: [],
    more: false,
    receipts: { a: { delivered: 1, read: 0 } },
  });
  assert.deepEqual(current, old);
  assert.deepEqual(
    updateReceipts(old, {
      delta: false,
      messages: [],
      more: false,
      receipts: { b: { delivered: 0, read: 1 } },
    }),
    {},
  );
  const zh = (text: string) => text;
  assert.equal(receiptLabel(undefined, true, zh), "主机已保存");
  assert.equal(receiptLabel({ delivered: 1, read: 0 }, true, zh), "对方已收到");
  assert.equal(receiptLabel({ delivered: 1, read: 1 }, true, zh), "已读");
  assert.equal(receiptLabel(old.a, false, zh), "2 人已收到 · 1 人已读");
});

test("only applied or visible contiguous foreign rows are acknowledged in bounded batches", () => {
  const rows = [
    message("left"),
    message("offscreen"),
    message("visible"),
    { ...message("mine"), mine: true },
    message("last"),
    { ...message("omitted"), text: "[此消息未同步]" },
    message("new"),
  ];
  assert.deepEqual(
    acknowledgementRanges(rows, (m) => m.id !== "offscreen"),
    [["left"], ["visible"], ["last"], ["new"]],
  );
  assert.deepEqual(
    acknowledgementRanges(rows, () => false),
    [],
  );
  assert.deepEqual(
    acknowledgementRanges(
      Array.from({ length: 103 }, (_, i) => message(String(i))),
      () => true,
    ).map((g) => g.length),
    [50, 50, 3],
  );
});
