import { ApiError, keys, newClientId, type CodexSessionScope, type CodexWorkSubmissionInput } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { Alert, Button, Dialog, DialogBody, DialogFooter, Field, Textarea } from "@vortoone/ui";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { useOrg } from "@/components/org-context";

export function CodexWorkSubmission({ scope, channelId, workVersion, disabled, close, addToDraft, refresh }: {
  scope: CodexSessionScope;
  channelId?: string;
  workVersion?: string;
  disabled: boolean;
  close: () => void;
  addToDraft: (text: string) => void;
  refresh: () => Promise<void>;
}) {
  const { t } = useTranslation();
  const api = useApi();
  const { me } = useOrg();
  const cache = useQueryClient();
  const [summary, setSummary] = useState("");
  const attempt = useRef<CodexWorkSubmissionInput | undefined>(undefined);
  const preview = useQuery({
    queryKey: ["org", scope.orgId, "codex-work-submission", me.user.id, scope.agentId, scope.sessionId],
    queryFn: () => api.agents.codexWorkSubmission(scope),
    gcTime: 0,
    refetchOnMount: "always",
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    retry: false,
  });
  const submit = useMutation({
    mutationFn: (request: CodexWorkSubmissionInput) => api.agents.submitCodexWork(scope, request),
    meta: { silent: true },
    onSuccess: () => {
      void cache.invalidateQueries({ queryKey: keys.issues(scope.orgId) });
      if (channelId) void cache.invalidateQueries({ queryKey: keys.channelBoard(scope.orgId, channelId, me.user.id) });
      void cache.invalidateQueries({ queryKey: keys.notificationList(scope.orgId, "waiting", me.user.id) });
      void refresh();
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status < 500 && error.status !== 408) attempt.current = undefined;
    },
  });
  const data = preview.data;
  const stale = data != null && workVersion !== undefined && data.work.version !== workVersion;
  const unresolved = submit.isError && attempt.current !== undefined;
  const changed = submit.error instanceof ApiError && submit.error.status === 409;
  const draftable = data?.current?.requestedChanges;
  const refreshPreview = () => {
    attempt.current = undefined;
    submit.reset();
    void refresh();
    void preview.refetch();
  };

  function send() {
    if (disabled || submit.isPending) return;
    if (unresolved && attempt.current) {
      submit.mutate(attempt.current);
    } else if (data?.canSubmit && data.delivery && summary.trim() && !stale && !preview.isFetching && !changed) {
      const request = attempt.current ?? {
        commandId: newClientId(),
        summary: summary.trim(),
        workVersion: data.work.version,
        expectedTaskId: data.current?.taskId ?? null,
        expectedRevision: data.current?.revision ?? null,
        deliveryId: data.delivery.id,
      };
      attempt.current = request;
      submit.mutate(request);
    }
  }

  return (
    <Dialog open title={t("personalCodex.submission.title")} closeLabel={t("common.close")}
      onOpenChange={(open) => { if (!open && !submit.isPending) close(); }}>
      <DialogBody>
        {submit.data ? <p role="status">{t("personalCodex.submission.submitted", { revision: submit.data.revision })}</p> : <>
          {preview.isPending && <p role="status">{t("common.loading")}</p>}
          {preview.isError && <Alert>{errorText(t, preview.error)}</Alert>}
          {data && <div className="codex-control__submission">
            <p className="small muted">#{data.work.number} {data.work.title}</p>
            {draftable && <section>
              <strong>{t("personalCodex.submission.requestedChanges")}</strong>
              <p className="codex-control__review-note">{draftable}</p>
              <Button size="sm" variant="ghost" disabled={disabled || stale || unresolved || submit.isPending}
                onClick={() => { addToDraft(draftable); close(); }}>{t("personalCodex.submission.addChanges")}</Button>
            </section>}
            {data.delivery?.head && <section>
              <strong>{t("personalCodex.submission.commit")}</strong>
              <p><code>{data.delivery.head}</code></p>
              {data.delivery.branch && <p className="small muted">{t("personalCodex.submission.localBranch", { branch: data.delivery.branch })}</p>}
              {data.delivery.files?.length ? <ul>{data.delivery.files.map((file) => <li key={file}><code>{file}</code></li>)}</ul> : null}
              <p className="small muted">{t(data.delivery.verified === true ? "personalCodex.submission.verified" :
                "personalCodex.submission.awaitingCheck")}</p>
            </section>}
            {data.canSubmit && <Field label={t("personalCodex.submission.summary")}>
              <Textarea rows={4} maxLength={4000} value={summary} disabled={submit.isPending || unresolved}
                onChange={(event) => setSummary(event.currentTarget.value)} />
              <p className="small muted">{t("personalCodex.submission.visibility")}</p>
            </Field>}
            {!data.canSubmit && !stale && <p role="status">{data.reason || t("personalCodex.submission.unavailable")}</p>}
            {(stale || changed) && <Alert>{t("personalCodex.submission.refreshRequired")}</Alert>}
          </div>}
          {submit.isError && !changed && <Alert>{unresolved ? t("personalCodex.submission.unknown") : errorText(t, submit.error)}</Alert>}
        </>}
      </DialogBody>
      <DialogFooter>
        <Button variant="ghost" onClick={close} disabled={submit.isPending}>{t("common.close")}</Button>
        {!submit.data && !submit.isPending && data && !data.canSubmit && <Link className="ac-link"
          to="/org/$orgId/issues/$number" params={{ orgId: scope.orgId, number: String(data.work.number) }}>
          {t("personalCodex.submission.openWork")}
        </Link>}
        {submit.data ? <Link className="ac-link" to="/org/$orgId/issues/$number"
          params={{ orgId: scope.orgId, number: String(submit.data.issueNumber) }}>{t("personalCodex.submission.openWork")}</Link> :
          unresolved ? <Button variant="primary" onClick={send} disabled={disabled}>{t("personalCodex.submission.retryExact")}</Button> :
            preview.isError || stale || changed ? <Button onClick={refreshPreview} disabled={preview.isFetching}>
              {t("personalCodex.submission.refresh")}</Button> :
              <Button variant="primary" loading={submit.isPending} onClick={send}
                disabled={disabled || !data?.canSubmit || !data.delivery || !summary.trim() || preview.isFetching}>
                {t("personalCodex.submission.confirm")}
              </Button>}
      </DialogFooter>
    </Dialog>
  );
}
