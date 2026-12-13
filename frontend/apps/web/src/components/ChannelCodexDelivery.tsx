import { type Issue, keys } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { Alert, Button } from "@vortoone/ui";
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { type ReactNode, useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { ChannelCodexChecks } from "@/components/ChannelCodexChecks";
import { isLocalCodexOwner } from "@/components/new-agent/PersonalCodexSessions";
import { useOrg } from "@/components/org-context";
import { useDirectory } from "@/hooks/useDirectory";

export function ChannelCodexDelivery({ source, cardId, agentId, accepted, historical, inline, summary, blocked }: {
  source: Extract<Issue["source"], { type: "message" }>;
  cardId: string;
  agentId?: string;
  accepted?: boolean;
  blocked?: boolean;
  historical?: boolean;
  inline?: boolean;
  summary?: string;
}) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const dir = useDirectory(org.id);
  const agent = agentId ? dir.agentById.get(agentId) : undefined;
  const local = isLocalCodexOwner(org.role);
  const threadId = source.threadId || source.messageId;
  const threadLink = <Link className="ac-link small" to="/org/$orgId/threads/$threadId" params={{ orgId: org.id, threadId }}>
    {t("channelMessageTask.returnToThread")}
  </Link>;
  return (
    <section className="issue-codex-delivery">
      {!inline && <strong>{agent && <>{agent.name} · </>}{t("channelMessageTask.codexRun")}</strong>}
      {!historical && !blocked && (
        <p className="small muted">{t(accepted ? "channelMessageTask.codexAccepted" :
          inline ? "channelMessageTask.reviewScope" : "channelMessageTask.codexReview")}</p>
      )}
      {local
        ? <LocalReceipt key={cardId} channelId={source.channelId} cardId={cardId} historical={historical}
            inline={inline} threadLink={inline ? null : threadLink} />
        : !inline && threadLink}
      {!inline && summary && <details className="small">
        <summary>{t("channelMessageTask.deliveryRef")}</summary>
        <code dir="ltr">{summary}</code>
      </details>}
    </section>
  );
}

// Native identifiers and patches are deliberately absent from every shared board/card payload.
function LocalReceipt({ channelId, cardId, historical, threadLink, inline }: {
  inline?: boolean;
  channelId: string;
  cardId: string;
  historical?: boolean;
  threadLink: ReactNode;
}) {
  const api = useApi();
  const { org, me } = useOrg();
  const { t, i18n } = useTranslation();
  const [expanded, setExpanded] = useState(false);
  // Closed history entries are still mounted by <details>. Only fetch the current receipt by default.
  const visible = !historical || expanded;
  const run = useQuery({
    queryKey: [...keys.org(org.id), "channel-codex-receipt", me.user.id, channelId, cardId],
    queryFn: () => api.artifacts.channelCodexReceipt(org.id, channelId, cardId),
    enabled: visible,
    gcTime: 0,
    retry: false,
  });
  const data = run.isSuccess ? run.data : undefined;
  return <>
    {visible && run.isPending && <p className="small muted" role="status">{t("common.loading")}</p>}
    {visible && run.isError && <Alert>{errorText(t, run.error, i18n.language)}</Alert>}
    {visible && data && <ChannelCodexChecks receipt={data} inline={inline} />}
    <div className="issue-channel-review__actions">
      {(expanded || !visible || data) && <Button size="sm" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        {t(expanded ? "channelMessageTask.hideRun" : "channelMessageTask.showRun")}
      </Button>}
      {visible && run.isError &&
        <Button size="sm" disabled={run.isFetching} onClick={() => void run.refetch()}>{t("common.retry")}</Button>}
      {threadLink}
    </div>
    {expanded && data && <>
      <p className="small">{data.model || t("channelMessageTask.defaultModel")} · {t("channelMessageTask.runEffort", {
        effort: data.reasoningEffort || t("channelMessageTask.defaultEffort"),
      })}</p>
      <p className="small muted">{t("channelMessageTask.nativeRun")} <code>{data.threadId}</code></p>
      <p className="small"><code>{data.base.slice(0, 10)} → {data.head.slice(0, 10)}</code></p>
      <pre tabIndex={0} dir="ltr" aria-label={t("channelMessageTask.patch")}><code>{data.patch}</code></pre>
    </>}
  </>;
}
