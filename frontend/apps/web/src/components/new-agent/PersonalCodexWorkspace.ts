import type { TFunction } from "i18next";
import { createContext } from "react";

// Only the DM that verified local owner access can show its private project in the sidebar.
export const LocalCodexAgentId = createContext<string | undefined>(undefined);

export function codexWorkspaceLine(t: TFunction, project?: string | null) {
  return [
    "Codex",
    t("personalCodex.workspace.local"),
    project ? t("personalCodex.workspace.copy", { project }) : t("personalCodex.chatOnly"),
  ].join(" · ");
}
