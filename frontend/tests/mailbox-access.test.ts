import assert from "node:assert/strict";
import test from "node:test";
import { mailAccessOf, managesMailbox, sameGroups } from "../packages/client/src/lib/mail";

test("who manages a mailbox comes from the server, an older server only says who connected it", () => {
  // ADR-039: a team mailbox is managed by the owner and who holds "manage team mailboxes", not only who connected it.
  assert.equal(managesMailbox({ ownerUserId: "ana", manage: true }, "bia"), true);
  assert.equal(managesMailbox({ ownerUserId: "ana", manage: false }, "ana"), false);
  assert.equal(managesMailbox({ ownerUserId: "ana" }, "ana"), true);
  assert.equal(managesMailbox({ ownerUserId: "ana" }, "bia"), false);
  assert.equal(managesMailbox({ ownerUserId: null }, null), false);
});

test("only who manages a mailbox gives agents access to it; who manages the agent may still take it away", () => {
  const managed = { ownerUserId: "ana", manage: true };
  assert.deepEqual(mailAccessOf(managed, { userId: "bia", talks: true, managesAgent: false }), {
    gives: true,
    removes: true,
  });
  assert.deepEqual(mailAccessOf(managed, { userId: "bia", talks: false, managesAgent: false }), {
    gives: false,
    removes: true,
  });
  const notMine = { ownerUserId: "ana", manage: false };
  assert.deepEqual(mailAccessOf(notMine, { userId: "bia", talks: true, managesAgent: true }), {
    gives: false,
    removes: true,
  });
  assert.deepEqual(mailAccessOf(notMine, { userId: "bia", talks: true, managesAgent: false }), {
    gives: false,
    removes: false,
  });
});

test("a use list is the same in any order", () => {
  assert.equal(sameGroups(["a", "b"], ["b", "a"]), true);
  assert.equal(sameGroups(["a"], ["a", "b"]), false);
  assert.equal(sameGroups([], []), true);
});
