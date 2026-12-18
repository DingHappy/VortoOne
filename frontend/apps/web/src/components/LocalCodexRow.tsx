import { Icon } from "@vortoone/ui";
import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { useOrg } from "./org-context";

/**
 * Local Codex (本机 Codex), one of the five workspaces of UI 2.0: a row of its own, in sight, where it used to sit in
 * More as "work sessions". It opens the Codex sessions on this Mac; the other tabs (an agent's sessions, OpenCode) are
 * the page's own. Shown only where it works: to the owner, in the desktop app on this Mac (`isLocalCodexOwner`).
 */
export function LocalCodexRow() {
  const { t } = useTranslation();
  const { org } = useOrg();
  const name = t("personalSessions.title");
  return (
    <Link
      to="/org/$orgId/codex-sessions"
      params={{ orgId: org.id }}
      search={{ source: "local" }}
      // Lit on every tab of the page, not only this one.
      activeOptions={{ includeSearch: false }}
      className="sidebar__item"
      title={name}
    >
      <Icon name="code" />
      <span className="sidebar__item-label">{name}</span>
    </Link>
  );
}
