import type { PersonRequestIntent } from "../api/types";

/**
 * What a person typed in a conversation's composer and didn't send, kept on this device so switching
 * conversations or reloading doesn't lose it. One book per person (JSON, by conversation key); the app stores it
 * where it likes (`localStorage` on the web). A blank text removes its entry, old entries go after `DRAFT_TTL_MS`,
 * and the book keeps the `MAX_DRAFTS` most recent ones.
 */
export interface MissionReplyTarget {
  missionId: string;
  label: string;
}

/** A local continuation pointer. Never persist a private session, receipt or project path in a draft. */
export interface WorkTarget {
  orgId: string;
  channelId: string;
  threadId: string;
  issueId: string;
  messageId: string;
  status: string;
  agentId: string;
  number: number;
  taskId?: string;
  noticeId?: string;
  revision?: number;
  deliveryId?: string;
}

function isWorkTarget(value: unknown): value is WorkTarget {
  if (!value || typeof value !== "object") return false;
  const ref = value as Record<string, unknown>;
  return ["orgId", "channelId", "threadId", "issueId", "messageId", "agentId", ref.status === "blocked" ? "noticeId" : "taskId"]
    .every(k => typeof ref[k] === "string" && !!ref[k] && ref[k].length <= 256) &&
    (ref.status === "blocked"
      ? ref.taskId === undefined && ref.deliveryId === undefined && ref.revision === undefined
      : (ref.status === "in_progress" || ref.status === "in_review") && ref.noticeId === undefined) &&
    typeof ref.number === "number" && Number.isSafeInteger(ref.number) && ref.number > 0 &&
    (ref.revision === undefined || Number.isSafeInteger(ref.revision)) &&
    (ref.deliveryId === undefined || typeof ref.deliveryId === "string");
}

export interface ComposerDraftValue {
  workTarget?: WorkTarget;
  text: string;
  missionReply?: MissionReplyTarget;
  missionSendId?: string;
  personRequest?: PersonRequestIntent & { handle: string; label: string };
}

export interface ComposerDraft extends ComposerDraftValue {
  /** When it was last typed (ms). */
  at: number;
}

export type DraftBook = Record<string, ComposerDraft>;

export const DRAFT_TTL_MS = 30 * 24 * 60 * 60 * 1000;
export const MAX_DRAFTS = 100;

/** The conversation a composer writes to: a thread's own, else its channel's (a DM is a channel). */
export const draftKeyOf = (channelId: string, threadId?: string | null) =>
  threadId ? `thread:${threadId}` : `channel:${channelId}`;

/** The book saved as `raw` (nothing, broken or anything else: empty), without expired entries. */
export function readDraftBook(raw: string | null, now: number): DraftBook {
  if (!raw) return {};
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return {};
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
  const book: DraftBook = {};
  for (const [key, value] of Object.entries(parsed as Record<string, unknown>)) {
    if (!value || typeof value !== "object") continue;
    const { text, at, missionReply, missionSendId, personRequest, workTarget } = value as Record<string, unknown>;
    if (typeof text !== "string" || typeof at !== "number" || !text.trim()) continue;
    if (now - at > DRAFT_TTL_MS) continue;
    if (missionReply !== undefined) {
      if (!missionReply || typeof missionReply !== "object") continue;
      const { missionId, label } = missionReply as Record<string, unknown>;
      if (typeof missionId !== "string" || !missionId || typeof label !== "string") continue;
      const sentId = typeof missionSendId === "string" && /^[A-Za-z0-9._-]{1,120}$/.test(missionSendId)
        ? missionSendId : undefined;
      book[key] = { text, at, missionReply: { missionId, label }, ...(sentId && { missionSendId: sentId }) };
    } else if (personRequest && typeof personRequest === "object") {
      const { personId, kind, handle, label, workRef } = personRequest as Record<string, unknown>;
      book[key] = { text, at };
      if (typeof personId === "string" && (kind === "help" || kind === "decision") &&
          typeof handle === "string" && typeof label === "string") {
        book[key].personRequest = { personId, kind, handle, label, ...(typeof workRef === "string" && { workRef }) };
      }
    } else if (workTarget !== undefined) {
      if (!isWorkTarget(workTarget) || key !== draftKeyOf(workTarget.channelId, workTarget.threadId)) continue;
      book[key] = { text, at, workTarget };
    } else {
      book[key] = { text, at };
    }
  }
  return book;
}

/** The book with `key`'s text set (or removed when blank), trimmed to the most recent `MAX_DRAFTS`. */
export function withDraft(
  book: DraftBook,
  key: string,
  text: string,
  now: number,
  missionReply?: MissionReplyTarget,
  missionSendId?: string,
  personRequest?: ComposerDraftValue["personRequest"],
  workTarget?: WorkTarget,
): DraftBook {
  const next: DraftBook = { ...book };
  if (text.trim()) next[key] = {
    text, at: now, ...(missionReply && { missionReply, ...(missionSendId && { missionSendId }) }),
    ...(!missionReply && personRequest && { personRequest }),
    ...(!missionReply && !personRequest && workTarget && { workTarget }),
  };
  else delete next[key];
  const keys = Object.keys(next);
  if (keys.length <= MAX_DRAFTS) return next;
  const kept = keys.sort((a, b) => (next[b]?.at ?? 0) - (next[a]?.at ?? 0)).slice(0, MAX_DRAFTS);
  return Object.fromEntries(kept.map((k) => [k, next[k] as ComposerDraft]));
}
