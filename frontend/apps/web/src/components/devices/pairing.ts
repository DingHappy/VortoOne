import type { ConnectLinkState, DeviceJoinRequest } from "@vortoone/client";
import type { Platform } from "@vortoone/client/lib/machines";
import { appPairsWith, pairLink } from "@vortoone/client/lib/server";

export type JoinedComputer = { machineId?: string; name?: string; request?: DeviceJoinRequest };

export function pairedComputer(
  state: ConnectLinkState | undefined,
  approved: JoinedComputer | null,
): JoinedComputer | null {
  if (approved) return approved;
  return state?.status === "joined" ? { machineId: state.machineId } : null;
}

/** macOS is the only Desktop build that registers the system pairing link. */
export function installedAppPairLink(platform: Platform, origin: string, code: string): string | null {
  return platform === "mac" && appPairsWith(origin) ? pairLink(origin, code) : null;
}
