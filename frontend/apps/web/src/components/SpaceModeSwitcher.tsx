import { useMe } from "@vortoone/client";
import { Button, Icon, Segmented } from "@vortoone/ui";
import { useNavigate } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { rememberSpace, resolveEnterpriseOrgId, type SpaceMode } from "@/lib/space-mode";
import { STORAGE_KEYS, storage } from "@/lib/storage";

export interface SpaceModeSwitcherProps {
  active: SpaceMode;
  /** Compact icon-only toggle when rendered inside the collapsed icon rail. */
  compact?: boolean;
  /** Known enterprise organization ID when already inside `/org/$orgId`. */
  orgId?: string;
  className?: string;
}

/**
 * Top-level switcher between Personal Tool Aggregation Space ("My Workbench", `/workbench`)
 * and Enterprise Collaborative Space (`/org/$orgId/home`), ADR-043.
 */
export function SpaceModeSwitcher({ active, compact = false, orgId, className }: SpaceModeSwitcherProps) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const me = useMe().data;

  const targetOrgId = orgId ?? resolveEnterpriseOrgId(me, storage.get(STORAGE_KEYS.lastOrg));

  const handleChange = (next: SpaceMode) => {
    if (next === active) return;
    rememberSpace(next);
    if (next === "workbench") {
      void navigate({ to: "/workbench", search: { orgId: targetOrgId ?? undefined } });
      return;
    }
    if (targetOrgId) {
      void navigate({ to: "/org/$orgId/home", params: { orgId: targetOrgId } });
    } else {
      void navigate({ to: "/onboarding" });
    }
  };

  if (compact) {
    const next: SpaceMode = active === "workbench" ? "enterprise" : "workbench";
    const label =
      next === "workbench" ? t("workbench.space.switchToPersonal") : t("workbench.space.switchToEnterprise");
    return (
      <Button
        variant="ghost"
        size="sm"
        iconOnly
        icon={next === "workbench" ? "grid" : "members"}
        aria-label={label}
        title={label}
        className={className}
        onClick={() => handleChange(next)}
      />
    );
  }

  return (
    <Segmented<SpaceMode>
      value={active}
      onValueChange={handleChange}
      label={t("workbench.space.switcherLabel")}
      size="sm"
      block
      className={className}
      options={[
        {
          value: "enterprise",
          label: t("workbench.space.enterprise"),
          mark: <Icon name="members" size={14} />,
        },
        {
          value: "workbench",
          label: t("workbench.space.personal"),
          mark: <Icon name="grid" size={14} />,
        },
      ]}
    />
  );
}
