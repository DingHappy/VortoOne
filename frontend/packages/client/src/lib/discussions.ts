import type { DiscussionPlanAgent } from "../api/types";

/**
 * 发起结构化研讨时的人选规则（ADR-038 第 6 步），和后端核对的一致：作者 2～3 位；红队是角色为「评审」、
 * 能用团队工具、不是作者的；汇总人能用团队工具、不是红队（可以是作者）。不能参加的 agent 都不在候选里。
 */
export function discussionChoices(
  agents: DiscussionPlanAgent[],
  picked: { authors: string[]; critic: string; summarizer: string; question: string },
): { authors: DiscussionPlanAgent[]; critics: DiscussionPlanAgent[]; summarizers: DiscussionPlanAgent[]; ready: boolean } {
  const usable = agents.filter((agent) => !agent.reason);
  const critics = usable.filter((a) => a.role === "reviewer" && a.teamTools && !picked.authors.includes(a.handle));
  const summarizers = usable.filter((a) => a.teamTools && a.handle !== picked.critic);
  const known = new Set(usable.map((a) => a.handle));
  const ready =
    picked.question.trim().length > 0 &&
    picked.authors.length >= 2 &&
    picked.authors.length <= 3 &&
    new Set(picked.authors).size === picked.authors.length &&
    picked.authors.every((handle) => known.has(handle)) &&
    critics.some((a) => a.handle === picked.critic) &&
    summarizers.some((a) => a.handle === picked.summarizer);
  return { authors: usable, critics, summarizers, ready };
}
