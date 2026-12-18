import { Tabs } from "@vortoone/ui";
import { useNavigate } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { useOrg } from "./org-context";

/**
 * Schedule (UI 2.0 decision 2): Calendar and Routines are one way in, each still its own page with all it does, under
 * the same title. `actions` sit at the tabs' right, as a toolbar's do.
 */
export function ScheduleTabs({ value, actions }: { value: "calendar" | "routines"; actions?: ReactNode }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const navigate = useNavigate();
  return (
    <div className="tabs-bar">
      <Tabs
        value={value}
        onValueChange={(tab) =>
          void navigate({
            to: tab === "routines" ? "/org/$orgId/routines" : "/org/$orgId/calendar",
            params: { orgId: org.id },
          })
        }
        label={t("shell.schedule")}
        items={[
          { value: "calendar", label: t("calendar.title") },
          { value: "routines", label: t("routines.title") },
        ]}
      >
        {actions ?? null}
      </Tabs>
    </div>
  );
}
