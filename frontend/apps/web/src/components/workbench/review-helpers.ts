import type { WorkbenchAnnotation, WorkbenchAnnotationSide, WorkbenchDiffLine } from "@vortoone/client";

export interface PrimaryPane {
  sessionId: string | null;
  showDiff: boolean;
  showFiles?: boolean;
}

/** Diff, Files and the staging drawer all belong to the session the user was reviewing. */
export function selectPrimaryTab(previous: PrimaryPane, tab: string | null): PrimaryPane {
  if (tab === "diff") return { sessionId: previous.sessionId, showDiff: true };
  if (tab === "files") return { sessionId: previous.sessionId, showDiff: false, showFiles: true };
  return { sessionId: tab, showDiff: false };
}

export interface LineSelection {
  filePath: string;
  side: WorkbenchAnnotationSide;
  startLine: number;
  endLine: number;
  snippet: string;
}

/**
 * Updates the active diff line selection when clicking a diff row.
 * Shift+click on the same file and side expands the selection into a multi-line range.
 */
export function selectDiffLine(
  prev: LineSelection | null,
  filePath: string,
  line: WorkbenchDiffLine,
  shiftKey: boolean,
): LineSelection | null {
  const side: WorkbenchAnnotationSide = line.kind === "del" ? "old" : "new";
  const lineno = side === "old" ? line.old_lineno : line.new_lineno;
  if (lineno === null || lineno <= 0) return prev;

  const snippetLine = line.text.trim().slice(0, 160);
  if (shiftKey && prev && prev.filePath === filePath && prev.side === side) {
    const startLine = Math.min(prev.startLine, lineno);
    const endLine = Math.max(prev.endLine, lineno);
    const snippet =
      lineno >= prev.startLine
        ? [prev.snippet, snippetLine].filter(Boolean).join("\n")
        : [snippetLine, prev.snippet].filter(Boolean).join("\n");
    return {
      filePath,
      side,
      startLine,
      endLine,
      snippet: snippet.slice(0, 300),
    };
  }

  return {
    filePath,
    side,
    startLine: lineno,
    endLine: lineno,
    snippet: snippetLine,
  };
}

/** Counts unresolved (`open` or `sent`) annotations per file path for the diff file list. */
export function countAnnotationsByFile(annotations: WorkbenchAnnotation[]): Record<string, number> {
  const counts: Record<string, number> = {};
  for (const ann of annotations) {
    if (ann.status === "open" || ann.status === "sent") {
      counts[ann.file_path] = (counts[ann.file_path] ?? 0) + 1;
    }
  }
  return counts;
}

export interface ParsedPreviewUrl {
  valid: boolean;
  normalized: string;
  isLoopback: boolean;
}

/**
 * Validates URLs entered into the workbench BrowserToolPane.
 * Inline iframe rendering is intentionally restricted to loopback dev servers (`http://127.0.0.1:*` / `localhost`).
 */
export function parsePreviewUrl(raw: string): ParsedPreviewUrl {
  const trimmed = raw.trim();
  if (!trimmed) return { valid: false, normalized: "", isLoopback: false };
  const candidate = /^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//.test(trimmed) ? trimmed : `http://${trimmed}`;
  try {
    const url = new URL(candidate);
    if (url.protocol !== "http:" && url.protocol !== "https:") {
      return { valid: false, normalized: "", isLoopback: false };
    }
    const isLoopback =
      url.protocol === "http:" &&
      (url.hostname === "127.0.0.1" || url.hostname === "localhost" || url.hostname === "[::1]");
    return { valid: true, normalized: url.toString(), isLoopback };
  } catch {
    return { valid: false, normalized: "", isLoopback: false };
  }
}
