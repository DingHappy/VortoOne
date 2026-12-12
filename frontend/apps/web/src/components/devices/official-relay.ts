import { createRequester, type FetchLike, type OrgSummary } from "@vortoone/client";
import { isLoopback } from "@vortoone/client/lib/server";

export const OFFICIAL_ACCOUNT = "https://account.vortotech.com/account";
export const OFFICIAL_REGISTER = "https://account.vortotech.com/register";

// A configured server retains its own invitation and role semantics.
export function needsInviteRoute(eligibleMacOwner: boolean, publicOrigin: boolean | undefined) {
  return eligibleMacOwner && publicOrigin === false;
}

export function isScopedInvitation(request?: {
  emails?: string[]; channelId?: string; channelIds?: string[]; roleIds?: string[]; agentIds?: string[]; exact?: boolean;
}) {
  return !!(request?.exact || request?.emails?.length || request?.channelId || request?.channelIds?.length ||
    request?.roleIds?.length || request?.agentIds?.length);
}

type Item = { id: string; name: string };
type InviteKind = "self" | "member";
type Device = Item & { email: string; kind: InviteKind };
export type Pairing = Device & { code: string };
export interface RelayState {
  enabled: boolean;
  status: "off" | "linking" | "connecting" | "online" | "offline" | "error";
  inviteExpiresAt: number;
  loginUrl: string;
  linkCode: string;
  error: string;
  channels: Item[];
  channelIds: string[];
  pending: Pairing[];
  devices: Device[];
}
export type RelayAction =
  | { action: "start"; channelIds: string[] }
  | { action: "approve" | "reject" | "revoke"; id: string }
  | { action: "invite"; kind: InviteKind }
  | { action: "stop" };

export const relayTitle = (zh: boolean) => zh ? "连接其他客户端" : "Connect other clients";

export function relayClient(
  org: Pick<OrgSummary, "id" | "role" | "deletion">,
  platform: string | null,
  origin: string,
  send: FetchLike = (url, init) => fetch(url, init),
) {
  if (org.deletion || org.role !== "owner" || platform !== "mac" || !isLoopback(origin)) return null;
  const request = createRequester({
    fetch: (url, init) => send(url, { ...init, cache: "no-store", mode: "same-origin", redirect: "error" }),
  });
  const path = `/api/app/organizations/${encodeURIComponent(org.id)}/official-relay`;
  return async (command?: RelayAction, signal?: AbortSignal, receiveInvite?: (invite: Invitation) => void) => {
    if (command?.action === "start" && !command.channelIds.length) throw new Error("No channels selected");
    // Keep the one-time secret out of query data, mutation results and error messages.
    const { url, ...state } = await request<RelayState & { url?: string }>(path, { json: command, signal });
    if (command?.action === "invite") {
      const invite = issuedInvitation(state, url, command.kind);
      if (!invite) throw new Error("Invalid invitation");
      receiveInvite?.(invite);
    }
    return state;
  };
}

export function relayPoll(state?: RelayState) {
  if (!state || state.status === "off") return false;
  return state.status === "linking" || state.status === "connecting" ? 2000 : 5000;
}

export function loginLink(state: RelayState) {
  return state.status === "linking" && state.linkCode.trim() &&
    state.loginUrl === "https://account.vortotech.com/connect/link" ? state.loginUrl : null;
}

export interface Invitation {
  kind: InviteKind;
  url: string;
  expires: number;
  localDeadline: number;
}

export function issuedInvitation(state: RelayState, url: string | undefined, kind: InviteKind, now = Date.now()): Invitation | null {
  if (!url || !/^https:\/\/account\.vortotech\.com\/connect\/h\/[A-Za-z0-9_-]+#invite=[A-Za-z0-9_-]{43}$/.test(url)) return null;
  const expires = state.inviteExpiresAt * 1000;
  if (state.status !== "online" || !Number.isFinite(expires) || expires <= now) return null;
  return { kind, url, expires, localDeadline: Math.min(expires, now + 600_000) };
}

export function invitationActive(state: RelayState | undefined, invite: Invitation | null, now = Date.now()) {
  return !!invite && state?.status === "online" && state.inviteExpiresAt * 1000 === invite.expires &&
    invite.localDeadline > now;
}

export function selectedChannels(channels: Item[], chosen: string[]) {
  return channels.filter(({ id }) => chosen.includes(id)).map(({ id }) => id);
}

export function pairingMatches(current: Pairing, checked: Pairing | null) {
  return !!current.code.trim() && !!current.email?.trim() && (current.kind === "self" || current.kind === "member") &&
    checked?.id === current.id && checked.code === current.code && checked.name === current.name &&
    checked.kind === current.kind && checked.email === current.email;
}
