import type { WorkbenchSession } from "@vortoone/client";
import { type ClipboardEvent, type KeyboardEvent, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { parseAnsi, stripAnsi } from "./ansi";
import { useWorkbench } from "./WorkbenchProvider";

export interface RawTerminalViewProps {
  session: WorkbenchSession;
}

function keyToAnsi(e: KeyboardEvent<HTMLDivElement>): string | null {
  if (e.metaKey) return null;
  if (e.ctrlKey) {
    const lower = e.key.toLowerCase();
    if (lower === "c") return "\x03";
    if (lower === "d") return "\x04";
    if (lower === "l") return "\x0c";
    if (lower === "z") return "\x1a";
    return null;
  }
  switch (e.key) {
    case "Enter":
      return "\r";
    case "Backspace":
      return "\x7f";
    case "Tab":
      return "\t";
    case "Escape":
      return "\x1b";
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
  const [copied, setCopied] = useState(false);

  const raw = ptyOutput[session.id] ?? "";
  const spans = useMemo(() => parseAnsi(raw), [raw]);

  // Load initial scrollback tail when attaching to this session.
  useEffect(() => {
    void loadPtyTail(session.id);
  }, [session.id, loadPtyTail]);

  // Auto-scroll to bottom on new PTY output.
  useEffect(() => {
    const el = screenRef.current;
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
  }, [raw]);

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

  const handleKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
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
          return (
            // biome-ignore lint/suspicious/noArrayIndexKey: ordered terminal output chunks
            <span key={idx} className={classes.length ? classes.join(" ") : undefined}>
              {span.text}
            </span>
          );
        })}
        <span className="wb-term__cursor" aria-hidden="true" />
      </div>
    </div>
  );
}
