import type { ControlJob, ControlStatus } from "@vortoone/adapters/runner-control";

export interface TrayInput {
  running: boolean;
  status?: ControlStatus | null;
  jobs: readonly ControlJob[];
}

/** A home that is signed in to an organization (unpaired homes are a sign-in in progress). */
export const isPaired = (h: TrayInput) => h.status?.paired === true;

/** Connected and listening for work. */
const isOnline = (h: TrayInput) => h.running && h.status?.connection === "online";

/** This Mac's portrait: any organization paused → paused; any online → online. */
export function macStateOf(homes: readonly TrayInput[]): "online" | "paused" | "offline" {
  const paired = homes.filter(isPaired);
  if (paired.some((h) => h.status?.paused.paused)) return "paused";
  return paired.some(isOnline) ? "online" : "offline";
}
