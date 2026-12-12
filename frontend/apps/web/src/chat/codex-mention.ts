import type { Agent } from "@vortoone/client";
import { tokenizeBody } from "./body";

type Target = Pick<Agent, "id" | "handle" | "personalCodex" | "canTalk">;

// A one-off choice never follows a switched, ambiguous or removed mention.
export function codexMention<T extends Target>(text: string, roster: T[], people: { handle: string }[]) {
  if (!text.includes("@")) return;
  const handles = new Set(tokenizeBody(text).flatMap(t => t.type === "mention" ? [t.handle.toLowerCase()] : []));
  if (handles.size !== 1 || people.some(person => handles.has(person.handle.toLowerCase()))) return;
  const matches = roster.filter(a => handles.has(a.handle.toLowerCase()));
  if (matches.length === 1 && matches[0]?.personalCodex && matches[0].canTalk !== false) return matches[0];
}

export function withCodexHandle(text: string, target: Target) {
  // Only rewrite the selected handle in prose, never quoted code, emails or other names.
  return text.replace(/```[\s\S]*?```|`[^`\n]+`|(?<![\p{L}\p{N}_@.\-])@([a-zA-Z0-9][a-zA-Z0-9_-]{1,31})(?![\p{L}\p{N}_@-]|\.[\w.-])/gu,
    (match, handle?: string) => handle?.toLowerCase() === target.handle.toLowerCase() ? `@${target.handle}` : match);
}

export function addMention(text: string, handle: string) {
  if (tokenizeBody(text).some(t => t.type === "mention" && t.handle.toLowerCase() === handle.toLowerCase())) return text;
  return `${text}${text && !/\s$/.test(text) ? " " : ""}@${handle} `;
}
