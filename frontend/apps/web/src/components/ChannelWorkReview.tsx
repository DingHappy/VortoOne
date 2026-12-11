import {
  type ChannelMessageTaskDispatch,
  type ChannelWorkDecision,
  type Issue,
  keys,
  useChannelMessageTaskCandidates,
} from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { Alert, Button, Field, Select, Textarea } from "@vortoone/ui";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { useOrg } from "@/components/org-context";

function InvitePeer({ source, author, busy, invite }: {
  source: Extract<Issue["source"], { type: "message" }>;
  author?: string;
  busy: boolean;
  invite: (id: string) => void;
}) {
  const { t } = useTranslation();
  const { org, me } = useOrg();
  const candidates = useChannelMessageTaskCandidates(org.id, source.channelId, source.messageId, me.user.id);
  const [picked, setPicked] = useState("");
  const options = (candidates.data?.candidates ?? [])
    .filter((person) => person.type === "agent" && person.id !== author)
    .map((person) => ({ value: person.id, label: person.name }));
  if (candidates.isError) return <Alert>{t("channelMessageTask.candidates.loadFailed")}</Alert>;
  if (candidates.isPending) return <p className="small muted">{t("common.loading")}</p>;
  if (!options.length) return <p className="small muted">{t("channelMessageTask.noPeer")}</p>;
  const value = options.some((option) => option.value === picked) ? picked : options[0]!.value;
  return (
    <div className="issue-channel-review__actions">
      <Select aria-label={t("channelMessageTask.peer")} size="sm" options={options} value={value}
        onValueChange={setPicked} disabled={busy} />
      <Button size="sm" disabled={busy} onClick={() => invite(value)}>{t("channelMessageTask.sendPeer")}</Button>
    </div>
  );
}

export function ChannelWorkReview({ issue, run }: { issue: Issue; run: ChannelMessageTaskDispatch }) {
  const { t, i18n } = useTranslation();
  const { org, me } = useOrg();
  const api = useApi();
  const qc = useQueryClient();
  const [form, setForm] = useState<"peer" | "rework" | null>(null);
  const [note, setNote] = useState("");
  const decision = useMutation({
    meta: { silent: true },
    mutationFn: (input: ChannelWorkDecision) => api.issues.reviewChannelWork(org.id, issue.id, input),
    onSuccess: (next) => {
      qc.setQueryData(keys.issue(org.id, issue.number), next);
      setForm(null);
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: keys.issues(org.id) });
      if (issue.channelId) {
        void qc.invalidateQueries({ queryKey: keys.channelBoard(org.id, issue.channelId, me.user.id) });
      }
    },
  });
  const { revision, taskId, peer } = run;
  const target = taskId && revision && run.state === "in_review" ? { taskId, revision } : null;
  const reviewing = peer && !["done", "canceled", "failed"].includes(peer.state);
  const spec = run.approvedSpec;
  const remaining = issue.criteria.filter((item) => !item.done).length;
  const busy = decision.isPending;
  return (
    <div className="issue-channel-review">
      <p className="small muted">
        {revision && <>v{revision} · </>}
        {t(`channelMessageTask.dispatch.${run.state}`)}
      </p>
      {run.basisChanged && <Alert>{t("channelMessageTask.basisChanged")}</Alert>}
      {spec && (spec.source?.threadId ? (
        <Link className="ac-link small" to="/org/$orgId/threads/$threadId"
          params={{ orgId: org.id, threadId: spec.source.threadId }} search={{ m: spec.source.messageId }}>
          {t("channelMessageTask.approvedSpec", { title: spec.title, version: spec.version })}
        </Link>
      ) : <p className="small muted">{t("channelMessageTask.approvedSpec", { title: spec.title, version: spec.version })}</p>)}
      {run.result && <p className="issue-channel-result">{run.result}</p>}
      {peer && (
        <div className="issue-channel-review__peer">
          <p className="small muted">{t("channelMessageTask.feedback", { name: peer.handle })} · {t(`channelBoard.status.${peer.state}`)}</p>
          {peer.result && <p className="issue-channel-result">{peer.result}</p>}
        </div>
      )}
      {target && !reviewing && (run.canAccept || run.canRequestChanges) && (
        <>
          {run.canAccept && remaining > 0 && <p className="small muted">{t("channelMessageTask.unchecked", { remaining })}</p>}
          <div className="issue-channel-review__actions">
            {!form && run.canAccept && (
              <Button size="sm" variant="primary" disabled={busy || remaining > 0}
                onClick={() => decision.mutate({ ...target, action: "accept" })}>
                {t("channelMessageTask.accept", { revision })}
              </Button>
            )}
            {!form && !peer && run.canRequestChanges && (
              <Button size="sm" disabled={busy} onClick={() => setForm("peer")}>{t("channelMessageTask.peer")}</Button>
            )}
            {!form && run.canRequestChanges && revision && revision < 3 && (
              <Button size="sm" disabled={busy} onClick={() => setForm("rework")}>{t("channelMessageTask.rework")}</Button>
            )}
            {form && <Button size="sm" disabled={busy} onClick={() => setForm(null)}>{t("common.cancel")}</Button>}
          </div>
          {form === "peer" && issue.source.type === "message" && (
            <>
              <p className="small muted">{t("channelMessageTask.peerScope")}</p>
              <InvitePeer source={issue.source} author={issue.assignee?.id} busy={busy}
                invite={(agentId) => decision.mutate({ ...target, action: "peer", agentId })} />
            </>
          )}
          {form === "rework" && (
            <>
              <Field label={t("channelMessageTask.changeNote")}>
                <Textarea rows={3} value={note} maxLength={2000} disabled={busy} onChange={(e) => setNote(e.target.value)} />
              </Field>
              <div className="issue-channel-review__actions">
                <Button size="sm" variant="primary" disabled={busy || !note.trim()}
                  onClick={() => decision.mutate({ ...target, action: "rework", note: note.trim() })}>
                  {t("channelMessageTask.sendBack")}
                </Button>
              </div>
            </>
          )}
        </>
      )}
      {decision.isError && <Alert>{errorText(t, decision.error, i18n.language)}</Alert>}
      {run.history?.map((previous) => (
        <details key={previous.revision}>
          <summary>{t("channelMessageTask.previous", { revision: previous.revision })}</summary>
          <p className="issue-channel-result">{previous.result}</p>
          {previous.peer && (
            <div className="issue-channel-review__peer">
              <p className="small muted">{t("channelMessageTask.feedback", { name: previous.peer.handle })}</p>
              <p className="issue-channel-result">{previous.peer.result}</p>
            </div>
          )}
          <p className="small muted">{t("channelMessageTask.changes")}</p>
          <p className="issue-channel-result">{previous.requestedChanges}</p>
        </details>
      ))}
    </div>
  );
}
