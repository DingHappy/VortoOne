import type { QueryClient } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import { upsertMessage } from "../lib/timeline";
import type { SendFailure } from "../lib/errors";
import type { ConnectionStatus } from "../realtime/connection";
import { keys, ME_HASH } from "./keys";
import type { Me, Message } from "./types";

interface Waiting {
  orgId: string;
  message: Message;
  steer?: "now";
  replaySafe?: boolean;
  refused?: boolean;
}

/** A store can use separate records so different tabs do not replace each other's outbox. */
export interface OutboxStorage {
  read(): string | null;
  save?(entry: Waiting): boolean;
  contains?(clientId: string): boolean;
  remove?(clientId: string): void;
  write?(value: string): void;
}

/** The current browser origin scopes records to a home; each record also carries the sender and workspace. */
export function browserOutbox(area: () => Storage, prefix: string, legacy?: OutboxStorage): OutboxStorage {
  const key = (id: string) => `${prefix}.v2.${id}`;
  return {
    read: () => {
      const saved = new Map<string, Waiting>();
      try {
        const records = area();
        try {
          const seen = JSON.parse(legacy?.read() ?? "[]");
          if (Array.isArray(seen)) {
            for (const item of seen) {
              const id = item?.message?.clientId;
              if (typeof id !== "string") continue;
              saved.set(id, item);
              if (records.getItem(key(id)) === null) records.setItem(key(id), JSON.stringify(item));
            }
            legacy?.write?.("[]");
          }
        } catch {
          // A legacy storage failure does not hide the current outbox.
        }
        for (let i = 0; i < records.length; i++) {
          const name = records.key(i);
          if (!name?.startsWith(key(""))) continue;
          try {
            saved.set(name.slice(key("").length), JSON.parse(records.getItem(name) ?? "null"));
          } catch {
            // An unreadable entry must not hide any other pending send.
          }
        }
      } catch {
        // Storage can be disabled. An unsuccessful reservation will leave the composer intact.
      }
      return JSON.stringify([...saved.values()]);
    },
    save: (entry) => {
      try {
        area().setItem(key(entry.message.clientId ?? ""), JSON.stringify(entry));
        return true;
      } catch {
        return false;
      }
    },
    contains: (id) => {
      try {
        return area().getItem(key(id)) !== null;
      } catch {
        return false;
      }
    },
    remove: (id) => {
      try {
        area().removeItem(key(id));
      } catch {
        // Keep processing the server receipt even if browser storage became unavailable.
      }
    },
  };
}

let waiting: readonly Waiting[] = [];
let storage: OutboxStorage | null = null;
const listeners = new Set<() => void>();
const active = new Set<string>();
const recovered = new Set<string>();

function set(next: readonly Waiting[]) {
  waiting = next;
  storage?.write?.(JSON.stringify(next));
  for (const l of listeners) l();
}

function record(clientId: string) {
  return waiting.find((entry) => entry.message.clientId === clientId);
}

function save(entry: Waiting) {
  if (storage?.save && !storage.save(entry)) return false;
  const id = entry.message.clientId;
  set(record(id ?? "") ? waiting.map((item) => item.message.clientId === id ? entry : item) : [...waiting, entry]);
  return true;
}

/**
 * My messages that wait for the connection (`sendWaits`): "sai quando a conexão voltar" instead of "Não enviada".
 * One outbox for the whole app, each message its local copy as it was sent, so they go out again from whatever
 * screen is open (`flushOutbox`), with the same `clientId`, which the server writes once.
 */
