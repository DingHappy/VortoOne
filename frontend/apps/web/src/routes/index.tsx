import { meQuery } from "@vortoone/client";
import { landingFor } from "@vortoone/client/lib/guards";
import { createFileRoute, redirect } from "@tanstack/react-router";
import { guest, localDesktop } from "@/lib/desktop-guest";
import { readLastSpace } from "@/lib/space-mode";
import { showWorkspace } from "@/lib/start";
import { STORAGE_KEYS, storage } from "@/lib/storage";

/**
 * Entry point: signed in, the last organization (opened anew: where the person chose, ADR 0108) or onboarding;
 * signed out, sign-in (the landing page is its own site, `LANDING_URL`). `?open=password`
 * (the desktop app's "Add a password") opens the add-a-password dialog in the workspace (`?account=password`).
 * `?open=devices` goes to device settings, and `?open=ai` opens the AI connections tab.
 */
export const Route = createFileRoute("/")({
  validateSearch: (search: Record<string, unknown>): { open?: "password" | "devices" | "ai" } =>
    search.open === "password" || search.open === "devices" || search.open === "ai"
      ? { open: search.open } : {},
  beforeLoad: async ({ context, search, preload }) => {
    const me = await context.queryClient.ensureQueryData(meQuery(context.api));
    if (!me)
      throw redirect({ to: "/login", ...(search.open ? { search: { redirect: `/?open=${search.open}` } } : {}) });
    if (!preload && !search.open && localDesktop() && me.organizations.some(org => org.role === "owner")) {
      const recent = await guest("list").catch(() => null);
      if (recent?.active && recent.workspaces.some(w => w.route === recent.active && w.paired))
        throw redirect({ to: "/desktop/join" });
    }
    const landing = landingFor(me, storage.get(STORAGE_KEYS.lastOrg));
    if ("to" in landing) throw redirect({ to: landing.to });
    if (search.open === "devices") {
      throw redirect({
        to: "/org/$orgId/settings/$section",
        params: { orgId: landing.orgId, section: "devices" },
      });
    }
    if (search.open === "ai") {
      throw redirect({
        to: "/org/$orgId/settings/$section",
        params: { orgId: landing.orgId, section: "usage" },
        search: { executors: 1 },
      });
    }
    if (search.open === "password") {
      throw redirect({ to: "/org/$orgId", params: { orgId: landing.orgId }, search: { account: "password" } as never });
    }
    // ADR-043: remember last visited space; brand-new users default to My Workbench (`/workbench`).
    if (readLastSpace() === "workbench") {
      throw redirect({ to: "/workbench" });
    }
    if (!preload) showWorkspace(null);
    throw redirect({ to: "/org/$orgId", params: { orgId: landing.orgId } });
  },
});
