const UUID = "[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}";
const SESSION_CHANNEL = new RegExp(`^codexdm_(${UUID})_(${UUID})$`);

export const DEFAULT_CODEX_SESSION = "default";

/** A link naming an explicit session must never silently fall back to the original conversation. */
export function codexSessionSearch(value: unknown): { sessionId?: string } {
  if (value === undefined) return {};
  return { sessionId: typeof value === "string" ? value : "invalid" };
}

/** Copied message links use the channel ID, even when the browser hasn't opened that DM before. */
export function personalCodexDmForChannel(channelId: string): { agentId: string; sessionId: string } | undefined {
  const match = SESSION_CHANNEL.exec(channelId);
  if (match?.[1] && match[2]) return { agentId: match[1], sessionId: match[2] };
}
