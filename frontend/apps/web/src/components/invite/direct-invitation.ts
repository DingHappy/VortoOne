import type { BatchInviteResult, RemoteAccessStatus } from "@vortoone/client";
import { inviteLinkDestination } from "@vortoone/client/lib/invite-start";

/** The workspace server accepts roles at invitation time. Other access is configured after joining. */
export const directGrants = (roleIds: string[]) => ({ roleIds, channelIds: [], agentIds: [] });

/** A successful batch row contains a link for the inviter to hand over. It has no mail-delivery receipt. */
export function directInviteReceipt(result: BatchInviteResult, origin: string) {
  if (result.status !== "invited") return { email: result.email, status: result.status, url: null };
  const destination = inviteLinkDestination(result.url, origin);
  if (!destination || !/^\/invite\/[^/]+$/.test(new URL(destination.url).pathname))
    return { email: result.email, status: "unavailable" as const, url: null };
  if (destination.local) return { email: result.email, status: "local" as const, url: null };
  return { email: result.email, status: "ready" as const, url: destination.url };
}

/** Only a server origin belongs in this field, never an invitation secret or a local DDNS preview. */
export function selfHostedOrigin(value: string): string | null {
  const raw = value.trim();
  if (!/^https:\/\/[^/?#@\\\s]+\/?$/i.test(raw)) return null;
  const destination = inviteLinkDestination(raw);
  if (!destination || destination.local) return null;
  const { origin, port } = new URL(destination.url);
  return port === "0" ? null : origin;
}

/** Older servers disclose only a configured flag. Their mobile endpoint can differ from the invite origin. */
export function addressForInvite(
  remote: Pick<RemoteAccessStatus, "mode" | "tunnelRunning" | "inviteOrigin">,
  configured?: boolean,
) {
  if (remote.inviteOrigin) {
    const origin = selfHostedOrigin(remote.inviteOrigin);
    return origin ? { state: "ready" as const, origin } : { state: "check" as const };
  }
  if (remote.inviteOrigin === undefined && configured) return { state: "ready" as const, origin: null };
  if (configured || remote.tunnelRunning || remote.mode !== "off") return { state: "check" as const };
  return { state: "enter" as const };
}
