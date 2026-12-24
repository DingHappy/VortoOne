import type { WorkbenchSessionState } from "@vortoone/client";
import type { ChipTone, IconName } from "@vortoone/ui";

export function toolIcon(toolId: string): IconName {
  switch (toolId) {
    case "claude-code":
      return "executorClaude";
    case "codex":
      return "executorCodex";
    case "gemini-cli":
      return "bolt";
    case "antigravity":
      return "layers";
    case "opencode":
    case "cursor-agent":
      return "code";
    case "qwen-code":
    case "deepseek-harness":
      return "brainAgent";
    case "pi":
      return "bolt";
    case "aider":
      return "gitPull";
    case "goose":
      return "plug";
    case "builtin":
    case "vorto-assistant":
      return "agent";
    case "terminal":
      return "codeBlock";
    case "browser":
      return "globe";
    default:
      return "plug";
  }
}

export function sessionStateTone(state: WorkbenchSessionState): ChipTone {
  switch (state) {
    case "running":
    case "queued":
      return "info";
    case "finished":
      return "done";
    case "waiting_user":
    case "quota_limited":
    case "failed":
    case "cancelled":
      return "waiting";
    default:
      return "neutral";
  }
}

export function sessionStateKey(state: WorkbenchSessionState):
  | "workbench.session.statusIdle"
  | "workbench.session.statusRunning"
  | "workbench.session.statusWaiting"
  | "workbench.session.statusRateLimited"
  | "workbench.session.statusError"
  | "workbench.session.statusDone" {
  switch (state) {
    case "running":
    case "queued":
      return "workbench.session.statusRunning";
    case "waiting_user":
      return "workbench.session.statusWaiting";
    case "quota_limited":
      return "workbench.session.statusRateLimited";
    case "failed":
    case "cancelled":
      return "workbench.session.statusError";
    case "finished":
      return "workbench.session.statusDone";
    default:
      return "workbench.session.statusIdle";
  }
}

/** Formats a folder path down to its short basename for rail subtitles. */
export function shortPath(fullPath: string | null | undefined): string {
  if (!fullPath) return "";
  const cleaned = fullPath.replace(/\/+$/, "");
  if (!cleaned) return "";
  const parts = cleaned.split("/");
  return parts[parts.length - 1] || cleaned;
}
