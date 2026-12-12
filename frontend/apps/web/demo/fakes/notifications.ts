/**
 * Test fake — the inbox (contract: `/notifications`):
 * the list per filter with every filter's count, the badge count, read /
 * done / snooze, and "Marcar tudo como lido". Same rules as the contract:
 * done and snoozed ones are hidden, waiting ones first, then the newest.
 */
import type {
  ApiClient,
  AppNotification,
  MemberPhone,
  MyPhones,
  NoticePrefs,
  NotificationCounts,
  NotificationFilter,
} from "@vortoone/client";
import { compareNotifications, matchesFilter, NOTIFICATION_FILTERS } from "@vortoone/client/lib/notifications";
import { MockNotFoundError } from "./context";

export interface FakeInbox {
  items: AppNotification[];
  /** The person's choices (`/notification-prefs`); the server's defaults when absent. */
  prefs?: NoticePrefs;
  /** A member's own phones (`/me/phones`, ADR-033); none, and adding not open yet, when absent. */
  phones?: MyPhones;
  /** What the owner sees of each member's phones (`/members/{id}/phones`). */
  memberPhones?: Record<string, MemberPhone[]>;
}

const NO_PHONES: MyPhones = { devices: [], max: 5, pairing: { available: false, open: null, requests: [] } };

const DEFAULT_PREFS: NoticePrefs = {
  categories: [
    { id: "waiting", on: true },
    { id: "replies", on: true },
    { id: "mentions", on: true },
    { id: "threads", on: false },
    { id: "tasks", on: false },
    { id: "routines", on: true },
    { id: "computers", on: true },
    { id: "reactions", on: false },
  ],
  phones: 0,
};

const counts = (items: AppNotification[], now: number): NotificationCounts =>
  Object.fromEntries(
    NOTIFICATION_FILTERS.map((f) => [f, items.filter((n) => matchesFilter(n, f, now)).length]),
  ) as NotificationCounts;

/** One notification with the defaults filled in (tests set what matters). */
export function notification(over: Partial<AppNotification> & Pick<AppNotification, "id" | "kind">): AppNotification {
  const at = over.updatedAt ?? new Date().toISOString();
  return {
    waiting: false,
    actors: [],
    count: 1,
    source: {},
    latest: {},
    readAt: null,
    doneAt: null,
    snoozedUntil: null,
    createdAt: at,
    updatedAt: at,
    ...over,
  };
}

