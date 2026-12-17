import {
  type ChannelReportReview,
  type ChannelRequirement,
  type ChannelWorkArtifact,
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
import { ContinueChannelWork } from "@/components/ContinueChannelWork";
import { currentChannelWork } from "@/lib/codex-continuation";
import { ChannelCodexDelivery } from "@/components/ChannelCodexDelivery";
import { isLocalCodexOwner } from "@/components/new-agent/PersonalCodexSessions";
import { SourceLink } from "@/components/SharedWorkBasis";
import {
  canAcceptReview, canReadTextDraft, reportChangePrompt, reportReviewFeedback,
  requestChangesDraft, reviewReport, reviewRequirements,
} from "@/components/specs/delivery-review";
import { useOrg } from "@/components/org-context";
import "@/pages/issues.css";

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

function RequirementReview({ threadId, items, inline }: {
  threadId: string;
  inline: boolean;
  items: NonNullable<ReturnType<typeof reviewRequirements>>;
}) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const row = (item: ChannelRequirement) => (
    <li key={item.messageId}>
      <Link className="ac-link" to="/org/$orgId/threads/$threadId" params={{ orgId: org.id, threadId }}
        search={{ m: item.messageId }}>
        {t(`channelMessageTask.requirement.${item.kind}`)}
      </Link>
      <span>{item.request}</span>
      {item.evidence && <code dir="ltr">{item.evidence.file}:{item.evidence.line}</code>}
    </li>
  );
  return (
    <div className="issue-requirements small">
      {items.unlocated.length > 0 && <div>
        <strong>{t("channelMessageTask.unlocated", { count: items.unlocated.length })}</strong>
        <ul>{items.unlocated.map(row)}</ul>
      </div>}
      {items.unconfirmed && <div>
        <strong>{t("channelMessageTask.unconfirmed", { count: items.unconfirmed.length })}</strong>
        <ul>{items.unconfirmed.map(row)}</ul>
      </div>}
      {items.unavailableCount && <strong>
        {t("channelMessageTask.unavailable", { count: items.unavailableCount })}
      </strong>}
      {!inline && isLocalCodexOwner(org.role) && items.deliveryMessageId &&
        (items.unlocated.length > 0 || items.unconfirmed || !!items.unavailableCount) && (
        <Link className="ac-link" to="/org/$orgId/threads/$threadId" params={{ orgId: org.id, threadId }}
          search={{ m: items.deliveryMessageId }}>
          {t("channelMessageTask.requestOnDelivery")}
        </Link>
      )}
      {items.located.length > 0 && <details>
        <summary>{t("channelMessageTask.located", { count: items.located.length })}</summary>
        <ul>{items.located.map(row)}</ul>
      </details>}
    </div>
  );
}

