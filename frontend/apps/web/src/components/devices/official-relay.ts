import { createRequester, type FetchLike, type OrgSummary } from "@vortoone/client";
import { isLoopback } from "@vortoone/client/lib/server";

export const OFFICIAL_ACCOUNT = "https://account.vortoone.com/account";
export const OFFICIAL_REGISTER = "https://account.vortoone.com/register";
const LINK_PAGE = "https://account.vortoone.com/connect/link";
const LEGACY_LINK_PAGE = "https://account.vortotech.com/connect/link";

// Owners on the host can always choose a one-time link, even with a custom address configured.
export function needsInviteRoute(eligibleDesktopOwner: boolean, canInvite: boolean) {
  return eligibleDesktopOwner && canInvite;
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
  /** Older installations offer only manually approved device pairing. */
  directReady?: boolean;
  /** Negotiated with the connected account service. Absent on older hosts. */
  workspaceSignup?: boolean;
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
  | { action: "invite_direct"; kind: "member"; channelIds: string[] }
  | { action: "cancel_invite" }
  | { action: "stop" };

export const relayTitle = (zh: boolean) => zh ? "连接其他客户端" : "Connect other clients";

export function relayClient(
  org: Pick<OrgSummary, "id" | "role" | "deletion">,
  platform: string | null,
  origin: string,
  send: FetchLike = (url, init) => fetch(url, init),
) {
  if (org.deletion || org.role !== "owner" || (platform !== "mac" && platform !== "windows") || !isLoopback(origin)) return null;
  const request = createRequester({
    fetch: (url, init) => send(url, { ...init, cache: "no-store", mode: "same-origin", redirect: "error" }),
  });
  const path = `/api/app/organizations/${encodeURIComponent(org.id)}/official-relay`;
  return async (command?: RelayAction, signal?: AbortSignal, receiveInvite?: (invite: Invitation) => void) => {
    if ((command?.action === "start" || command?.action === "invite_direct") && !command.channelIds?.length)
      throw new Error("No channels selected");
    if (command?.action === "invite_direct" && command.kind !== "member") throw new Error("Invalid invitation kind");
    // Keep the one-time secret out of query data, mutation results and error messages.
    const { url, ...state } = await request<RelayState & { url?: string }>(path, { json: command, signal });
    if (command?.action === "invite" || command?.action === "invite_direct") {
      if (command.action === "invite_direct" && (!canInviteDirect(state) ||
        command.channelIds.length !== state.channelIds.length ||
        !state.channelIds.every((id) => command.channelIds.includes(id)))) {
        throw new Error("Direct invitation unavailable");
      }
      const invite = command.action === "invite_direct"
        ? issuedDirectInvitation(state, url)
        : issuedInvitation(state, url, command.kind);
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
  // Only the browser confirmation page uses the new domain. Leave the host's relay URL intact.
  if (state.loginUrl !== LEGACY_LINK_PAGE && state.loginUrl !== LINK_PAGE) return null;
  return state.status === "linking" && /^[a-zA-Z0-9]{10}$/.test(state.linkCode)
    ? `${LINK_PAGE}#code=${state.linkCode}` : null;
}

/** Don't issue links when the owner can't review the complete set of shared channels. */
export function canInviteDirect(state: RelayState) {
  return state.directReady === true && state.enabled && state.status === "online" && !state.error &&
    state.channelIds.length > 0 && state.channelIds.every((id) => state.channels.some((row) => row.id === id));
}

/** Only a live, explicitly supported one-time member invite can offer registration. */
export const canRegisterFromInvite = (state: RelayState) => state.workspaceSignup === true && canInviteDirect(state);

export interface Invitation {
  kind: InviteKind;
  url: string;
  expires: number;
  localDeadline: number;
}

export function issuedInvitation(state: RelayState, url: string | undefined, kind: InviteKind, now = Date.now()): Invitation | null {
  if (!url || !/^https:\/\/account\.vortotech\.com\/connect\/h\/[A-Za-z0-9_-]+#invite=[A-Za-z0-9_-]{43}$/.test(url)) return null;
  return timedInvitation(state, url, kind, now);
}

/** Instant membership uses a distinct public landing page and a type-2 token, never a device-pairing URL. */
export function issuedDirectInvitation(state: RelayState, url: string | undefined, now = Date.now()): Invitation | null {
  if (!url || !canInviteDirect(state)) return null;
  const token = /^https:\/\/vortoone\.com\/join\/[0-9a-f]{32}#invite=([A-Za-z0-9_-]{43})$/.exec(url)?.[1];
  if (!token || atob(token.replaceAll("-", "+").replaceAll("_", "/") + "=").charCodeAt(0) !== 2) return null;
  return timedInvitation(state, url, "member", now);
}

function timedInvitation(state: RelayState, url: string, kind: InviteKind, now: number): Invitation | null {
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

/** An unselected existing channel, even one named "Welcome", must never be shared implicitly. */
export function firstLinkAction(channels: Item[], chosen: string[], welcomeName: string) {
  const selected = selectedChannels(channels, chosen);
  if (selected.length) return { action: "start" as const, channelIds: selected };
  const existing = new Set(channels.map((channel) => channel.name.toLowerCase()));
  let name = welcomeName;
  for (let i = 2; existing.has(name.toLowerCase()); i++) name = `${welcomeName}-${i}`;
  return { action: "create" as const, name, link: true };
}

export function pairingMatches(current: Pairing, checked: Pairing | null) {
  return !!current.code.trim() && !!current.email?.trim() && (current.kind === "self" || current.kind === "member") &&
    checked?.id === current.id && checked.code === current.code && checked.name === current.name &&
    checked.kind === current.kind && checked.email === current.email;
}
