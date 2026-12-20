import type { Message } from "@vortoone/client";
import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { guest } from "@/lib/desktop-guest";
import { updateReceipts, type Receipts } from "@/lib/desktop-sync";

type Result = { receipts: Receipts };

function inView(row: HTMLElement, viewport: DOMRect) {
  const box = row.getBoundingClientRect();
  const height = Math.min(box.bottom, viewport.bottom, window.innerHeight) - Math.max(box.top, viewport.top, 0);
  return (
    height > 0 &&
    height >= Math.min(32, box.height / 2) &&
    Math.min(box.right, viewport.right, window.innerWidth) > Math.max(box.left, viewport.left, 0)
  );
}

/** The native owner's team timeline. Agent receipts and the conversation's unread marker are independent. */
export function useHostReceipts(
  timeline: RefObject<HTMLElement | null>,
  channelId: string | undefined,
  rows: Message[],
  viewerId: string,
) {
  const [counts, setCounts] = useState<Receipts>({});
  const progress = useRef(new Map<string, number>());
  // Keep the long wait running when unrelated timeline content changes.
  const { mineKey, incoming } = useMemo(() => {
    const mine: string[] = [];
    const incoming = new Set<string>();
    if (channelId) {
      for (const m of rows) {
        if (
          m.channelId !== channelId ||
          m.local ||
          m.threadId ||
          m.meta?.threadStart ||
          m.agentRunId ||
          m.author.type !== "person" ||
          !m.author.id
        )
          continue;
        if (m.author.id === viewerId) mine.push(m.id);
        else incoming.add(m.id);
      }
    }
    return { mineKey: mine.slice(-50).join(","), incoming };
  }, [channelId, rows, viewerId]);

  useEffect(() => {
    progress.current.clear();
    setCounts((old) => (Object.keys(old).length ? {} : old));
  }, [channelId, viewerId]);

  useEffect(() => {
    if (!channelId || !mineKey) return;
    const mine = mineKey.split(",");
    const controller = new AbortController();
    const { signal } = controller;
    let timer: ReturnType<typeof setTimeout>;
    async function watch(prior?: Receipts) {
      try {
        const fields = prior ? { channelId, mine, wait: true, prior } : { channelId, mine };
        const result = await guest<Result>("host-receipts", fields, signal);
        if (!result.receipts) throw Error("receipts");
        if (signal.aborted) return;
        setCounts((old) => {
          const next = updateReceipts(old, { messages: [], more: false, receipts: result.receipts });
          return mine.some((id) => next[id]?.read !== old[id]?.read || next[id]?.delivered !== old[id]?.delivered)
            ? next
            : old;
        });
        // The prior snapshot closes the gap between the first read and the server starting its watch.
        timer = setTimeout(() => void watch(result.receipts), 0);
      } catch {
        if (!signal.aborted) timer = setTimeout(() => void watch(), 15000);
      }
    }
    timer = setTimeout(() => void watch(), 0);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [channelId, mineKey, viewerId]);

  useEffect(() => {
    const container = timeline.current;
    if (!channelId || !container || !incoming.size) return;
    const marks = progress.current;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: ReturnType<typeof setTimeout>;
    let busy = false;
    let again = false;
    function revisit() {
      clearTimeout(timer);
      timer = setTimeout(() => void report(), 120);
    }
    async function report() {
      if (signal.aborted || !container) return;
      if (busy) {
        again = true;
        return;
      }
      const delivered: string[] = [],
        read: string[] = [];
      const viewport = !document.hidden && document.hasFocus() ? container.getBoundingClientRect() : null;
      // Check the committed list, not the query cache. Thread markers and failed rows have no matching read id.
      for (const row of container.querySelectorAll<HTMLElement>("[data-message-id][data-read-id]")) {
        const id = row.dataset.messageId;
        if (!id || row.dataset.readId !== id || !incoming.has(id) || marks.get(id) === 2) continue;
        if (viewport && inView(row, viewport)) read.push(id);
        else if (!marks.has(id)) delivered.push(id);
      }
      if (!delivered.length && !read.length) return;
      busy = true;
      const batch = { delivered: delivered.slice(0, 50), read: read.slice(0, 50) };
      try {
        await guest<Result>("host-receipts", { channelId, ...batch }, signal);
        if (signal.aborted) return;
        for (const id of batch.delivered) marks.set(id, 1);
        for (const id of batch.read) marks.set(id, 2);
        if (again || delivered.length > 50 || read.length > 50) revisit();
      } catch {
        clearTimeout(timer);
        if (!signal.aborted) timer = setTimeout(() => void report(), 15000);
      } finally {
        busy = again = false;
      }
    }
    revisit();
    container.addEventListener("scroll", revisit, { passive: true });
    window.addEventListener("focus", revisit);
    window.addEventListener("resize", revisit);
    document.addEventListener("visibilitychange", revisit);
    return () => {
      controller.abort();
      clearTimeout(timer);
      container.removeEventListener("scroll", revisit);
      window.removeEventListener("focus", revisit);
      window.removeEventListener("resize", revisit);
      document.removeEventListener("visibilitychange", revisit);
    };
  }, [timeline, channelId, incoming]);
  return channelId ? counts : undefined;
}
