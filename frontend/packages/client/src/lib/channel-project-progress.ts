import type { ActiveRun, ChannelProjectWork } from "../api/types";

type Run = Pick<ActiveRun, "channelId" | "threadId" | "agentId" | "projectWork">;

// The channel shows all its assignments. Inside a topic, keep unrelated work out of view.
export function channelProjectRows(runs: readonly Run[], channel: string, thread?: string) {
  const visible = new Map<number, ChannelProjectWork & { agentId: string }>();
  for (const { channelId, threadId, agentId, projectWork } of runs) {
    if (channelId !== channel || (thread && thread !== threadId) || !projectWork) continue;
    visible.set(projectWork.issueNumber, { ...projectWork, agentId });
  }
  return [...visible.values()];
}
