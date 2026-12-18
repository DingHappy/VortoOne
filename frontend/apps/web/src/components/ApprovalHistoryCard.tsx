import { Card, CardHeader } from "@vortoone/ui";
import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { useOrg } from "./org-context";

/**
 * Settings › Your account › Approvals (UI 2.0 decision 6): the way to the history of approvals, now that what waits
 * is on the overview and Approvals has no row in the sidebar. It opens the approvals page on all of them.
 */
export function ApprovalHistoryCard() {
  const { t } = useTranslation();
  const { org } = useOrg();
  return (
    <Card aria-labelledby="approval-history-title">
      <CardHeader
        id="approval-history-title"
        icon="approve"
        title={t("approvalHistory.title")}
        subtitle={t("approvalHistory.subtitle")}
        action={
          <Link to="/org/$orgId/approvals" params={{ orgId: org.id }} search={{ history: true }} className="ac-btn ac-btn--sm">
            {t("approvalHistory.open")}
          </Link>
        }
      />
    </Card>
  );
}
