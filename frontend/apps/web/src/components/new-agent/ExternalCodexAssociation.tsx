import { type ExternalCodexAssociationInput, type ExternalCodexSessionScope, newClientId, useIssues } from "@vortoone/client";
import { canTalk } from "@vortoone/client/lib/audience";
import { errorText } from "@vortoone/client/lib/errors";
import { Button, Dialog, DialogBody, DialogFooter, Select } from "@vortoone/ui";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { ErrorState, LoadingLine } from "@/components/Loading";
import { useOrg } from "@/components/org-context";
import { readComposerDraft, writeComposerDraft } from "@/hooks/useComposerDraft";
import { useDirectory } from "@/hooks/useDirectory";

const MAX_SUMMARY = 12000;

export function ExternalCodexAssociation({ scope, sourceVersion, close }: {
  scope: ExternalCodexSessionScope;
  sourceVersion: string;
  close: () => void;
}) {
  const { t } = useTranslation();
  const { org, me } = useOrg();
  const api = useApi().personalCodexExternal;
  const cache = useQueryClient();
  const navigate = useNavigate();
  const directory = useDirectory(org.id);
  const issues = useIssues(org.id);
  const queryKey = ["org", org.id, "personal-codex-external", me.user.id, "association", scope.ref] as const;
  const query = useQuery({
    queryKey,
    queryFn: ({ signal }) => api.association(scope, signal),
    retry: false,
    gcTime: 0,
  });
  const [agentId, setAgentId] = useState("");
  const [workId, setWorkId] = useState("");
  const [summary, setSummary] = useState("");
  const [reviewed, setReviewed] = useState(false);
  const [unbinding, setUnbinding] = useState(false);
  const sourceVersionAtOpen = useRef(sourceVersion);
  const request = useRef<ExternalCodexAssociationInput | undefined>(undefined);
  const unlinkCommand = useRef<string | undefined>(undefined);
  const summaryField = useId();
  const agents = directory.agents.filter((agent) => agent.personalCodex && canTalk(agent));
  const issuesByMessage = (issues.data ?? []).filter((item) => item.source.type === "message" && item.channelId &&
    item.status !== "done" && item.status !== "canceled");
  const work = issuesByMessage.find(({ id }) => workId === id);
  const agent = agents.find(({ id }) => agentId === id);
  const association = query.isError ? undefined : query.data?.association;
  const linkedAgent = agents.find(({ id }) => association?.agentId === id);
  const linkedWork = issuesByMessage.find(({ id }) => association?.work?.issueId === id);
  const link = useMutation({
    meta: { silent: true },
    mutationFn: (input: ExternalCodexAssociationInput) => api.link(scope, input),
    onSuccess: (result) => {
      cache.setQueryData(queryKey, result);
      void query.refetch();
    },
  });
  const unlink = useMutation({
    meta: { silent: true },
    mutationFn: () => api.unlink(scope, unlinkCommand.current ??= newClientId()),
    onSuccess: (result) => {
      cache.setQueryData(queryKey, result);
      setUnbinding(false);
      setReviewed(false);
      setSummary("");
      unlinkCommand.current = undefined;
      request.current = undefined;
      void query.refetch();
    },
  });
  const busy = link.isPending || unlink.isPending;
  const canLink = Boolean(agent || work) && (!agent || !!summary.trim());

  function confirm() {
    if (!canLink) return;
    request.current ??= {
      commandId: newClientId(),
      sourceVersion: sourceVersionAtOpen.current,
      ...(agent && { agentId: agent.id, summary: summary.trim() }),
      ...(work?.source.type === "message" && {
        work: { issueId: work.id, channelId: work.source.channelId,
          messageId: work.source.messageId, threadId: work.source.threadId },
      }),
    };
    link.mutate(request.current);
  }

  function openDraft() {
    if (!association?.agentId || !association.sessionId) return;
    const { agentId, sessionId, summary } = association;
    if (summary) {
      const key = `codex-session:${org.id}:${agentId}:${sessionId}`;
      const current = readComposerDraft(me.user.id, key)?.text;
      if (!current) writeComposerDraft(me.user.id, key, summary);
    }
    void navigate({ to: "/org/$orgId/dm/agent/$agentId", params: { orgId: org.id, agentId }, search: { sessionId } });
  }

  return (
    <Dialog open title={t("externalCodex.association.title")} closeLabel={t("common.close")}
      onOpenChange={(open) => { if (!open && !busy) close(); }}>
      <DialogBody>
        {query.isPending ? <LoadingLine /> : query.isError ? (
          <ErrorState error={query.error} onRetry={() => void query.refetch()} />
        ) : association ? (
          <div className="external-codex__association">
            {association.agentId && <p>{t("externalCodex.association.agent")}{linkedAgent && ` · ${linkedAgent.name}`}</p>}
            {association.work && <p>{t("externalCodex.association.work")}{linkedWork && ` · #${linkedWork.number} ${linkedWork.title}`}</p>}
            {association.stale && <p role="status">{t("externalCodex.association.stale")}</p>}
            {association.summary && <pre>{association.summary}</pre>}
            {unbinding && <p>{t("externalCodex.association.unlinkDescription")}</p>}
          </div>
        ) : reviewed ? (
          <div className="external-codex__association">
            <p>{t(agent ? "externalCodex.association.reviewAgent" : "externalCodex.association.reviewWork")}</p>
            {agent && <p>{agent.name}{agent.personalCodexProject && ` · ${agent.personalCodexProject}`}</p>}
            {work && <p>#{work.number} {work.title}</p>}
            {agent && <pre>{summary.trim()}</pre>}
          </div>
        ) : (
          <div className="external-codex__association">
            <p>{t("externalCodex.association.description")}</p>
            {agents.length > 0 && <Select aria-label={t("externalCodex.association.agent")} value={agentId}
              options={[{ value: "", label: t("externalCodex.association.noAgent") },
                ...agents.map((row) => ({ value: row.id, label: row.name }))]} onValueChange={setAgentId} />}
            {issuesByMessage.length > 0 && <Select aria-label={t("externalCodex.association.work")} value={workId}
              options={[{ value: "", label: t("externalCodex.association.noWork") },
                ...issuesByMessage.map((row) => ({ value: row.id, label: `#${row.number} ${row.title}` }))]}
              onValueChange={setWorkId} />}
            {issues.isError && <p role="alert">{errorText(t, issues.error)}</p>}
            {!directory.loading && !issues.isPending && !agents.length && !issuesByMessage.length &&
              <p className="muted">{t("externalCodex.association.noTargets")}</p>}
            {agent && <label htmlFor={summaryField} className="external-codex__association">
              {t("externalCodex.association.summary")}
              <textarea id={summaryField} rows={6} maxLength={MAX_SUMMARY} value={summary}
                onChange={(event) => setSummary(event.currentTarget.value)} />
            </label>}
          </div>
        )}
        {(link.error || unlink.error) && <p role="alert">{errorText(t, link.error ?? unlink.error)}</p>}
      </DialogBody>
      <DialogFooter>
        <Button variant="ghost" disabled={busy} onClick={close}>{t("common.close")}</Button>
        {association ? (
          <>
            {!unbinding && association.sessionId && association.agentId && !association.stale &&
              <Button variant="primary" onClick={openDraft}>{t("externalCodex.association.openDraft")}</Button>}
            <Button variant={unbinding ? "default" : "ghost"} loading={unlink.isPending} onClick={() => {
              if (unbinding) unlink.mutate();
              else setUnbinding(true);
            }}>{t("externalCodex.association.unlink")}</Button>
          </>
        ) : !query.isPending && !query.isError && (
          <>
            {reviewed && <Button variant="ghost" disabled={busy} onClick={() => {
              setReviewed(false);
              request.current = undefined;
            }}>{t("externalCodex.association.edit")}</Button>}
            <Button variant="primary" loading={link.isPending} disabled={!canLink}
              onClick={() => reviewed ? confirm() : setReviewed(true)}>
              {t(reviewed ? "externalCodex.association.confirm" : "externalCodex.association.preview")}
            </Button>
          </>
        )}
      </DialogFooter>
    </Dialog>
  );
}