export function createFakeNotifications(
  inbox: FakeInbox,
  log: (method: string, ...args: unknown[]) => void,
): ApiClient["notifications"] {
  const find = (id: string) => {
    const n = inbox.items.find((x) => x.id === id);
    if (!n) throw new MockNotFoundError("Notification not found");
    return n;
  };
  return {
    list: async (orgId, query = {}) => {
      log("notifications.list", orgId, query);
      const now = Date.now();
      const filter: NotificationFilter = query.filter ?? "all";
      const shown = inbox.items.filter((n) => matchesFilter(n, filter, now)).sort(compareNotifications);
      const start = query.cursor ? Number(query.cursor) : 0;
      const limit = query.limit ?? 50;
      const page = shown.slice(start, start + limit);
      return {
        items: structuredClone(page),
        counts: counts(inbox.items, now),
        nextCursor: start + limit < shown.length ? String(start + limit) : null,
      };
    },
    count: async (orgId) => {
      log("notifications.count", orgId);
      const c = counts(inbox.items, Date.now());
      return { unread: c.unread, waiting: c.waiting };
    },
    mentionRequest: async () => { throw new MockNotFoundError("Mention request not found"); },
    prepareMentionReply: async () => { throw new MockNotFoundError("Mention request not found"); },
    actOnMentionRequest: async () => { throw new MockNotFoundError("Mention request not found"); },
    waiting: async (orgId, channelId) => {
      log("notifications.waiting", orgId, channelId);
      const now = Date.now();
      const items = inbox.items
        .filter((n) => matchesFilter(n, "waiting", now) && (!channelId || n.source.channelId === channelId))
        .sort((a, b) => a.createdAt.localeCompare(b.createdAt))
        .map((n) => ({
          id: n.id,
          kind: n.kind,
          asker: n.actors[0] ?? null,
          source: structuredClone(n.source),
          question: (n.kind === "agent_question" ? n.latest.text : n.latest.title) ?? n.latest.text ?? "",
          since: n.createdAt,
        }));
      return { items, count: items.length };
    },
    read: async (orgId, id, read) => {
      log("notifications.read", orgId, id, read);
      const n = find(id);
      n.readAt = read ? (n.readAt ?? new Date().toISOString()) : null;
      return structuredClone(n);
    },
    done: async (orgId, id, done) => {
      log("notifications.done", orgId, id, done);
      const n = find(id);
      n.doneAt = done ? new Date().toISOString() : null;
      if (done) n.readAt ??= new Date().toISOString();
      return structuredClone(n);
    },
    snooze: async (orgId, id, until) => {
      log("notifications.snooze", orgId, id, until);
      const n = find(id);
      n.snoozedUntil = until;
      return structuredClone(n);
    },
    feedback: async (orgId, id, value) => {
      log("notifications.feedback", orgId, id, value);
      const n = find(id);
      n.feedback = value;
      return structuredClone(n);
    },
    readAll: async (orgId, filter) => {
      log("notifications.readAll", orgId, filter);
      const now = Date.now();
      const ids: string[] = [];
      for (const n of inbox.items)
        if (n.readAt === null && matchesFilter(n, filter ?? "all", now)) {
          n.readAt = new Date().toISOString();
          ids.push(n.id);
        }
      return { ids };
    },
    doneAll: async (orgId, filter) => {
      log("notifications.doneAll", orgId, filter);
      const now = Date.now();
      const ids: string[] = [];
      if (filter === "waiting" || filter === "done") return { ids };
      for (const n of inbox.items)
        if (n.doneAt === null && !n.waiting && matchesFilter(n, filter ?? "all", now)) {
          n.doneAt = new Date().toISOString();
          ids.push(n.id);
        }
      return { ids };
    },
    prefs: async (orgId) => {
      log("notifications.prefs", orgId);
      inbox.prefs ??= structuredClone(DEFAULT_PREFS);
      return structuredClone(inbox.prefs);
    },
    setPref: async (orgId, category, on) => {
      log("notifications.setPref", orgId, category, on);
      inbox.prefs ??= structuredClone(DEFAULT_PREFS);
      inbox.prefs.categories = inbox.prefs.categories.map((c) => (c.id === category ? { ...c, on } : c));
      return structuredClone(inbox.prefs);
    },
    setQuiet: async (orgId, quiet) => {
      log("notifications.setQuiet", orgId, quiet);
      inbox.prefs ??= structuredClone(DEFAULT_PREFS);
      inbox.prefs.quiet = quiet;
      return structuredClone(inbox.prefs);
    },
    askAdmins: async (orgId, ask) => {
      log("notifications.askAdmins", orgId, ask);
      return { sent: 1 };
    },
    myPhones: async (orgId) => {
      log("notifications.myPhones", orgId);
      inbox.phones ??= structuredClone(NO_PHONES);
      return structuredClone(inbox.phones);
    },
    setPhonePairing: async (orgId, open) => {
      log("notifications.setPhonePairing", orgId, open);
      inbox.phones ??= structuredClone(NO_PHONES);
      inbox.phones.pairing.open = open
        ? { qr: JSON.stringify({ v: 1, demo: true }), expiresAt: new Date(Date.now() + 300_000).toISOString() }
        : null;
      if (!open) inbox.phones.pairing.requests = [];
      return structuredClone(inbox.phones);
    },
    decidePhonePairing: async (orgId, requestId, code, approve) => {
      log("notifications.decidePhonePairing", orgId, requestId, code, approve);
      inbox.phones ??= structuredClone(NO_PHONES);
      const request = inbox.phones.pairing.requests.find((r) => r.id === requestId);
      if (!request) throw new MockNotFoundError("pairing");
      inbox.phones.pairing.requests = inbox.phones.pairing.requests.filter((r) => r.id !== requestId);
      if (approve)
        inbox.phones.devices.push({
          id: request.id,
          name: request.name,
          createdAt: new Date().toISOString(),
          expiresAt: new Date(Date.now() + 30 * 86_400_000).toISOString(),
          pushOn: false,
        });
      return structuredClone(inbox.phones);
    },
    removeMyPhone: async (orgId, phoneId) => {
      log("notifications.removeMyPhone", orgId, phoneId);
      inbox.phones ??= structuredClone(NO_PHONES);
      inbox.phones.devices = inbox.phones.devices.filter((d) => d.id !== phoneId);
      return structuredClone(inbox.phones);
    },
    memberPhones: async (orgId, userId) => {
      log("notifications.memberPhones", orgId, userId);
      return structuredClone(inbox.memberPhones?.[userId] ?? []);
    },
    revokeMemberPhone: async (orgId, userId, phoneId) => {
      log("notifications.revokeMemberPhone", orgId, userId, phoneId);
      inbox.memberPhones ??= {};
      inbox.memberPhones[userId] = (inbox.memberPhones[userId] ?? []).filter((p) => p.id !== phoneId);
      return structuredClone(inbox.memberPhones[userId]);
    },
  };
}
