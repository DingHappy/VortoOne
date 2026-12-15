import assert from "node:assert/strict";
import test from "node:test";
import type { TFunction } from "i18next";
import type { CredentialEncryption } from "../packages/client/src/api/types";
import {
  lockedReason,
  secretsStatus,
  secretsTone,
  unreadableNames,
} from "../packages/client/src/lib/credential-encryption";

// Echoes the key, and a list as its names joined.
const t = ((key: string, values?: { names?: string[] }) =>
  values?.names ? values.names.join(" + ") : key) as unknown as TFunction;

const on: CredentialEncryption = {
  state: "on",
  problem: "",
  keyFile: "/srv/vortoone/master.key",
  files: { "model_credentials.json": "sealed", "provider_keys.json": "sealed", "mailboxes.json": "absent" },
  unreadable: [],
};

test("off shows nothing, on is done", () => {
  assert.equal(secretsStatus({ ...on, state: "off" }), null);
  assert.equal(secretsStatus(on), "on");
  assert.equal(secretsTone("on"), "done");
});

test("a lost or wrong key can't read, and waits on the owner", () => {
  for (const state of ["key_missing", "wrong_key"] as const) {
    const c = { ...on, state, unreadable: ["model_credentials.json"] };
    assert.equal(secretsStatus(c), "locked");
    assert.equal(lockedReason(c), state);
  }
  assert.equal(secretsTone("locked"), "waiting");
});

test("on with a file it can't open is a damaged file; a broken key file is its own state", () => {
  const damaged = { ...on, unreadable: ["provider_keys.json"] };
  assert.equal(secretsStatus(damaged), "locked");
  assert.equal(lockedReason(damaged), "damaged");
  assert.equal(secretsStatus({ ...on, state: "bad_key", problem: "not 32 bytes" }), "brokenKey");
  assert.equal(secretsTone("brokenKey"), "waiting");
});

test("unreadable files in the card's words; an unknown one by its name", () => {
  const c = {
    ...on,
    state: "key_missing" as const,
    unreadable: ["model_credentials.json", "members/mailboxes.json", "x.json"],
  };
  assert.equal(
    unreadableNames(t, c),
    "storage.secrets.files.model_credentials + storage.secrets.files.mailboxes + x.json",
  );
});
