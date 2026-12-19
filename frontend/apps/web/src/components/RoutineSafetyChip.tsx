import type { Routine } from "@vortoone/client";
import { Chip } from "@vortoone/ui";
import { useTranslation } from "react-i18next";

/**
 * Surfaces each routine's unattended safety profile directly on its row (UI 2.0):
 * - read: read-only unattended inspection (never mutates external systems)
 * - act + ownActions: autonomous execution scoped to declared pre-approved actions
 * - act (no ownActions): guarded execution where writes still require human approval
 */
export function RoutineSafetyChip({ routine, className }: { routine: Routine; className?: string }) {
  const { t } = useTranslation();
  const actions = routine.ownActions ?? [];
  if (routine.access === "read") {
    return (
      <Chip icon="shield" tone="neutral" className={className} title={t("routines.safety.readOnlyTip")}>
        {t("routines.safety.readOnly")}
      </Chip>
    );
  }
  if (actions.length > 0) {
    return (
      <Chip
        icon="shield"
        tone="waiting"
        className={className}
        title={t("routines.safety.autonomousTip", { actions: actions.join(" · ") })}
      >
        {t("routines.safety.autonomous", { count: actions.length })}
      </Chip>
    );
  }
  return (
    <Chip icon="shield" tone="info" className={className} title={t("routines.safety.guardedTip")}>
      {t("routines.safety.guarded")}
    </Chip>
  );
}
