import { useMe } from "@vortoone/client";
import { createFileRoute, Outlet, useMatch } from "@tanstack/react-router";
import { useEffect } from "react";
import { useTranslation } from "react-i18next";
import { NavDrawerProvider, NavScrim, NavToggle, useNavDrawer } from "@/components/NavDrawer";
import { requireUser } from "@/app/guards";
import { BootSplash } from "@/components/Sky";
import { WorkbenchProvider } from "@/components/workbench/WorkbenchProvider";
import { WorkbenchRail } from "@/components/workbench/WorkbenchRail";
import "@/components/workbench/workbench.css";
import { useServerLocale } from "@/i18n";
import { inDesktopApp } from "@/lib/desktop";
import { rememberSpace } from "@/lib/space-mode";

/**
 * Top-level Personal Tool Aggregation Space ("My Workbench", ADR-043).
 * Uses the authenticated workspace origin. Remote workspaces run hosted desks.
 */
export const Route = createFileRoute("/workbench")({
  beforeLoad: async ({ context, location }) => {
    const me = await requireUser(context, location.href);
    return { me };
  },
  component: WorkbenchLayout,
  pendingComponent: BootSplash,
});

function WorkbenchLayout() {
  const loaded = Route.useRouteContext();
  const me = useMe().data ?? loaded.me;

  useServerLocale(me.user);
  useEffect(() => {
    rememberSpace("workbench");
  }, []);

  return (
    <WorkbenchProvider key={me.user.id}>
      <NavDrawerProvider>
        <WorkbenchShell />
      </NavDrawerProvider>
    </WorkbenchProvider>
  );
}

function WorkbenchShell() {
  const { t } = useTranslation();
  const drawer = useNavDrawer();
  const match = useMatch({ from: "/workbench/$deskId", shouldThrow: false });

  return (
    <div className="wb-shell" data-desktop={inDesktopApp() || undefined}>
      <div className="wb-nav" {...drawer?.navProps}>
        <WorkbenchRail activeDeskId={match?.params.deskId} activeSessionId={match?.search.sessionId} />
      </div>
      <NavScrim />
      <div className="wb-content">
        {drawer?.compact && (
          <div className="wb-mobile-head">
            <NavToggle />
            <span>{t("workbench.space.personal")}</span>
          </div>
        )}
        <Outlet />
      </div>
    </div>
  );
}
