import { type ComposerDraft, type ComposerDraftValue, readDraftBook, withDraft } from "@vortoone/client/lib/composer-drafts";
import { newClientId } from "@vortoone/client";
import { useCallback, useEffect, useRef, useState } from "react";
import type { AuthClient } from "@/auth/client";
import { STORAGE_KEYS, storage } from "../lib/storage";

/** How long typing settles before the text is written down (the last change is also written when leaving). */
const SAVE_DELAY_MS = 400;

const bookKey = (userId: string) => `${STORAGE_KEYS.composerDrafts}.${userId}`;
const confirmedDraftListeners = new Set<(book: string, key: string, record: ComposerDraft) => void>();

function sameRecord(current: ComposerDraft | undefined, expected: ComposerDraft) {
  return current !== undefined &&
    current.at === expected.at &&
    current.text === expected.text &&
    JSON.stringify(current.workTarget) === JSON.stringify(expected.workTarget) &&
    current.missionReply?.missionId === expected.missionReply?.missionId &&
    current.missionReply?.label === expected.missionReply?.label &&
    current.missionSendId === expected.missionSendId &&
    current.personRequest?.personId === expected.personRequest?.personId &&
    current.personRequest?.kind === expected.personRequest?.kind &&
    current.personRequest?.handle === expected.personRequest?.handle &&
    current.personRequest?.label === expected.personRequest?.label &&
    current.personRequest?.workRef === expected.personRequest?.workRef;
}

/** The text this person left unsent in a conversation, from this browser's storage. */
export function readComposerDraft(userId: string, key: string): ComposerDraft | undefined {
  return readDraftBook(storage.get(bookKey(userId)), Date.now())[key];
}

/** Writes (or, blank, removes) one entry of this person's book of unsent texts. */
export function writeComposerDraft(userId: string, key: string, value: string | ComposerDraftValue): ComposerDraft | undefined {
  const name = bookKey(userId);
  const now = Date.now();
  const draft = typeof value === "string" ? { text: value } : value;
  const next = withDraft(readDraftBook(storage.get(name), now), key, draft.text, now, draft.missionReply,
    draft.missionSendId, draft.personRequest, draft.workTarget);
  if (Object.keys(next).length === 0) storage.remove(name);
  else storage.set(name, JSON.stringify(next));
  return next[key];
}

/** Every person's unsent texts in this browser, forgotten on sign-out. */
export function forgetComposerDrafts() {
  try {
    const prefix = `${STORAGE_KEYS.composerDrafts}.`;
    for (const name of Object.keys(localStorage)) if (name.startsWith(prefix)) storage.remove(name);
  } catch {
    // Storage unavailable: nothing was kept.
  }
}

/** Signing out forgets every unsent text in this browser too (it may be someone else's next). */
export function withComposerDraftsSignOut(auth: AuthClient): AuthClient {
  return {
    ...auth,
    signOut: async () => {
      forgetComposerDrafts();
      await auth.signOut();
    },
  };
}

/**
 * A composer's text that survives switching conversations and reloading: it starts from `handed` (text another
 * screen gave it, like ⌘K "Pedir a um agente") or what was left unsent here, and every change is written down
 * shortly after typing settles, at once when the conversation closes or the page goes away. Sending clears it the
 * same way, with the text set to "".
 */
export function useComposerDraft(userId: string, key: string, handed?: string) {
  const [initial] = useState(() => {
    const saved = handed === undefined ? readComposerDraft(userId, key) : undefined;
    const value: ComposerDraftValue = saved?.missionReply
      ? { text: saved.text, missionReply: saved.missionReply,
          ...(saved.missionSendId && { missionSendId: saved.missionSendId }) }
      : { text: handed ?? saved?.text ?? "", ...(saved?.personRequest && { personRequest: saved.personRequest }),
          ...(saved?.workTarget && { workTarget: saved.workTarget }) };
    return { saved, value };
  });
  const [value, setValue] = useState(initial.value);
  const current = useRef(value);
  const saved = useRef(initial.saved);
  const mounted = useRef(true);
  const pending = useRef(handed !== undefined);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const flush = useCallback(() => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    if (!pending.current) return;
    saved.current = writeComposerDraft(userId, key, current.current);
    pending.current = false;
  }, [userId, key]);
  const persist = useCallback(() => {
    flush();
    return Boolean(saved.current && sameRecord(readComposerDraft(userId, key), saved.current));
  }, [flush, key, userId]);

  const update = useCallback(
    (change: (previous: ComposerDraftValue) => ComposerDraftValue) => {
      if (!mounted.current) return;
      const next = change(current.current);
      if (next === current.current) return;
      current.current = next;
      pending.current = true;
      setValue(next);
      if (timer.current) clearTimeout(timer.current);
      timer.current = setTimeout(flush, SAVE_DELAY_MS);
    },
    [flush],
  );
  const set = useCallback(
    (next: string | ((old: string) => string)) => {
      update((previous) => {
        const text = typeof next === "function" ? next(previous.text) : next;
        if (text === previous.text) return previous;
        return {
          text,
          ...(previous.missionReply && { missionReply: previous.missionReply }),
          ...(previous.personRequest && { personRequest: previous.personRequest }),
          ...(text.trim() && previous.workTarget && { workTarget: previous.workTarget }),
        };
      });
    },
    [update],
  );
  const clearIfCurrent = useCallback(
    (submitted: ComposerDraftValue) => update((previous) => previous === submitted ? { text: "" } : previous),
    [update],
  );
  const prepareMissionSend = useCallback(() => {
    update((draft) => {
      if (!draft.missionReply || draft.missionSendId) return draft;
      const existing = readComposerDraft(userId, key);
      const existingId = existing?.text === draft.text &&
        existing.missionReply?.missionId === draft.missionReply.missionId ? existing.missionSendId : undefined;
      return { ...draft, missionSendId: existingId ?? newClientId() };
    });
    // Persist before the request so a lost response followed by refresh can reuse this ID.
    flush();
    return current.current;
  }, [flush, key, update, userId]);
  const confirmSend = useCallback(
    (submitted: ComposerDraftValue) => {
      if (current.current !== submitted) return;
      const record = saved.current;
      if (mounted.current) {
        if (timer.current) clearTimeout(timer.current);
        timer.current = null;
        pending.current = false;
        current.current = { text: "" };
        setValue(current.current);
      }
      // A confirmed response can arrive after leaving the composer. Delete only its exact saved draft.
      saved.current = undefined;
      if (!record || !sameRecord(readComposerDraft(userId, key), record)) return;
      writeComposerDraft(userId, key, "");
      for (const listener of confirmedDraftListeners) listener(bookKey(userId), key, record);
    },
    [key, userId],
  );

  // Handed text replaces what was left here: written down at once, like any change.
  useEffect(() => {
    if (pending.current) flush();
  }, [flush]);

  useEffect(() => {
    mounted.current = true;
    const confirmed = (book: string, draftKey: string, record: ComposerDraft) => {
      if (book !== bookKey(userId) || draftKey !== key || pending.current || !sameRecord(saved.current, record)) return;
      current.current = { text: "" };
      saved.current = undefined;
      setValue(current.current);
    };
    confirmedDraftListeners.add(confirmed);
    window.addEventListener("pagehide", flush);
    return () => {
      mounted.current = false;
      confirmedDraftListeners.delete(confirmed);
      window.removeEventListener("pagehide", flush);
      flush();
    };
  }, [flush, key, userId]);

  return [value.text, set, { value, update, clearIfCurrent, prepareMissionSend, confirmSend, persist }] as const;
}
