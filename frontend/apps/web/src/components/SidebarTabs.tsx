import { TabPanel, Tabs } from "@vortoone/ui";
import { useEffect, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { isSidebarTab, SIDEBAR_TABS, type SidebarTab } from "@/lib/sidebar-tab";
import { STORAGE_KEYS, storage } from "@/lib/storage";
import { type Activity, ActivityDot } from "./ActivityDot";
import "./sidebar-tabs.css";

export type { SidebarTab };

/**
 * The chosen tab: the open page's, else the one last chosen, remembered for each person in each workspace. Opening a
 * channel, an agent or a person from elsewhere chooses its tab, as a click would, also when the tab chosen since is
 * another (agent A's DM, a click on Channels, then agent B's). `pathname`: the open page; `pageTab`: its tab, if any.
 */
export function useSidebarTab(
  userId: string,
  orgId: string,
  pathname: string,
  pageTab: SidebarTab | null,
): [SidebarTab, (tab: SidebarTab) => void] {
  const key = `${STORAGE_KEYS.sidebarTab}.${userId}.${orgId}`;
  const stored = (): SidebarTab => {
    const v = storage.get(key);
    return isSidebarTab(v) ? v : "channels";
  };
  const [state, setState] = useState(() => ({ key, pathname, page: pageTab, tab: pageTab ?? stored() }));
  // Another workspace (the sidebar stays mounted), another page, or the page's tab once known (a DM opened as a
  // channel, before the DMs load).
  if (state.key !== key || state.pathname !== pathname || state.page !== pageTab) {
    setState({ key, pathname, page: pageTab, tab: pageTab ?? (state.key === key ? state.tab : stored()) });
  }
  useEffect(() => storage.set(state.key, state.tab), [state.key, state.tab]);
  return [state.tab, (tab) => setState((s) => ({ ...s, tab }))];
}

/**
 * The collaboration area (UI 2.0 decision 4): "Channels | Agents | Members", one at a time, under the main assistant.
 * A tab not chosen shows a dot while something there is new (`activity`). `actions`: the chosen tab's own buttons, what
 * its header had (create, its options), at the bar's end.
 */
export function SidebarTabs({
  value,
  onValueChange,
  labels,
  activity,
  actions,
  panels,
}: {
  value: SidebarTab;
  onValueChange: (tab: SidebarTab) => void;
  labels: Record<SidebarTab, string>;
  activity: Partial<Record<SidebarTab, Activity>>;
  actions?: ReactNode;
  panels: Record<SidebarTab, ReactNode>;
}) {
  const { t } = useTranslation();
  return (
    <div className="sidebar__tabs">
      <Tabs
        variant="segmented"
        value={value}
        onValueChange={onValueChange}
        label={t("sidebarTabs.label")}
        items={SIDEBAR_TABS.map((tab) => {
          const dot = tab === value ? undefined : activity[tab];
          return {
            value: tab,
            label: (
              <>
                {labels[tab]}
                {dot && <ActivityDot activity={dot} />}
              </>
            ),
          };
        })}
      >
        {actions ? <div className="sidebar__tabs-acts">{actions}</div> : null}
        {SIDEBAR_TABS.map((tab) => (
          <TabPanel key={tab} value={tab}>
            {panels[tab]}
          </TabPanel>
        ))}
      </Tabs>
    </div>
  );
}
