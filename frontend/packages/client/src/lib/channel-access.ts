import type { Agent, ChannelInput } from "../api/types";

/** Who may join a channel (ADR 0125): anyone in the workspace, only who is added, or the people of some roles. */
export type ChannelAccessMode = "public" | "private" | "roles";
export interface ChannelAccess {
  mode: ChannelAccessMode;
  roleIds: string[];
}

type Visible = { visibility: string; audienceRoleIds?: readonly string[]; department?: boolean; seenAsAdmin?: boolean };

const limited = (c: Visible) => c.visibility === "private" && (c.department === true || (c.audienceRoleIds?.length ?? 0) > 0);

export const accessOf = (c: Visible): ChannelAccess => ({
  mode: c.visibility === "public" ? "public" : limited(c) ? "roles" : "private",
  roleIds: limited(c) ? [...(c.audienceRoleIds ?? [])] : [],
});

/** "Departamentos ou cargos" needs a role picked before it means anything. */
export const accessValid = (a: ChannelAccess) => a.mode !== "roles" || a.roleIds.length > 0;

/** What the server takes for it; a public channel drops its roles on its own. */
export const accessInput = (a: ChannelAccess): Pick<ChannelInput, "visibility" | "audienceRoleIds"> =>
  a.mode === "public"
    ? { visibility: "public" }
    : { visibility: "private", audienceRoleIds: a.mode === "roles" ? a.roleIds : [] };

/**
 * Whether I may join a channel I see and am not in: public, limited to roles, which the server shows only to their
 * people, or any for an administrator (ADR 0151).
 */
export const joinable = (c: Visible & { isMember: boolean }) =>
  !c.isMember && (c.visibility === "public" || limited(c) || c.seenAsAdmin === true);

type ChannelAgent = Pick<Agent, "handle" | "channelJoinable">;

export const isMainChannelAgent = (agent: Pick<Agent, "channelJoinable"> | undefined) =>
  agent?.channelJoinable === true;

/** Only explicit workspace or private assistant markers confer this navigation role. */
export const isCoordinationAssistant = (agent: Pick<Agent, "channelJoinable" | "assistantKind"> | null | undefined) =>
  agent != null && (isMainChannelAgent(agent) || agent.assistantKind === "main" || agent.assistantKind === "personal");

/** Creation and subsequent invitations must agree. Model availability is checked again at send time. */
export const canJoinLocalChannel = (agent: Pick<Agent,
  "supportsMemberPolicy" | "canTalk" | "joinsTeamChannels" | "harnessId" | "localSubscription" |
  "personalCodex" | "writesCode" | "channelJoinable" | "assistantKind"
>) => agent.supportsMemberPolicy === true && agent.canTalk === true && agent.joinsTeamChannels !== false &&
  !isCoordinationAssistant(agent) && !agent.harnessId && !agent.localSubscription && !agent.personalCodex && !agent.writesCode;

export const mainChannelMentionAliases = ["assistant", "VortoOne"] as const;

/** A joined specialist's exact handle takes precedence over a main-assistant alias. */
export function channelAliasAgent<A extends ChannelAgent>(handle: string, enrolled: readonly A[]): A | undefined {
  const key = handle.toLowerCase();
  if (!mainChannelMentionAliases.some((alias) => alias.toLowerCase() === key)) return undefined;
  return enrolled.find((agent) => !isMainChannelAgent(agent) && agent.handle.toLowerCase() === key)
    ?? enrolled.find(isMainChannelAgent);
}

export function mainChannelMentionHandle(enrolled: readonly ChannelAgent[]): string | undefined {
  return mainChannelMentionAliases.find((handle) => isMainChannelAgent(channelAliasAgent(handle, enrolled)));
}
