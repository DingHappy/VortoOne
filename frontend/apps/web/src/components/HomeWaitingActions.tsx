import {
  type AppNotification,
  useApproval,
  useApprovals,
  useApprovalsDeciding,
  useDecideApproval,
  useNotificationAction,
} from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { formatTime } from "@vortoone/client/lib/format";
import { latestText } from "@vortoone/client/lib/message-body";
import { isWorkWaitingKind, snoozeTimes } from "@vortoone/client/lib/notifications";
import { Button, Menu, MenuHeading, MenuItem } from "@vortoone/ui";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";
import { useToast } from "@/lib/toast";

type SnoozeChoice = "hour" | "tomorrow" | "nextWeek";

/**
 * Inline quick actions for Home Waiting rows (UI 2.0):
 * - Pending approvals that can be decided inline get Approve / Refuse right on Home.
 * - Non-work waiting items get Remind me later (snooze) and Done with Undo.
 */
export function HomeWaitingActions({ n }: { n: AppNotification }) {
  const { t, i18n } = useTranslation();
  const { org } = useOrg();
  const toast = useToast();
  const action = useNotificationAction(org.id);
  const approvalId = n.kind === "approval" ? n.source.approvalId : undefined;
  const approvals = useApprovals(org.id);
  const listed = approvalId ? approvals.data?.find((a) => a.id === approvalId) : undefined;
  const one = useApproval(org.id, approvalId ?? "", Boolean(approvalId && !listed && approvals.isSuccess));
  const approval = listed ?? one.data;
  const deciding = useApprovalsDeciding(org.id, approvalId ? [approvalId] : []);
  const decide = useDecideApproval(org.id);

  const canInlineDecide = Boolean(
    approval &&
      approval.status === "pending" &&
      approval.canDecide &&
      !approval.requiresLocalOwner &&
      !approval.websiteLogin,
  );
  const canSnooze = !isWorkWaitingKind(n.kind);

  if (!canInlineDecide && !canSnooze) return null;

  const times = snoozeTimes();
  const day = (d: Date) => new Intl.DateTimeFormat(i18n.language, { weekday: "short" }).format(d);

  const onDecide = (decision: "approve" | "refuse") => {
    if (!approval) return;
    decide.mutate(
      { id: approval.id, decision },
      {
        onSuccess: () =>
          toast.show(
            t(decision === "approve" ? "approval.groupDone" : "approval.groupRefused"),
            decision === "approve" ? "success" : "info",
          ),
        onError: (e) => toast.show(errorText(t, e), "error"),
      },
    );
  };

  const onSnooze = (choice: SnoozeChoice) => {
    const until = snoozeTimes()[choice].toISOString();
    action.mutate(
      { type: "snooze", item: n, until },
      {
        onSuccess: () => {
          const title =
            choice === "hour"
              ? t("notifications.snoozeMenu.toastHour")
              : choice === "tomorrow"
                ? t("notifications.snoozeMenu.toastTomorrow")
                : t("notifications.snoozeMenu.toastNextWeek");
          toast.show(
            title,
            "info",
            { label: t("notifications.toast.undo"), run: () => action.mutate({ type: "snooze", item: n, until: null }) },
            n.latest.title ?? latestText(t, n.latest) ?? n.latest.quote ?? "",
          );
        },
        onError: (e) => toast.show(errorText(t, e), "error"),
      },
    );
  };

  const onDone = () => {
    action.mutate(
      { type: "done", item: n, done: true },
      {
        onSuccess: () =>
          toast.show(t("notifications.toast.done"), "info", {
            label: t("notifications.toast.undo"),
            run: () => action.mutate({ type: "done", item: n, done: false }),
          }),
        onError: (e) => toast.show(errorText(t, e), "error"),
      },
    );
  };

  return (
    <div className="home-row__acts">
      <div className="home-inline-acts">
        {canInlineDecide && (
          <>
            <Button
              size="sm"
              variant="primary"
              icon="check"
              disabled={deciding || decide.isPending}
              onClick={() => onDecide("approve")}
            >
              {t("approval.approve.other")}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              icon="close"
              disabled={deciding || decide.isPending}
              onClick={() => onDecide("refuse")}
            >
              {t("approval.refuse")}
            </Button>
          </>
        )}
        {canSnooze && (
          <Menu
            align="start"
            label={t("notifications.snooze")}
            trigger={
              <Button size="sm" variant="ghost" icon="clock" disabled={action.isPending}>
                {t("notifications.snooze")}
              </Button>
            }
          >
            <MenuHeading>{t("notifications.snoozeMenu.heading")}</MenuHeading>
            <MenuItem
              icon="clock"
              hint={formatTime(i18n.language, times.hour.toISOString())}
              onSelect={() => onSnooze("hour")}
            >
              {t("notifications.snoozeMenu.hour")}
            </MenuItem>
            <MenuItem icon="calendar" hint={day(times.tomorrow)} onSelect={() => onSnooze("tomorrow")}>
              {t("notifications.snoozeMenu.tomorrow")}
            </MenuItem>
            <MenuItem
              icon="calendar"
              hint={`${day(times.nextWeek)} ${formatTime(i18n.language, times.nextWeek.toISOString())}`}
              onSelect={() => onSnooze("nextWeek")}
            >
              {t("notifications.snoozeMenu.nextWeek")}
            </MenuItem>
          </Menu>
        )}
        {canSnooze && !canInlineDecide && (
          <Button size="sm" variant="ghost" icon="check" disabled={action.isPending} onClick={onDone}>
            {t("notifications.done")}
          </Button>
        )}
      </div>
    </div>
  );
}
