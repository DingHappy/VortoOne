import { useAiStatus, useModelLabel } from "@vortoone/client";
import { can } from "@vortoone/client/lib/permissions";
import { routingLineOf } from "@vortoone/client/lib/routing";
import { Card, CardHeader } from "@vortoone/ui";
import { useTranslation } from "react-i18next";
import { HelpLink } from "@/components/HelpLink";
import { useOrg } from "@/components/org-context";

/** Settings › AI accounts, after Provider keys: who picks the agents for a message nobody mentioned, for admins. */
export function WhoPicksSection() {
  const { t } = useTranslation();
  const { org } = useOrg();
  const admin = can(org, "manage_credentials");
  const status = useAiStatus(org.id, admin);
  const modelLabel = useModelLabel();
  const line = admin ? routingLineOf(status.data, modelLabel) : null;
  if (!line) return null;
  return (
    <Card aria-labelledby="sec-routing" className="who-card">
      <CardHeader
        id="sec-routing"
        icon="agent"
        title={t("routing.title")}
        action={<HelpLink slug="who-answers">{t("routing.how")}</HelpLink>}
      />
      <p className="who-line">{t(line.key, line.params)}</p>
      {status.data?.reflection === false && <p className="who-line">{t("routing.reflectionOff")}</p>}
    </Card>
  );
}
