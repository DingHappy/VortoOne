import type { Approval, Member } from "@vortoone/client";
import { useCancelApproval } from "@vortoone/client";
import {
  type ApprovalAction,
  aheadPhase,
  approvalAction,
  approvalRisk,
  approvalTraits,
} from "@vortoone/client/lib/approval-kind";
import { decisionOutcome } from "@vortoone/client/lib/approval-words";
import { nextLabel, whenAt } from "@vortoone/client/lib/format";
import { Button, cx, Icon } from "@vortoone/ui";
import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";
import { useToast } from "@/lib/toast";
import { useOrg } from "./org-context";

// Its title, what it wants to do, whether it only looks and its values: the phone's own rules too.
export {
  approvalDoing,
  approvalReadsOnly,
  approvalTitle,
  approvalValues,
} from "@vortoone/client/lib/approval-words";
export { type ApprovalAction, approvalAction, approvalRisk, approvalTraits };

/** "Aprovado por você · agora" / "Recusado por João · ontem 18:02" / "Expirou · ontem". */
export function decisionLabel(
  t: TFunction,
  locale: string,
  approval: Approval,
  meId: string,
  members: Map<string, Member>,
  now = new Date(),
) {
  // Expired at its deadline (one approved ahead, at its time), not when someone decided it.
  const at =
    approval.status !== "expired"
      ? approval.decidedAt
      : aheadPhase(approval) === "lapsed"
        ? approval.runAt
        : approval.expiresAt;
  const when = at ? whenAt(t, locale, at, now) : t("common.now");
  if (approval.status === "expired") return t("approval.expiredChip", { when });
  if (approval.status === "canceled") return t("approval.canceledChip", { when });
  // Decided by someone covering (ADR 0139): "Aprovado por Bruno, cobrindo Ana · agora".
  if (approval.decidedForUserId)
    return `${decisionOutcome(t, approval, meId, (id) => members.get(id)?.name)} · ${when}`;
  const mine = approval.decidedByUserId === meId;
  const name = members.get(approval.decidedByUserId ?? "")?.name ?? "";
  if (approval.status === "approved")
    return mine ? t("approval.approvedByYou", { when }) : t("approval.approvedBy", { name, when });
  return mine ? t("approval.refusedByYou", { when }) : t("approval.refusedBy", { name, when });
}

/** A request for an action prepared ahead: that approving covers a later run, and when (its card, its details). */
export function AheadLine({ approval, className }: { approval: Approval; className: string }) {
  const { t, i18n } = useTranslation();
  if (aheadPhase(approval) !== "asking" || !approval.runAt) return null;
  return (
    <p className={cx(className, "ac-iconline")}>
      <Icon name="calendar" size={16} />
      <span>{t("approval.ahead.line", { when: nextLabel(i18n.language, approval.runAt) })}</span>
    </p>
  );
}

/** Withdraws an action approved ahead before its time (`canCancel`): its card in the chat, its routine's page. */
export function CancelAhead({ id }: { id: string }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const toast = useToast();
  const cancel = useCancelApproval(org.id);
  return (
    <Button
      size="sm"
      variant="ghost"
      icon="close"
      disabled={cancel.isPending}
      loading={cancel.isPending}
      onClick={(e) => {
        // Inside a row that opens its details: canceling stays a click of its own.
        e.stopPropagation();
        cancel.mutate(id, { onSuccess: () => toast.show(t("approval.ahead.canceled"), "info") });
      }}
    >
      {t("approval.ahead.cancel")}
    </Button>
  );
}
