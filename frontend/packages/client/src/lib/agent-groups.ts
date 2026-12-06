import type { AgentGroup } from "../api/types";

/** The group an agent is in, if any. */
export const groupOf = (groups: readonly AgentGroup[] | undefined, agentId: string) =>
  groups?.find((g) => g.agentIds.includes(agentId));

/**
 * `items` (agents, or rows that carry one) by group (ADR 0083): each group in the workspace's order with its items in
 * the group's, and the items in no group as they came. A group's agents missing from `items` are skipped.
 */
export function agentSections<T>(
  items: readonly T[],
  groups: readonly AgentGroup[] | undefined,
  idOf: (item: T) => string,
): { ungrouped: T[]; groups: { group: AgentGroup; items: T[] }[] } {
  const byId = new Map(items.map((item) => [idOf(item), item]));
  const placed = new Set<string>();
  const sections = (groups ?? []).map((group) => ({
    group,
    items: group.agentIds.flatMap((id) => {
      const item = byId.get(id);
      if (item === undefined || placed.has(id)) return [];
      placed.add(id);
      return [item];
    }),
  }));
  return { ungrouped: items.filter((item) => !placed.has(idOf(item))), groups: sections };
}
