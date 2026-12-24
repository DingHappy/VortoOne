import { useMe } from "@vortoone/client";
import { createFileRoute, Outlet, useMatch } from "@tanstack/react-router";
import { useEffect } from "react";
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
 * Runs against the local Desktop Sidecar when advertised by Tauri, or same-origin local server.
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
  const deskMatch = useMatch({ from: "/workbench/$deskId", shouldThrow: false });

  useServerLocale(me.user);
  useEffect(() => {
    rememberSpace("workbench");
  }, []);

  return (
    <WorkbenchProvider>
      <div className="wb-shell" data-desktop={inDesktopApp() || undefined}>
        <WorkbenchRail activeDeskId={deskMatch?.params.deskId} />
        <Outlet />
      </div>
    </WorkbenchProvider>
  );
}
