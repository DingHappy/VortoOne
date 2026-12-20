import type { Message } from "./desktop-guest";

export type Page = {
  messages: Message[];
  more: boolean;
  cursor?: string;
  delta?: boolean;
};

export type Notice = {
  route: string;
  generation: string;
  type: "dm_changed" | "channel_changed";
  channelId: string;
  memberId?: string;
  previousCursor?: string;
  page?: Page;
};

type Room = {
  route: string;
  generation: string;
  channel: string;
  peer: string;
};

export function validPage(page: Page | undefined): page is Page {
  return (
    !!page &&
    typeof page.delta === "boolean" &&
    typeof page.cursor === "string" &&
    /^[0-9a-f]{32}$/.test(page.cursor) &&
    typeof page.more === "boolean" &&
    Array.isArray(page.messages) &&
    page.messages.length <= 50 &&
    page.messages.every(
      (m) =>
        m &&
        typeof m.id === "string" &&
        typeof m.author === "string" &&
        typeof m.mine === "boolean" &&
        typeof m.createdAt === "string" &&
        typeof m.text === "string",
    )
  );
}

export function pushedPage(room: Room, cursor: string, notice?: Notice) {
  if (
    notice &&
    cursor &&
    room.generation &&
    notice.generation === room.generation &&
    notice.route === room.route &&
    notice.channelId === room.channel &&
    (notice.memberId ?? "") === room.peer &&
    notice.type === (room.peer ? "dm_changed" : "channel_changed") &&
    notice.previousCursor === cursor &&
    validPage(notice.page) &&
    notice.page.delta
  )
    return notice.page;
}

export function mergePage(old: Message[], page: Page) {
  if (page.delta === false) return page.messages;
  if (page.delta) {
    if (!page.messages.length) return old;
    // Move local send acknowledgements to their authoritative position in the stream.
    const incoming = new Map(page.messages.map((m) => [m.id, m]));
    return [...old.filter((m) => !incoming.has(m.id)), ...incoming.values()];
  }
  const cut = old.findIndex((m) => m.id === page.messages[0]?.id);
  return cut > 0 ? [...old.slice(0, cut), ...page.messages] : page.messages;
}

export type Outgoing = { text: string; clientId: string };

export function prepareSend(
  previous: Outgoing | undefined,
  draft: string,
): Outgoing {
  const text = draft.trim();
  return previous?.text === text
    ? previous
    : { text, clientId: crypto.randomUUID() };
}
