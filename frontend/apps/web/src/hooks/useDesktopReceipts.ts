import { useEffect, useRef, type RefObject } from "react";
import { exchange, type Message } from "@/lib/desktop-guest";
import { acknowledgementRanges } from "@/lib/desktop-sync";

export function useDesktopReceipts(
  timeline: RefObject<HTMLDivElement | null>,
  rows: Message[],
  route: string,
  generation: string,
  channelId: string,
  memberId: string,
  enabled: boolean,
) {
  const progress = useRef(new Map<string, number>());
  useEffect(() => {
    progress.current = new Map();
  }, [route, generation, channelId, memberId, enabled]);

  useEffect(() => {
    const container = timeline.current;
    if (!enabled || !container || !channelId || !generation || !rows.length)
      return;
    const marks = progress.current;
    const room: Record<string, string> = memberId
      ? { channelId, memberId }
      : { channelId };
    let done = false;
    let timer: ReturnType<typeof setTimeout>;
    let checking = false,
      again = false;
    function schedule(delay = 100) {
      clearTimeout(timer);
      timer = setTimeout(() => void check(), delay);
    }
    function revisit() {
      schedule();
    }
    async function check() {
      if (!container || done) return;
      if (checking) {
        again = true;
        return;
      }
      checking = true;
      const visible = new Set<string>();
      if (!document.hidden && document.hasFocus()) {
        const rect = container.getBoundingClientRect();
        for (const el of container.querySelectorAll<HTMLElement>(
          "[data-saved-id]",
        )) {
          const bounds = el.getBoundingClientRect();
          const overlap =
            Math.min(bounds.bottom, rect.bottom) -
            Math.max(bounds.top, rect.top);
          if (overlap > 0 && overlap >= Math.min(32, bounds.height / 2))
            visible.add(el.dataset.savedId!);
        }
      }
      let failed = false;
      // A read includes delivery. Hidden windows acknowledge receipt only.
      for (const level of [2, 1]) {
        const op =
          (memberId ? "dm_" : "") + (level === 2 ? "read" : "delivered");
        const groups = acknowledgementRanges(
          rows,
          (m) =>
            (marks.get(m.id) ?? 0) < level &&
            (level === 1 || visible.has(m.id)),
        );
        for (const group of groups) {
          if (done) return;
          if (level === 2 && (document.hidden || !document.hasFocus())) break;
          try {
            const result = await exchange<{ ok: boolean }>(route, op, {
              ...room,
              firstMessageId: group[0]!,
              messageId: group.at(-1)!,
            });
            if (!result.ok) throw Error("receipt");
            for (const id of group)
              marks.set(id, Math.max(level, marks.get(id) ?? 0));
          } catch {
            failed = true;
            break;
          }
        }
      }
      checking = false;
      if (!done && (again || failed)) schedule(again ? 120 : 10000);
      again = false;
    }
    schedule(150);
    container.addEventListener("scroll", revisit, { passive: true });
    window.addEventListener("focus", revisit);
    window.addEventListener("resize", revisit);
    document.addEventListener("visibilitychange", revisit);
    return () => {
      done = true;
      clearTimeout(timer);
      container.removeEventListener("scroll", revisit);
      window.removeEventListener("focus", revisit);
      window.removeEventListener("resize", revisit);
      document.removeEventListener("visibilitychange", revisit);
    };
  }, [timeline, rows, route, generation, channelId, memberId, enabled]);
}
