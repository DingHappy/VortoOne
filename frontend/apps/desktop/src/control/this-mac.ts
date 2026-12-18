/**
 * Pairing this computer with a workspace (the device-code sign-in its runner starts) and the tools a new pairing
 * turns on here.
 */

import type { RunnerTools } from "@vortoone/adapters/machine-protocol";
import { ControlError } from "./client";
import { homeServer } from "./server";
import {
  type DesktopStore,
  type Home,
  isPairedHome,
  isRefusedHome,
  isUnpairedHome,
  pairedHomes,
  type Snapshot,
} from "./store";

/** `userCode`: the site confirms it (`/machines/device/{code}/confirm`); null when already connected. */
export interface ThisMacConnect {
  userCode: string | null;
}

const orgOf = (h: Home) => h.status?.org?.id;

/**
 * Starts the runner's device-code sign-in with `origin` for `orgId` and resolves with its code, which whoever pairs
 * confirms with their session (the site, or the app's own windows through `site_fetch`); null when already connected.
 * Once paired, a new home gets `tools` (the pairing sheet's choices) over the open defaults.
 */
export async function connect(
  {
    store,
    codeTimeoutMs = 20_000,
    onPaired,
    tools = {},
  }: {
    store: DesktopStore;
    /** How long to wait for the runner's code. */
    codeTimeoutMs?: number;
    /** The site confirmed a pairing it asked for (the workspace's name): its agents work while the app runs. */
    onPaired?(org: string): void;
    tools?: Partial<PairTools>;
  },
  orgId: string,
  origin: string,
): Promise<ThisMacConnect> {
  const homes = store.getSnapshot().homes;
  const same = homes.filter((h) => isPairedHome(h) && orgOf(h) === orgId && homeServer(h) === origin);
  if (same.some((h) => !isRefusedHome(h))) return { userCode: null };
  // Refused by this organization: its own home, so it comes back as the same computer. Else a home left
  // unpaired by an earlier try, or a new one.
  const back = same[0]?.homeId;
  const homeId = back ?? homes.find(isUnpairedHome)?.homeId ?? (await store.addHome());

  const code = new Promise<string>((resolve, reject) => {
    const timer = setTimeout(() => {
      off();
      reject(new Error("timeout"));
    }, codeTimeoutMs);
    const off = store.onEvent((id, event) => {
      if (id !== homeId) return;
      if (event.kind === "pair.code") {
        clearTimeout(timer);
        off();
        resolve(event.userCode);
      } else if (event.kind === "pair.failed") {
        clearTimeout(timer);
        off();
        reject(new Error(event.code));
      }
    });
  });
  // A home that comes back keeps the access its runner kept.
  void whenPaired(store, homeId, back ? null : tools, onPaired);
  try {
    await store.request(homeId, { type: "pair.start", server: origin });
  } catch (err) {
    if (err instanceof ControlError && err.code === "already_paired") return { userCode: null };
    throw err;
  }
  return { userCode: await code };
}

/** What the pairing sheets offer agents on this computer; folders come later, in Preferences. */
export type PairTools = Pick<RunnerTools, "claude" | "codex" | "commands"> & { browser: boolean };
const PAIR_TOOLS = ["claude", "codex", "commands", "browser"] as const;

/** Claude Code and Codex as a runner here found them (they are for the whole computer); null before any runner said. */
export const toolsFound = (snap: Snapshot, homeId?: string) =>
  (snap.homes.find((h) => h.homeId === homeId) ?? snap.homes.find((h) => h.status?.executors))?.status?.executors ??
  null;

/**
 * A new pairing's tools, open (ADR 0165): commands on; Claude Code, Codex and the browser as the other workspaces here
 * have them (they are for the whole computer), else all three on. Claude Code and Codex are on whether or not a runner
 * found them yet: one installed later (Prepare this Mac, or by the person) then works, instead of the site saying it
 * is turned off here.
 */
export function pairTools(snap: Snapshot, homeId?: string): PairTools {
  const others = pairedHomes(snap).find((h) => h.homeId !== homeId)?.access?.tools;
  const base = others ?? { claude: true, codex: true, browser: true };
  return { claude: !!base.claude, codex: !!base.codex, commands: true, browser: !!base.browser };
}

/** A new home's first tools: `chosen` (the pairing sheet's switches) over `pairTools`. */
async function firstTools(store: DesktopStore, homeId: string, chosen: Partial<PairTools> = {}) {
  await store.refresh(homeId);
  const tools = { ...pairTools(store.getSnapshot(), homeId), ...chosen };
  for (const tool of PAIR_TOOLS) {
    await store.request(homeId, { type: "tools.set", tool, on: tools[tool] }).catch(() => {});
  }
}

/**
 * The tools as Preferences › Tools shows them: Claude Code, Codex and the browser, one switch each for every
 * organization here. Commands are each organization's own (`home.access.tools.commands`): here, on when all have them.
 */
export function toolsHere(homes: readonly Home[]): { tools: RunnerTools } {
  const known = homes.filter((h) => h.access);
  const tools = known[0]?.access?.tools ?? { claude: false, codex: false, commands: false, browser: false };
  return { tools: { ...tools, commands: known.length > 0 && known.every((h) => h.access?.tools.commands) } };
}

/** The line that installs each coding CLI, shown under its row while it isn't found. */
export const CLI_INSTALL = {
  claude: "npm i -g @anthropic-ai/claude-code",
  codex: "npm i -g @openai/codex",
} as const;

/**
 * Once the pairing is confirmed, the new organization's first tools (`chosen` over the defaults; null for a home that
 * comes back, which keeps its own), then `onDone` with the workspace's name.
 */
export function whenPaired(
  store: DesktopStore,
  homeId: string,
  chosen: Partial<PairTools> | null,
  onDone?: (org: string) => void,
) {
  const off = store.onEvent((id, event) => {
    if (id !== homeId || (event.kind !== "pair.done" && event.kind !== "pair.failed")) return;
    off();
    if (event.kind !== "pair.done") return;
    if (chosen) void firstTools(store, homeId, chosen);
    onDone?.(event.org.name);
  });
  // A code nobody confirms expires; stop listening well after.
  setTimeout(off, 30 * 60_000);
}
