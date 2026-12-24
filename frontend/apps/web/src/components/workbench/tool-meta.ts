import type { WorkbenchSessionState, WorkbenchToolInfo } from "@vortoone/client";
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
  const cleaned = fullPath.replaceAll("\\", "/").replace(/\/+$/, "");
  if (!cleaned) return "";
  const parts = cleaned.split("/");
  return parts[parts.length - 1] || cleaned;
}

/** Keep blocked tools distinct from missing executables and an unconfigured model. */
export function toolStatusKey(tool: WorkbenchToolInfo) {
  if (tool.status === "shell_disabled") return "workbench.tabs.toolShellDisabled";
  if (!tool.policyAllowed) return "workbench.tabs.toolBlocked";
  if (tool.status === "ready") return "workbench.tabs.toolReady";
  if (tool.status === "cli_missing") return "workbench.tabs.toolMissing";
  return tool.tool_id === "builtin" ? "workbench.tabs.toolSetup" : "workbench.tabs.toolUnavailable";
}

export function fileLanguage(path: string): string {
  const file = path.split("/").pop()?.toLowerCase() ?? "";
  if (file === "dockerfile") return file;
  const ext = file.slice(file.lastIndexOf(".") + 1);
  return file.includes(".") && /^(?:[a-z0-9+#]{1,8})$/.test(ext) && !["txt", "log", "csv", "rst"].includes(ext) ? ext : "";
}
