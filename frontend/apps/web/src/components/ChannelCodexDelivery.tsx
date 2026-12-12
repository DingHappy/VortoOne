import { type Issue, keys } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { Alert, Button } from "@vortoone/ui";
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { isLocalCodexOwner } from "@/components/new-agent/PersonalCodexSessions";
import { useOrg } from "@/components/org-context";
import { useDirectory } from "@/hooks/useDirectory";

export function ChannelCodexDelivery({ source, cardId, agentId, accepted, historical }: {
  source: Extract<Issue["source"], { type: "message" }>;
  cardId: string;
  agentId?: string;
  accepted?: boolean;
  historical?: boolean;
}) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const dir = useDirectory(org.id);
  const agent = agentId ? dir.agentById.get(agentId) : undefined;
  const [expanded, setExpanded] = useState(false);
  const local = isLocalCodexOwner(org.role);
  const threadId = source.threadId || source.messageId;
  return (
    <section className="issue-codex-delivery">
      <strong>{agent && <>{agent.name} · </>}{t("channelMessageTask.codexRun")}</strong>
      {!historical && (
        <p className="small muted">{t(accepted ? "channelMessageTask.codexAccepted" : "channelMessageTask.codexReview")}</p>
      )}
      <div className="issue-channel-review__actions">
        {local && <Button size="sm" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
          {t(expanded ? "channelMessageTask.hideRun" : "channelMessageTask.showRun")}
        </Button>}
        <Link className="ac-link small" to="/org/$orgId/threads/$threadId" params={{ orgId: org.id, threadId }}>
          {t("channelMessageTask.returnToThread")}
        </Link>
      </div>
      {local && expanded && <LocalReceipt channelId={source.channelId} cardId={cardId} />}
    </section>
  );
}

// Native identifiers and patches are deliberately absent from every shared board/card payload.
function LocalReceipt({ channelId, cardId }: { channelId: string; cardId: string }) {
  const api = useApi();
  const { org, me } = useOrg();
  const { t, i18n } = useTranslation();
  const run = useQuery({
    queryKey: [...keys.org(org.id), "channel-codex-receipt", me.user.id, channelId, cardId],
    queryFn: () => api.artifacts.channelCodexReceipt(org.id, channelId, cardId),
    gcTime: 0,
    retry: false,
  });
  if (run.isPending) return <p className="small muted" role="status">{t("common.loading")}</p>;
  if (run.isError) return <Alert>{errorText(t, run.error, i18n.language)}</Alert>;
  const data = run.data;
  return <>
    <p className="small">{data.model || t("channelMessageTask.defaultModel")} · {t("channelMessageTask.runEffort", {
      effort: data.reasoningEffort || t("channelMessageTask.defaultEffort"),
    })}</p>
    <p className="small muted">{t("channelMessageTask.nativeRun")} <code>{data.threadId}</code></p>
    <p className="small"><code>{data.base.slice(0, 10)} → {data.head.slice(0, 10)}</code> · {t(
      data.verified === null ? "channelMessageTask.noChecks" :
        data.verified ? "channelMessageTask.passedChecks" : "channelMessageTask.failedChecks",
    )}</p>
    <pre tabIndex={0} dir="ltr" aria-label={t("channelMessageTask.patch")}><code>{data.patch}</code></pre>
    {data.truncated && <p className="small muted">{t("channelMessageTask.truncatedPatch")}</p>}
  </>;
}