function ReportReview({ channelId, review }: { channelId: string; review: ChannelReportReview }) {
  const { t } = useTranslation();
  const source = { channelId, messageId: review.sourceMessageId, threadId: review.sourceThreadId };
  return (
    <div className="issue-requirements small">
      <div className="issue-channel-review__actions">
        <strong>{t("channelMessageTask.reportFigures")}</strong>
        <SourceLink source={source}>{t("channelMessageTask.viewSource")}</SourceLink>
      </div>
      <ul>
        {review.items.map(({ kind, label, actual, expected }, index) => (
          <li key={index}>
            <span><bdi>{kind === "total" ? t("channelMessageTask.reportTotal") : label}</bdi></span>
            {actual === null
              ? t("channelMessageTask.figureMissing", { expected })
              : t("channelMessageTask.figureMismatch", { expected, actual })}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function ChannelWorkReview({ issue, run, inline }: {
  issue: Issue;
  run: ChannelMessageTaskDispatch;
  inline?: { requestChanges?: (suggestion?: string) => void };
}) {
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
      if (run.textDelivery && issue.source.type === "message") {
        const { channelId, threadId, messageId } = issue.source;
        void qc.invalidateQueries({ queryKey: keys.channelThreads(org.id, channelId, "all") });
        void qc.invalidateQueries({ queryKey: keys.messages(org.id, channelId), exact: true });
        void qc.invalidateQueries({ queryKey: keys.thread(org.id, channelId, threadId || messageId) });
      }
      setForm(null);
      setNote("");
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: keys.issues(org.id) });
      if (issue.channelId) {
        if (run.channelDeliveryId) {
          void qc.invalidateQueries({ queryKey: keys.deliveryCard(org.id, issue.channelId, run.channelDeliveryId) });
        }
        void qc.invalidateQueries({ queryKey: keys.channelBoard(org.id, issue.channelId, me.user.id) });
      }
    },
  });
  const { revision, taskId, peer } = run;
  const canReadDraft = !run.textDelivery || canReadTextDraft(issue.createdBy, me.user.id, org.role === "owner");
  const acceptedText = run.textDelivery && run.state === "done";
  const target = canReadDraft && !run.pendingAdditions && taskId && revision && run.state === "in_review" ? { taskId, revision } : null;
  const reviewing = peer && !["done", "canceled", "failed"].includes(peer.state);
  const spec = run.approvedSpec;
  const remaining = issue.criteria.filter((item) => !item.done).length;
  const busy = decision.isPending;
  const canAccept = canAcceptReview(run);
  const blocker = target && !run.basisChanged ? run.verificationBlocker : undefined;
  const requirements = org.role === "owner" ? reviewRequirements(run) : null;
  const report = issue.source.type === "message" ? reviewReport(run, canReadDraft) : undefined;
  const needsCheck = !!(requirements?.unlocated.length || requirements?.unconfirmed || requirements?.unavailableCount || report);
  const openRework = () => {
    const prompt = report && reportChangePrompt(run, canReadDraft);
    if (!note && prompt) setNote(t(prompt));
    setForm("rework");
  };
  const requestChanges = () => {
    const suggestion = requirements && !requirements.unavailableCount && run.requirementReview
      ? requestChangesDraft(t("channelMessageTask.checkDraft"), run.requirementReview.items) : undefined;
    inline?.requestChanges?.(suggestion);
  };
  const canPeerReview = run.canPeerReview ?? (!run.managedCodex && !run.textDelivery && run.canRequestChanges);
  const feedback = reportReviewFeedback(run, canReadDraft);
  const agentId = issue.assignee?.type === "agent" ? issue.assignee.id : undefined;
  const follow = !inline && !form && agentId && isLocalCodexOwner(org.role)
    ? currentChannelWork(issue, agentId) : undefined;
  const status = (
    <>
      {(!inline || run.pendingAdditions) && <p className="small muted">
        {revision && <>v{revision} · </>}
        {run.pendingAdditions ? t("channelMessageTask.pendingAdditions")
          : run.textDelivery && run.state === "in_review" ? t("channelMessageTask.pendingReview")
          : run.textDelivery && run.state === "in_progress" ? t("projectProgress.writing")
          : run.projectWork ? t(`projectProgress.${run.projectWork.phase}`) : t(`channelMessageTask.dispatch.${run.state}`)}
      </p>}
      {(run.projectWork || run.textDelivery) && issue.source.type === "message" && (
        <Link className="ac-link small" to="/org/$orgId/threads/$threadId"
          params={{ orgId: org.id, threadId: issue.source.threadId || issue.source.messageId }}>
          {t("channelMessageTask.returnToThread")}
        </Link>
      )}
    </>
  );
  return (
    <div className={run.textDelivery ? "issue-channel-review issue-channel-review--text" : "issue-channel-review"}>
      {run.textDelivery ? <div className="issue-channel-review__actions">{status}</div> : status}
      {follow && agentId && <ContinueChannelWork work={follow} agentId={agentId} disabled={busy} />}
      {!run.pendingAdditions && run.basisChanged && <Alert>{t("channelMessageTask.basisChanged")}</Alert>}
      {blocker && <Alert>{t(`channelMessageTask.verificationBlocker.${blocker}`)}</Alert>}
      {spec && (spec.source?.threadId ? (
        <Link className="ac-link small" to="/org/$orgId/threads/$threadId"
          params={{ orgId: org.id, threadId: spec.source.threadId }} search={{ m: spec.source.messageId }}>
          {t("channelMessageTask.approvedSpec", { title: spec.title, version: spec.version })}
        </Link>
      ) : <p className="small muted">{t("channelMessageTask.approvedSpec", { title: spec.title, version: spec.version })}</p>)}
      {feedback && (
        <p className="issue-channel-review__peer small issue-channel-result">
          <strong>{t("channelMessageTask.requirement.followup")}</strong>{" "}{feedback}
        </p>
      )}
      {!canReadDraft && run.state === "in_review" && <p className="small muted">{t("channelMessageTask.textPrivate")}</p>}
      {(canReadDraft || acceptedText) && run.result && !run.channelDeliveryId && <p className="issue-channel-result">{run.result}</p>}
      {report && issue.source.type === "message" && (
        <ReportReview channelId={issue.source.channelId} review={report} />
      )}
      {requirements && issue.source.type === "message" && (
        <RequirementReview threadId={issue.source.threadId || issue.source.messageId} items={requirements} inline={!!inline} />
      )}
      {run.channelDeliveryId && issue.source.type === "message" && (
        <ChannelCodexDelivery source={issue.source} cardId={run.channelDeliveryId}
          agentId={run.authorAgentId ?? (issue.assignee?.type === "agent" ? issue.assignee.id : undefined)}
          historical={run.pendingAdditions} accepted={run.reviewState === "accepted"}
          inline={!!inline} summary={run.result} blocked={!!blocker} />
      )}
      {run.artifact && <ReviewArtifact artifact={run.artifact} />}
      {canReadDraft && run.reviewState === "rework_requested" && run.requestedChanges && <div className="issue-channel-review__peer">
        <strong>{t("personalCodex.submission.requestedChanges")}</strong>
        <p className="issue-channel-result">{run.requestedChanges}</p>
      </div>}
      {canReadDraft && peer && (
        <div className="issue-channel-review__peer">
          <p className="small muted">{t("channelMessageTask.feedback", { name: peer.handle })} · {t(`channelBoard.status.${peer.state}`)}</p>
          {peer.result && <p className="issue-channel-result">{peer.result}</p>}
        </div>
      )}
      {target && !reviewing && (canAccept || run.canRequestChanges || canPeerReview || inline?.requestChanges) && (
        <>
          {run.textDelivery && canAccept && <p className="small muted">{t("channelMessageTask.textReviewScope")}</p>}
          {canAccept && remaining > 0 && <p className="small muted">{t("channelMessageTask.unchecked", { remaining })}</p>}
          <div className="issue-channel-review__actions">
            {!form && canAccept && (
              <Button size="sm" variant={needsCheck ? "default" : "primary"} disabled={busy || remaining > 0}
                onClick={() => decision.mutate({ ...target, action: "accept" })}>
                {t("channelMessageTask.accept", { revision })}
              </Button>
            )}
            {!form && inline?.requestChanges && (
              <Button size="sm" variant={needsCheck || blocker ? "primary" : "default"} disabled={busy} onClick={requestChanges}>
                {t("channelMessageTask.requestInThread")}
              </Button>
            )}
            {!form && !peer && canPeerReview && (
              <Button size="sm" disabled={busy} onClick={() => setForm("peer")}>{t("channelMessageTask.peer")}</Button>
            )}
            {!form && run.canRequestChanges && revision && revision < 3 && (
              <Button size="sm" variant={report ? "primary" : "default"} disabled={busy} onClick={openRework}>
                {t("channelMessageTask.rework")}
              </Button>
            )}
            {form && <Button size="sm" disabled={busy} onClick={() => setForm(null)}>{t("common.cancel")}</Button>}
          </div>
          {form === "peer" && issue.source.type === "message" && (
            <>
              <p className="small muted">{t("channelMessageTask.peerScope")}</p>
              <InvitePeer source={issue.source} author={run.authorAgentId ?? issue.assignee?.id} busy={busy}
                invite={(agentId) => decision.mutate({ ...target, action: "peer", agentId })} />
            </>
          )}
          {form === "rework" && run.canRequestChanges && (
            <>
              <Field label={t(run.textDelivery ? "channelMessageTask.textChangeNote"
                : run.managedCodex ? "personalCodex.submission.changeNote" : "channelMessageTask.changeNote")}>
                <Textarea rows={3} value={note} maxLength={2000} disabled={busy} onChange={(e) => setNote(e.target.value)} />
              </Field>
              <div className="issue-channel-review__actions">
                <Button size="sm" variant="primary" disabled={busy || !note.trim()}
                  onClick={() => decision.mutate({ ...target, action: "rework", note: note.trim() })}>
                  {t(run.textDelivery ? "channelMessageTask.textSendBack"
                    : run.managedCodex ? "personalCodex.submission.sendBack" : "channelMessageTask.sendBack")}
                </Button>
              </div>
            </>
          )}
        </>
      )}
      {decision.isError && <Alert>{errorText(t, decision.error, i18n.language)}</Alert>}
      {canReadDraft && run.history?.map((previous) => (
        <details key={previous.revision}>
          <summary>{t("channelMessageTask.previous", { revision: previous.revision })}</summary>
          <p className="issue-channel-result">{previous.result}</p>
          {previous.artifact && <ReviewArtifact artifact={previous.artifact} />}
          {previous.channelDeliveryId && issue.source.type === "message" && (
            <ChannelCodexDelivery source={issue.source} cardId={previous.channelDeliveryId} historical />
          )}
          {previous.peer && (
            <div className="issue-channel-review__peer">
              <p className="small muted">{t("channelMessageTask.feedback", { name: previous.peer.handle })}</p>
              <p className="issue-channel-result">{previous.peer.result}</p>
            </div>
          )}
          {previous.requestedChanges && <>
            <p className="small muted">{t("channelMessageTask.changes")}</p>
            <p className="issue-channel-result">{previous.requestedChanges}</p>
          </>}
        </details>
      ))}
    </div>
  );
}

function ReviewArtifact({ artifact }: { artifact: ChannelWorkArtifact }) {
  const { t } = useTranslation();
  return <details className="issue-channel-review__peer">
    <summary>{t("personalCodex.submission.artifact", { project: artifact.project })} · <code>{artifact.head.slice(0, 8)}</code></summary>
    <p className="issue-channel-result"><code>{artifact.head}</code></p>
    {artifact.files?.length ? <ul>{artifact.files.map((file) => <li key={file}><code>{file}</code></li>)}</ul> : null}
    <p className="small muted">{t(artifact.verified === true ? "personalCodex.submission.verified" :
      "personalCodex.submission.awaitingCheck")}</p>
  </details>;
}
