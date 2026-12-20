import type { Message } from "./desktop-guest";

export type Page = {
  messages: Message[];
  receipts?: Receipts;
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

export type Receipt = { delivered: number; read: number };
export type Receipts = Record<string, Receipt>;

export function updateReceipts(previous: Receipts, page: Page) {
  const next = page.delta === false ? ({} as Receipts) : { ...previous };
  for (const [id, r] of Object.entries(page.receipts ?? {})) {
    if (
      !r ||
      !Number.isSafeInteger(r.delivered) ||
      !Number.isSafeInteger(r.read) ||
      r.read < 0 ||
      r.read > r.delivered ||
      r.delivered < 0
    )
      continue;
    const last = previous[id];
    next[id] = {
      delivered: Math.max(last?.delivered ?? 0, r.delivered),
      read: Math.max(last?.read ?? 0, r.read),
    };
  }
  return next;
}

export function receiptLabel(
  receipt: Receipt | undefined,
  dm: boolean,
  t: (zh: string, en: string) => string,
) {
  if (!receipt?.delivered) return t("主机已保存", "Saved on host");
  if (dm)
    return receipt.read ? t("已读", "Read") : t("对方已收到", "Delivered");
  const reached = t(
    `${receipt.delivered} 人已收到`,
    `Delivered to ${receipt.delivered}`,
  );
  return receipt.read
    ? reached + t(` · ${receipt.read} 人已读`, ` · Read by ${receipt.read}`)
    : reached;
}

// Only acknowledge runs that actually exist in this rendered timeline. A visible
// row must never imply that older, unloaded messages were received.
export function acknowledgementRanges(
  rows: Message[],
  include: (row: Message) => boolean,
) {
  const result: string[][] = [];
  let current: string[] = [];
  for (const row of rows) {
    if (
      row.mine ||
      row.text === "[此消息未同步]" ||
      row.text.endsWith("…[已截断]") ||
      !include(row)
    ) {
      current = [];
      continue;
    }
    if (!current.length || current.length === 50) {
      current = [];
      result.push(current);
    }
    current.push(row.id);
  }
  return result;
}
