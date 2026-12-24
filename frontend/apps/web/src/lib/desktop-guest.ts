import { createRequester, type IssuePriority, type IssueStatus } from "@vortoone/client";
import { isLoopback } from "@vortoone/client/lib/server";
import { inDesktopApp } from "@/lib/desktop";

export type Workspace = {
  route: string;
  name: string;
  state: string;
  paired: boolean;
  tasks?: boolean;
  dm: boolean;
  delta: boolean;
  generation: string;
  receipts: boolean;
  outboxVersion: number;
  pending: number;
  storageError: boolean;
  code: string;
};
export type Snapshot = {
  active: string;
  workspaces: Workspace[];
  version: string;
  notice?: import("./desktop-sync").Notice;
};
export type Item = { id: string; name: string; mine?: boolean };
export type Pending = {
  op: "send" | "dm_send";
  channelId: string;
  memberId?: string;
  clientId: string;
  createdAt: string;
  text: string;
  failed?: boolean;
};
export type OutboxView = {
  items: Pending[];
  version: number;
  channels: Item[];
  members: Record<string, Item[]>;
};
export type Message = {
  clientId?: string;
  id: string;
  author: string;
  text: string;
  createdAt: string;
  mine: boolean;
};
export type Invitation = { route: string; invite: string };

// Remote members use the negotiated desktop protocol. These IDs and actions
// belong to the selected host, never to this computer's local organization.
export type GuestAction = "start" | "submit" | "return" | "accept" | "comment" | "criterion";
type GuestActor = { id: string; type: "person" | "agent"; name: string };
export type GuestTask = {
  id: string;
  number: number;
  title: string;
  status: IssueStatus;
  priority: IssuePriority;
  dueDate: string | null;
  createdBy: GuestActor;
  assignedBy: GuestActor | null;
  assignee: GuestActor | null;
  createdAt: string;
  updatedAt: string;
  actions: GuestAction[];
};
export type GuestTaskList = { tasks: GuestTask[]; viewerId: string; before?: string };
export type GuestTaskDetail = {
  viewerId: string;
  task: GuestTask & {
    description: string;
    criteria: { id: string; text: string; done: boolean; hidden?: boolean }[];
  };
  comments: { id: string; author: GuestActor; text: string; createdAt: string }[];
};

export function localDesktop() {
  return inDesktopApp() && isLoopback(location.origin);
}

export function parseGuestInvitation(value: string): Invitation | null {
  const match =
    /^(?:https:\/\/vortoone\.com\/join\/|https:\/\/account\.vorto(?:one|tech)\.com\/connect\/h\/|vortoone(?:-preview)?:\/\/join\/)([a-f0-9]{32})#invite=([A-Za-z0-9_-]{43})$/.exec(
      value.trim(),
    );
  if (!match?.[1] || !match[2]) return null;
  const encoded = match[2].replace(/-/g, "+").replace(/_/g, "/") + "=";
  const raw = atob(encoded);
  return raw.length === 32 && raw.charCodeAt(0) <= 2 && btoa(raw) === encoded
    ? { route: match[1], invite: match[2] }
    : null;
}

const send = createRequester({
  fetch: (url, init) =>
    fetch(url, {
      ...init,
      mode: "same-origin",
      cache: "no-store",
      redirect: "error",
    }),
});
export async function guest<T = Snapshot>(
  action: string,
  fields: Record<string, unknown> = {},
  signal?: AbortSignal,
) {
  if (!localDesktop()) throw Error("local");
  const result = await send<T & { problem?: string }>(
    "/api/app/desktop/guest",
    { json: { action, ...fields }, signal },
  );
  if (result.problem) throw Error(result.problem);
  return result;
}

export async function exchange<T>(
  route: string,
  op: string,
  fields: Record<string, string> = {},
  signal?: AbortSignal,
) {
  return (
    await guest<{ result: T }>("request", { route, request: { op, ...fields } }, signal)
  ).result;
}
