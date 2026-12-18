/** The sidebar's collaboration area (UI 2.0 decision 4): its tabs, and which one an open page belongs to. */

export type SidebarTab = "channels" | "agents" | "people";
/** The sidebar's collaboration tabs (UI 2.0 decision 4), in their order. */
export const SIDEBAR_TABS: readonly SidebarTab[] = ["channels", "agents", "people"];
export const isSidebarTab = (v: unknown): v is SidebarTab => SIDEBAR_TABS.includes(v as SidebarTab);

/**
 * The tab an open page belongs to: a channel's; an agent's (its DM, its details, Team); a person's (their DM, Members).
 * `dmWith`: whom a DM channel is with, for a DM opened as a channel.
 */
export function tabOfPage(
  pathname: string,
  dmWith: (channelId: string) => "agent" | "person" | undefined,
): SidebarTab | null {
  // `/org/<id>/<page>/<what>/…`
  const [, , , page, what] = pathname.split("/");
  if (page === "c" && what) {
    const w = dmWith(what);
    return w === "agent" ? "agents" : w === "person" ? "people" : "channels";
  }
  if (page === "dm") return what === "agent" ? "agents" : what === "person" ? "people" : null;
  if (page === "agents" || page === "team") return "agents";
  if (page === "members") return "people";
  return null;
}
