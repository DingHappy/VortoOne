/**
 * Builds the collage slot list for a channel avatar.
 * Multi-member channels (2–4 members) always use a 2×2 four-grid so tiles stay
 * square and two-member channels never render as skinny side-by-side strips:
 * - 1 member:  [A] (single full square)
 * - 2 members: [A, B, null, null] (top-left + top-right in four-grid)
 * - 3 members: [A, B, C, null] (four-grid with subtle empty fourth slot)
 * - 4 members: [A, B, C, D] (full four-grid)
 */
export function buildCollageSlots<T>(tiles: readonly T[]): (T | null)[] {
  const capped = tiles.slice(0, 4);
  if (capped.length <= 1) return [...capped];
  if (capped.length === 2) return [capped[0] ?? null, capped[1] ?? null, null, null];
  if (capped.length === 3) return [capped[0] ?? null, capped[1] ?? null, capped[2] ?? null, null];
  return [capped[0] ?? null, capped[1] ?? null, capped[2] ?? null, capped[3] ?? null];
}
