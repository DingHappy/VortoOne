/**
 * Files sent in a team channel or a DM between people. A message carries each one as
 * `[📎 name](vorto-artifact://chatt_…)` in its text, the form the iPhone writes, so both apps read the same message.
 * A file opens only through the conversation it was sent to (the server checks that, and who can read it).
 */

/** A team channel (`ch_…`) or a DM between people (`pd_…`): the conversations that share files. */
const CONVERSATION_ID = /^(ch|pd)_[a-f0-9]{32}$/;
const ATTACHMENT_LINK = /^vorto-artifact:\/\/(chatt_[a-f0-9]{32})$/;

export function sharesFiles(channelId: string): boolean {
  return CONVERSATION_ID.test(channelId);
}

/** The link a message carries for a file: its name kept to what a Markdown link's words can hold. */
export function attachmentLink(id: string, name: string): string {
  return `[📎 ${name.replace(/[[\]\n\r]/g, " ").trim() || id}](vorto-artifact://${id})`;
}

/** The file a link names, or null when it names none of these. */
export function channelAttachmentId(href: string): string | null {
  return ATTACHMENT_LINK.exec(href)?.[1] ?? null;
}
