import type { TFunction } from "i18next";
import type { CredentialEncryption } from "../api/types";
import { joinNames } from "./format";

/** What the credential encryption card says on top. Colors only say state: `waiting` when the owner has to act. */
export type SecretsStatus = "on" | "locked" | "brokenKey";

/**
 * The card's state; null while encryption is off (no master key set up: development), when there is nothing to show.
 * On with a file it can't open means that file is damaged: that's "can't read" too.
 */
export function secretsStatus(c: CredentialEncryption): SecretsStatus | null {
  if (c.state === "bad_key") return "brokenKey";
  if (c.state === "off") return c.unreadable.length ? "locked" : null;
  if (c.state === "on") return c.unreadable.length ? "locked" : "on";
  return "locked";
}

export const secretsTone = (status: SecretsStatus): "waiting" | "done" => (status === "on" ? "done" : "waiting");

/** Why the credentials can't be read, for the card's sentence. */
export function lockedReason(c: CredentialEncryption): "key_missing" | "wrong_key" | "damaged" {
  return c.state === "key_missing" || c.state === "wrong_key" ? c.state : "damaged";
}

const FILES: Record<string, "model_credentials" | "provider_keys" | "mailboxes"> = {
  "model_credentials.json": "model_credentials",
  "provider_keys.json": "provider_keys",
  "members/mailboxes.json": "mailboxes",
};

/** "AI keys and mailbox auth codes": the unreadable files in the card's words; one it doesn't know, by its name. */
export function unreadableNames(t: TFunction, c: CredentialEncryption): string {
  const names = c.unreadable.map((file) => {
    const known = FILES[file];
    return known ? t(`storage.secrets.files.${known}`) : file;
  });
  return joinNames(names, t);
}
