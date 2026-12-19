import type { BatchInviteResult } from "@vortoone/client";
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
