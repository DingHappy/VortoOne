import type { Me } from "@vortoone/client";
import { STORAGE_KEYS, storage } from "./storage";

export type SpaceMode = "workbench" | "enterprise";

/**
 * Resolves the default top-level space for an authenticated user (ADR-043):
 * - Remembers the last space the user explicitly visited (`workbench` or `enterprise`).
 * - Defaults brand-new users (no stored preference) to `workbench` ("My Workbench").
 */
export function preferredSpace(stored: string | null | undefined): SpaceMode {
  return stored === "enterprise" ? "enterprise" : "workbench";
}

export function readLastSpace(): SpaceMode {
  return preferredSpace(storage.get(STORAGE_KEYS.lastSpace));
}

export function rememberSpace(mode: SpaceMode): void {
  storage.set(STORAGE_KEYS.lastSpace, mode);
}

/** Picks the best enterprise organization ID to switch into from My Workbench. */
export function resolveEnterpriseOrgId(
  me: Pick<Me, "organizations"> | null | undefined,
  lastOrg: string | null | undefined,
): string | null {
  const orgs = me?.organizations ?? [];
  if (orgs.length === 0) return null;
  if (lastOrg && orgs.some((o) => o.id === lastOrg)) return lastOrg;
  return orgs[0]?.id ?? null;
}
