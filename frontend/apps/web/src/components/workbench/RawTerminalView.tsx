import type { WorkbenchSession } from "@vortoone/client";
import { type ClipboardEvent, Fragment, type KeyboardEvent, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { parseAnsi, stripAnsi } from "./ansi";
import { useWorkbench } from "./WorkbenchProvider";

export interface RawTerminalViewProps {
  session: WorkbenchSession;
}

const FN_KEYS: Record<string, string> = {
  F1: "\x1bOP",
  F2: "\x1bOQ",
  F3: "\x1bOR",
  F4: "\x1bOS",
  F5: "\x1b[15~",
  F6: "\x1b[17~",
  F7: "\x1b[18~",
  F8: "\x1b[19~",
  F9: "\x1b[20~",
  F10: "\x1b[21~",
  F11: "\x1b[23~",
  F12: "\x1b[24~",
};

function keyToAnsi(e: KeyboardEvent<HTMLDivElement>): string | null {
  if (e.metaKey) return null;
  if (e.ctrlKey && !e.altKey) {
    const lower = e.key.toLowerCase();
    if (lower.length === 1 && lower >= "a" && lower <= "z") {
      return String.fromCharCode(lower.charCodeAt(0) - 96);
    }
    if (e.key === "[") return "\x1b";
    if (e.key === "\\") return "\x1c";
    if (e.key === "]") return "\x1d";
    return null;
  }
  if (e.altKey && !e.ctrlKey) {
    if (e.key === "ArrowLeft") return "\x1bb";
    if (e.key === "ArrowRight") return "\x1bf";
    if (e.key === "Backspace") return "\x1b\x7f";
    if (e.key.length === 1) return `\x1b${e.key}`;
    return null;
  }
  if (e.key in FN_KEYS) return FN_KEYS[e.key] ?? null;
  switch (e.key) {
    case "Enter":
      return "\r";
    case "Backspace":
      return "\x7f";
    case "Delete":
      return "\x1b[3~";
    case "Tab":
      return e.shiftKey ? "\x1b[Z" : "\t";
    case "Escape":
      return "\x1b";
    case "Home":
      return "\x1b[H";
    case "End":
      return "\x1b[F";
    case "PageUp":
      return "\x1b[5~";
    case "PageDown":
      return "\x1b[6~";
    case "ArrowUp":
      return "\x1b[A";
    case "ArrowDown":
      return "\x1b[B";
    case "ArrowRight":
      return "\x1b[C";
    case "ArrowLeft":
      return "\x1b[D";
    default:
      return e.key.length === 1 ? e.key : null;
  }
}

export function RawTerminalView({ session }: RawTerminalViewProps) {
  const { t } = useTranslation();
  const { socket, ptyOutput, loadPtyTail, clearPtyOutput } = useWorkbench();
  const screenRef = useRef<HTMLDivElement | null>(null);
  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const [copied, setCopied] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [matchCursor, setMatchCursor] = useState(0);

  const raw = ptyOutput[session.id] ?? "";
  const spans = useMemo(() => parseAnsi(raw), [raw]);

  const normalizedQuery = searchOpen ? searchQuery.trim() : "";
  const search = useMemo(() => {
    if (!normalizedQuery) return null;
    // Search the visible text once. A match can cover several ANSI styles.
    const text = spans.map((span) => span.text).join("");
    const escaped = normalizedQuery.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const hits = [...text.matchAll(new RegExp(escaped, "giu"))];
    let offset = 0;
    let hitIndex = 0;
    const parts = spans.map((span) => {
      const end = offset + span.text.length;
      const segments: Array<{ text: string; hitIdx: number | null }> = [];
      while (offset < end) {
        const hit = hits[hitIndex];
        if (!hit || hit.index >= end) {
          segments.push({ text: text.slice(offset, end), hitIdx: null });
          offset = end;
          break;
        }
        if (hit.index > offset) segments.push({ text: text.slice(offset, hit.index), hitIdx: null });
        const until = hit.index + hit[0].length;
        segments.push({ text: text.slice(Math.max(offset, hit.index), Math.min(end, until)), hitIdx: hitIndex });
        offset = Math.min(until, end);
        if (until <= end) hitIndex++;
      }
      return segments;
    });
    return { parts, total: hits.length };
  }, [spans, normalizedQuery]);
  const totalMatches = search?.total ?? 0;

  const activeMatchIndex = totalMatches > 0 ? ((matchCursor % totalMatches) + totalMatches) % totalMatches : 0;

  // Load initial scrollback tail when attaching to this session.
  useEffect(() => {
    void loadPtyTail(session.id);
  }, [session.id, loadPtyTail]);

  // Auto-scroll to bottom on new PTY output when not actively searching scrollback.
  useEffect(() => {
    if (normalizedQuery) return;
    const el = screenRef.current;
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
  }, [raw, normalizedQuery]);

  // Scroll current match into view when navigating search results.
  useEffect(() => {
    if (!normalizedQuery || totalMatches === 0) return;
    const mark = screenRef.current?.querySelector('[data-current="true"]');
    if (mark && typeof mark.scrollIntoView === "function") {
      mark.scrollIntoView({ block: "center" });
    }
  }, [normalizedQuery, totalMatches, activeMatchIndex]);

  // Sync terminal cols/rows on resize.
  useEffect(() => {
    const el = screenRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver((entries) => {
      const rect = entries[0]?.contentRect;
      if (!rect) return;
      const cols = Math.max(40, Math.floor((rect.width - 32) / 7.8));
      const rows = Math.max(12, Math.floor((rect.height - 24) / 18.75));
      socket.resizePty(session.id, cols, rows);
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [session.id, socket]);

  const openSearch = () => {
    setSearchOpen(true);
    requestAnimationFrame(() => searchInputRef.current?.focus());
  };

  const handleKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "f") {
      e.preventDefault();
      openSearch();
      return;
    }
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "v") return;
    if (e.metaKey && e.key.toLowerCase() === "c") return;
    if (e.ctrlKey && e.key.toLowerCase() === "c") {
      e.preventDefault();
      socket.interruptSession(session.id);
      return;
    }
    const seq = keyToAnsi(e);
    if (seq !== null) {
      e.preventDefault();
      socket.sendPtyInput(session.id, seq);
    }
  };

  const handlePaste = (e: ClipboardEvent<HTMLDivElement>) => {
    const text = e.clipboardData.getData("text");
    if (!text) return;
    e.preventDefault();
    socket.sendPtyInput(session.id, text);
  };

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(stripAnsi(raw));
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // Clipboard unavailable.
    }
  };

  return (
    <div className="wb-term">
      <div className="wb-term__bar">
        <span>{t("workbench.session.terminalHint")}</span>
        <div className="wb-term__actions">
          <button type="button" className="wb-term__btn" onClick={openSearch}>
            {t("workbench.terminalSearch.button")}
          </button>
          <button
            type="button"
            className="wb-term__btn"
            onClick={() => socket.interruptSession(session.id)}
          >
            {t("workbench.session.terminalCtrlC")}
          </button>
          <button
            type="button"
            className="wb-term__btn"
            onClick={() => clearPtyOutput(session.id)}
          >
            {t("workbench.session.terminalClear")}
          </button>
          <button type="button" className="wb-term__btn" onClick={() => void handleCopy()}>
            {copied ? t("workbench.session.terminalCopied") : t("workbench.session.terminalCopy")}
          </button>
        </div>
      </div>

      {searchOpen && (
        <div className="wb-term__search">
          <input
            ref={searchInputRef}
            type="text"
            className="wb-term__search-input"
            value={searchQuery}
            onChange={(e) => {
              setSearchQuery(e.target.value);
              setMatchCursor(0);
            }}
            onKeyDown={(e) => {
              if (e.key === "Escape") {
                setSearchOpen(false);
                screenRef.current?.focus();
              } else if (e.key === "Enter") {
                e.preventDefault();
                setMatchCursor((c) => (e.shiftKey ? c - 1 : c + 1));
              }
            }}
            placeholder={t("workbench.terminalSearch.placeholder")}
            aria-label={t("workbench.terminalSearch.placeholder")}
          />
          <span style={{ color: "var(--muted)", fontFamily: "var(--font-mono)" }}>
            {totalMatches > 0
              ? t("workbench.terminalSearch.matches", { current: activeMatchIndex + 1, total: totalMatches })
              : t("workbench.terminalSearch.noMatches")}
          </span>
          <button
            type="button"
            className="wb-term__btn"
            disabled={totalMatches === 0}
            onClick={() => setMatchCursor((c) => c - 1)}
          >
            ↑
          </button>
          <button
            type="button"
            className="wb-term__btn"
            disabled={totalMatches === 0}
            onClick={() => setMatchCursor((c) => c + 1)}
          >
            ↓
          </button>
          <button
            type="button"
            className="wb-term__btn"
            onClick={() => {
              setSearchOpen(false);
              setSearchQuery("");
              screenRef.current?.focus();
            }}
          >
            ×
          </button>
        </div>
      )}

      {/* biome-ignore lint/a11y/noNoninteractiveTabindex: interactive PTY terminal emulator surface */}
      <div
        ref={screenRef}
        className="wb-term__screen"
        tabIndex={0}
        role="textbox"
        aria-multiline="true"
        aria-label={session.title}
        onKeyDown={handleKeyDown}
        onPaste={handlePaste}
      >
        {spans.map((span, idx) => {
          const classes: string[] = [];
          if (span.bold) classes.push("wb-ansi-bold");
          if (span.dim) classes.push("wb-ansi-dim");
          if (span.underline) classes.push("wb-ansi-underline");
          if (span.fg) classes.push(`wb-ansi-fg-${span.fg}`);
          const cls = classes.length ? classes.join(" ") : undefined;

          const parts = search?.parts[idx];
          if (!parts) {
            return (
              // biome-ignore lint/suspicious/noArrayIndexKey: ordered terminal output chunks
              <span key={idx} className={cls}>
                {span.text}
              </span>
            );
          }

          return (
            // biome-ignore lint/suspicious/noArrayIndexKey: ordered terminal output chunks
            <span key={idx} className={cls}>
              {parts.map((part, pIdx) =>
                part.hitIdx === null ? (
                  // biome-ignore lint/suspicious/noArrayIndexKey: search highlight segment
                  <Fragment key={pIdx}>{part.text}</Fragment>
                ) : (
                  <mark
                    // biome-ignore lint/suspicious/noArrayIndexKey: search highlight segment
                    key={pIdx}
                    className="wb-ansi-match"
                    data-current={part.hitIdx === activeMatchIndex ? "true" : undefined}
                  >
                    {part.text}
                  </mark>
                ),
              )}
            </span>
          );
        })}
        <span className="wb-term__cursor" aria-hidden="true" />
      </div>
    </div>
  );
}
