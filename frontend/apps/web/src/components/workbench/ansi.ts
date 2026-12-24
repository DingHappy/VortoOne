/**
 * Lightweight zero-dependency ANSI SGR parser for interactive PTY output (ADR-043 PR-4).
 * Strips non-SGR control/OSC sequences and splits text into styled spans mapped to semantic classes.
 */

export interface AnsiSpan {
  text: string;
  fg?: string;
  bg?: string;
  bold?: boolean;
  dim?: boolean;
  underline?: boolean;
}

const ANSI_FG: Record<number, string> = {
  30: "black",
  31: "red",
  32: "green",
  33: "yellow",
  34: "blue",
  35: "magenta",
  36: "cyan",
  37: "white",
  90: "bright-black",
  91: "bright-red",
  92: "bright-green",
  93: "bright-yellow",
  94: "bright-blue",
  95: "bright-magenta",
  96: "bright-cyan",
  97: "bright-white",
};

const ANSI_BG: Record<number, string> = {
  40: "black",
  41: "red",
  42: "green",
  43: "yellow",
  44: "blue",
  45: "magenta",
  46: "cyan",
  47: "white",
  100: "bright-black",
  101: "bright-red",
  102: "bright-green",
  103: "bright-yellow",
  104: "bright-blue",
  105: "bright-magenta",
  106: "bright-cyan",
  107: "bright-white",
};

// Strip OSC sequences (e.g. window title `\x1b]0;...\x07` or ST `\x1b\\`) and non-SGR CSI cursor controls.
// biome-ignore lint/suspicious/noControlCharactersInRegex: intentional terminal escape parser
const OSC_RE = /\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)/g;
// biome-ignore lint/suspicious/noControlCharactersInRegex: intentional terminal escape parser
const NON_SGR_CSI_RE = /\x1b\[[0-9;?]*[A-LN-Za-ln-z]/g;
// biome-ignore lint/suspicious/noControlCharactersInRegex: intentional terminal escape parser
const SGR_TOKEN_RE = /\x1b\[([0-9;]*)m/g;

/** Normalizes carriage-return overwrites (`\r` not followed by `\n`) and strips OSC/non-SGR escapes. */
export function cleanTerminalText(raw: string): string {
  const stripped = raw
    .replace(OSC_RE, "")
    .replace(NON_SGR_CSI_RE, "")
    .replace(/\r\n/g, "\n");
  // Resolve inline `\r` progress overwrites per line.
  const lines = stripped.split("\n").map((line) => {
    const parts = line.split("\r");
    return parts.length > 1 ? (parts[parts.length - 1] ?? "") : line;
  });
  return lines.join("\n");
}

/** Parses PTY output containing ANSI SGR sequences into renderable spans. */
export function parseAnsi(raw: string): AnsiSpan[] {
  const cleaned = cleanTerminalText(raw);
  const spans: AnsiSpan[] = [];
  let fg: string | undefined;
  let bg: string | undefined;
  let bold = false;
  let dim = false;
  let underline = false;
  let lastIndex = 0;

  SGR_TOKEN_RE.lastIndex = 0;
  for (let match = SGR_TOKEN_RE.exec(cleaned); match !== null; match = SGR_TOKEN_RE.exec(cleaned)) {
    if (match.index > lastIndex) {
      spans.push({
        text: cleaned.slice(lastIndex, match.index),
        ...(fg ? { fg } : {}),
        ...(bg ? { bg } : {}),
        ...(bold ? { bold: true } : {}),
        ...(dim ? { dim: true } : {}),
        ...(underline ? { underline: true } : {}),
      });
    }
    const rawParams = match[1] ?? "";
    const codes = rawParams === "" ? [0] : rawParams.split(";").map((n) => Number.parseInt(n || "0", 10));
    for (const code of codes) {
      if (code === 0) {
        fg = undefined;
        bg = undefined;
        bold = false;
        dim = false;
        underline = false;
      } else if (code === 1) {
        bold = true;
      } else if (code === 2) {
        dim = true;
      } else if (code === 4) {
        underline = true;
      } else if (code === 22) {
        bold = false;
        dim = false;
      } else if (code === 24) {
        underline = false;
      } else if (code === 39) {
        fg = undefined;
      } else if (code === 49) {
        bg = undefined;
      } else if (ANSI_FG[code]) {
        fg = ANSI_FG[code];
      } else if (ANSI_BG[code]) {
        bg = ANSI_BG[code];
      }
    }
    lastIndex = SGR_TOKEN_RE.lastIndex;
  }

  if (lastIndex < cleaned.length) {
    spans.push({
      text: cleaned.slice(lastIndex),
      ...(fg ? { fg } : {}),
      ...(bg ? { bg } : {}),
      ...(bold ? { bold: true } : {}),
      ...(dim ? { dim: true } : {}),
      ...(underline ? { underline: true } : {}),
    });
  }

  return spans;
}

/** Strips all ANSI sequences to plain text (e.g. for Copy output). */
export function stripAnsi(raw: string): string {
  return cleanTerminalText(raw).replace(SGR_TOKEN_RE, "");
}
