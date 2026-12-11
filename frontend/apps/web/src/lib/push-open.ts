import type { NotificationKind } from "@vortoone/client";
import { isWorkWaitingKind, type OpenTarget, ROUTINE_TROUBLE, WIDGET_NOTICES } from "@vortoone/client/lib/notifications";

/**
 * A notification's own address, `/org/<orgId>/notifications?open=<id>`, lands where a click on the same
 * notification in the inbox lands: the workspace reads it there, marks it read and goes where the inbox's "Abrir"
 * goes (`components/NotificationOpen.tsx`). The pure parts live here.
 */

/** What a push carries to find its notification again (the server's `data`, `packages/engine/src/push.ts`). */
export interface PushOpenData {
  orgId: string;
  notificationId: string;
  kind: string | null;
  channelId?: string;
  threadId?: string;
  approvalId?: string;
  missionId?: string;
  handoffId?: string;
  messageId?: string;
  /** A board's notice (ADR 0135), when the push names its board and widget. */
  dashboardId?: string;
  widgetId?: string;
  /** Whose notification it is: a browser signed in with several accounts opens it as theirs (ADR 0183). */
  user?: string;
  work?: boolean;
}

/** An id that can go in a path as it is: what the server makes (UUIDs), never a slash, a dot or a query. */
const ID = /^[A-Za-z0-9_-]{1,64}$/;
const isId = (value: unknown): value is string => typeof value === "string" && ID.test(value);

/** The query parameter the inbox reads to open one notification (`?open=<id>`). */
const PUSH_OPEN_PARAM = "open";

/** The `open` search value of the inbox's route (`validateSearch`): an id, or nothing. */
export function notificationsSearch(search: Record<string, unknown>): { open?: string; request?: string; work?: boolean } {
  const value = search[PUSH_OPEN_PARAM];
  if (isId(value)) return { open: value, ...(search.work === true && { work: true }) };
  return isId(search.request) ? { request: search.request } : {};
}

/**
 * Where a pushed notification goes when the notification itself can't be read (gone, or the server didn't
 * answer): the same places `openTarget` picks, from what the push carried. `null` = the inbox.
 */
export function fallbackTarget(data: PushOpenData): OpenTarget | null {
  const kind = data.kind;
  if (data.work || isWorkWaitingKind(kind)) return null;
  if (kind === "approval")
    return { to: "/org/$orgId/approvals", ...(data.approvalId ? { search: { open: data.approvalId } } : {}) };
  // A request is answered in People › Convites (ADR 0184). Someone who joined by an invitation (ADR 0090) opens a
  // conversation with them, from the notification (`openTarget`); a push names no person to talk to, so without it,
  // Members, where they now are.
  if (kind === "join_request") return { to: "/org/$orgId/settings/$section", params: { section: "invites" } };
  if (kind === "invitation_accepted") return { to: "/org/$orgId/settings/$section", params: { section: "members" } };
  // Settings › Computers is Devices now: its old address redirects there.
  if (kind === "machine_connected" || kind === "computer_ready")
    return { to: "/org/$orgId/settings/$section", params: { section: "computers" } };
  if (kind && ROUTINE_TROUBLE.has(kind as NotificationKind)) return { to: "/org/$orgId/routines" };
  // A board's notice (ADR 0135): its board with the widget open when the push names them, else the boards.
  if (kind && WIDGET_NOTICES.has(kind as NotificationKind))
    return data.dashboardId
      ? {
          to: "/org/$orgId/dashboards/$dashboardId",
          params: { dashboardId: data.dashboardId },
          ...(data.widgetId ? { search: { widget: data.widgetId } } : {}),
        }
      : { to: "/org/$orgId/dashboards" };
  // A help request's card may be in a DM, which a push can't tell from a channel (`/c/<dm id>` doesn't exist).
  if (kind === "browser_handoff") return null;
  const at = data.messageId ? { search: { m: data.messageId } } : {};
  if (data.threadId) return { to: "/org/$orgId/threads/$threadId", params: { threadId: data.threadId }, ...at };
  if (data.channelId) return { to: "/org/$orgId/c/$channelId", params: { channelId: data.channelId }, ...at };
  if (data.missionId) return { to: "/org/$orgId/threads", search: { tab: "missions" } };
  return null;
}