export const outbox = {
  /** Reserve the exact request before it leaves the composer. */
  begin(orgId: string, message: Message, steer?: "now", replaySafe = false) {
    const id = message.clientId;
    if (!id || active.has(id)) return false;
    active.add(id);
    if (save({ orgId, message: { ...message, local: "failed" }, replaySafe, refused: false, ...(steer && { steer }) })) return true;
    active.delete(id);
    return false;
  },
  claim(clientId: string) {
    if (active.has(clientId) || !record(clientId)) return false;
    if (storage?.contains && !storage.contains(clientId)) return false;
    active.add(clientId);
    return true;
  },
  wait(clientId: string) {
    if (active.delete(clientId)) set(waiting);
  },
  refuse(clientId: string, failure?: SendFailure) {
    const entry = record(clientId);
    if (!entry) return;
    active.delete(clientId);
    const refused = { ...entry, refused: true, message: { ...entry.message, sendFailure: failure } };
    if (!save(refused)) {
      // Mark the durable record as held even if the server's error text would exceed storage quota.
      storage?.save?.({ ...refused, message: { ...entry.message, sendFailure: undefined } });
      set(waiting.map((item) => item === entry ? refused : item));
    }
  },
  remove(clientId: string) {
    if (!record(clientId)) return;
    storage?.remove?.(clientId);
    active.delete(clientId);
    recovered.delete(clientId);
    set(waiting.filter((entry) => entry.message.clientId !== clientId));
  },
  confirm(orgId: string, message: Message) {
    const id = message.clientId;
    const pending = id && record(id);
    if (id && !message.local && pending && pending.orgId === orgId &&
        pending.message.channelId === message.channelId && pending.message.author.id === message.author.id) outbox.remove(id);
  },
  has(clientId: string | null | undefined) {
    if (!clientId || active.has(clientId)) return false;
    const entry = record(clientId);
    return Boolean(entry && !entry.refused);
  },
  hasLocal: (clientId: string | null | undefined) => Boolean(clientId && record(clientId)),
  wasRecovered: (clientId: string) => recovered.has(clientId),
  canReplay: (clientId: string) => record(clientId)?.replaySafe === true,
  steer: (clientId: string) => record(clientId)?.steer,
  /** What waits in an organization, in the order it was sent. */
  of: (orgId: string) => waiting.flatMap((w) => (w.orgId === orgId && outbox.has(w.message.clientId) ? [w.message] : [])),
  messages(orgId: string, channelId: string, userId: string, threadId?: string) {
    return waiting.flatMap(({ orgId: ownerOrg, message }) =>
      ownerOrg === orgId && message.channelId === channelId && message.author.id === userId &&
      (!threadId || message.threadId === threadId) && !active.has(message.clientId ?? "") ? [message] : [],
    );
  },
  get size() {
    return waiting.filter(({ message }) => outbox.has(message.clientId)).length;
  },
  subscribe(listener: () => void) {
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  },
  /**
   * Restores local pending sends. They still require the original sender's authenticated workspace before replay.
   */
  keep(qc: QueryClient, store: OutboxStorage) {
    let saved: unknown;
    try {
      saved = JSON.parse(store.read() ?? "[]");
    } catch {
      saved = [];
    }
    // Only what `flushOutbox` can send: one it can't read would stop every message behind it, and a file saved by
    // another version of the app may hold anything.
    const kept = (Array.isArray(saved) ? (saved as Partial<Waiting>[]) : []).filter(
      (w): w is Waiting =>
        typeof w?.orgId === "string" &&
        typeof w.message?.clientId === "string" &&
        typeof w.message.channelId === "string" &&
        typeof w.message.body === "string" &&
        typeof w.message.author?.id === "string" && (w.refused === undefined || typeof w.refused === "boolean") &&
        !record(w.message.clientId),
    );
    storage = store;
    for (const { message } of kept) recovered.add(message.clientId ?? "");
    set([...waiting, ...kept].sort((a, b) => (a.message.createdAt ?? "").localeCompare(b.message.createdAt ?? "")));
    const off = qc.getQueryCache().subscribe((event) => {
      if (event.type === "removed" && event.query.queryHash === ME_HASH && !store.save) set([]);
      if (event.type === "updated" && event.query.queryHash === ME_HASH && event.action.type === "success") {
        queueMicrotask(() => outbox.show(qc));
      }
    });
    return () => {
      off();
      if (storage === store) storage = null;
    };
  },
  /** Puts what waits back in its conversation's list when that list is there (restored from the device's snapshot). */
  show(qc: QueryClient) {
    const me = qc.getQueryData<Me | null>(keys.me);
    if (!me) return;
    for (const { orgId, message } of waiting) {
      if (message.author.id !== me.user.id || active.has(message.clientId ?? "") ||
          !me.organizations?.some((org) => org.id === orgId)) continue;
      const key = keys.messages(orgId, message.channelId);
      const state = qc.getQueryState<Message[]>(key);
      const receipt = state?.data?.find((item) => item.clientId === message.clientId && !item.local &&
        item.author.id === message.author.id);
      if (receipt) {
        outbox.confirm(orgId, receipt);
        continue;
      }
      qc.setQueryData<Message[]>(key, (list) => upsertMessage(list, message), { updatedAt: state?.dataUpdatedAt ?? 0 });
    }
  },
};

/** This message (its `clientId`) waits for the connection. */
export function useWaiting(clientId: string | null | undefined) {
  return useSyncExternalStore(
    outbox.subscribe,
    () => outbox.has(clientId),
    () => false,
  );
}

/** Between tries while the connection stays open and only the proxy in front of the server answers. */
export const OUTBOX_RETRY_MS = 10_000;

/**
 * Runs `send` (true while something still waits) each time the connection opens, and again every `every` ms while
 * it stays open and something waits: the server may answer only through its proxy for a while without the socket
 * dropping (stuck, or restarting behind a proxy that holds the socket). Returns the stop.
 */
export function keepSending(
  connection: { readonly status: ConnectionStatus; onStatus(listener: (status: ConnectionStatus) => void): () => void },
  send: () => Promise<boolean>,
  every = OUTBOX_RETRY_MS,
): () => void {
  let timer: ReturnType<typeof setTimeout> | null = null;
  let stopped = false;
  const later = () => {
    if (timer === null && !stopped && connection.status === "open" && outbox.size > 0) timer = setTimeout(run, every);
  };
  function run() {
    if (timer !== null) clearTimeout(timer);
    timer = null;
    if (stopped || connection.status !== "open") return;
    void send().then((waits) => {
      if (waits) later();
    });
  }
  const offStatus = connection.onStatus((status) => {
    if (status === "open") run();
  });
  // A send that failed again with the socket still open: another try in a while.
  const offOutbox = outbox.subscribe(later);
  run();
  return () => {
    stopped = true;
    if (timer !== null) clearTimeout(timer);
    offStatus();
    offOutbox();
  };
}
