import { MISSIONS_WAITING_COUNT, useMissionList, useUnreadThreads } from "@vortoone/client";
import { CountChip, Icon } from "@vortoone/ui";
import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { ActivityDot } from "./ActivityDot";
import { useOrg } from "./org-context";

/**
 * Topics from the work board's header (UI 2.0 decision 5: a task's discussion is a topic, and topics have no row of
 * their own). As their sidebar row did: how many topic goals wait on you, and a dot while a topic you follow has a
 * reply you haven't read.
 */
export function TopicsLink() {
  const { t } = useTranslation();
  const { org } = useOrg();
  const waiting = useMissionList(org.id, MISSIONS_WAITING_COUNT).data?.counts.waitingYou ?? 0;
  const unread = useUnreadThreads(org.id).data ?? 0;
  return (
    <Link
      to="/org/$orgId/threads"
      params={{ orgId: org.id }}
      className="ac-btn ac-btn--ghost"
      title={unread > 0 ? t("shell.unreadThreads", { count: unread }) : undefined}
    >
      <Icon name="thread" />
      {t("shell.threads")}
      {unread > 0 && <ActivityDot activity="new" />}
      {waiting > 0 && (
        <CountChip role="img" aria-label={t("shell.missionsWaiting", { count: waiting })}>
          {waiting}
        </CountChip>
      )}
    </Link>
  );
}
