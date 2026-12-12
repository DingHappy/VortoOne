import type { MentionEvidenceSource, Message } from "../api/types";

const PREFIX = "personal-proxy:";

export function proxyPersonId(author: Message["author"]): string | null {
  if (author.type !== "agent" || !author.id?.startsWith(PREFIX)) return null;
  const personId = author.id.slice(PREFIX.length);
  return personId || null;
}

interface PersonalProxy {
  onBehalfOfUserId: string;
  onBehalfOfName?: string;
  workRef: string;
  recordedAt: string;
  source: MentionEvidenceSource;
}

export function personalProxyOf(message: Pick<Message, "author" | "meta" | "channelId">): PersonalProxy | null {
  const personId = proxyPersonId(message.author);
  const meta = message.meta?.personalProxy;
  if (!personId || !meta || typeof meta !== "object") return null;
  const { onBehalfOfUserId, onBehalfOfName, workRef, recordedAt, source } = meta as Partial<PersonalProxy>;
  if (onBehalfOfUserId !== personId || typeof workRef !== "string" || !workRef ||
      typeof recordedAt !== "string" || !Number.isFinite(Date.parse(recordedAt)) ||
      !source || source.channelId !== message.channelId ||
      typeof source.messageId !== "string" || !source.messageId ||
      (source.threadId != null && typeof source.threadId !== "string")) return null;
  return {
    onBehalfOfUserId,
    ...(typeof onBehalfOfName === "string" && { onBehalfOfName }),
    workRef, recordedAt, source,
  };
}
