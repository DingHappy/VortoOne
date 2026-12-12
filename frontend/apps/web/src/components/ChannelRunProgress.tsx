import { useState } from "react";
import type { ChannelRunProgress, LiveRun } from "@vortoone/client";
import { activityLabel, channelProgress, milestones, progressLabel, requestPreview, workActions } from "@vortoone/client/lib/channel-run-progress";
import { Icon } from "@vortoone/ui";
import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";
import { isStoppable, StopButton, useStopRun } from "@/components/StopRun";
import "./channel-run-progress.css";

function ProgressDetails({ progress, label, reportBy, request }: {
  progress: ChannelRunProgress;
  label: string;
  reportBy?: string;
  request?: string;
}) {
  const [open, setOpen] = useState(false);
  const { t, i18n } = useTranslation();
  const actions = workActions(progress);
  const hasTiming = Boolean(progress.queuedAt || progress.engineStartedAt || progress.finishedAt);
  const canExpand = actions.length > 0 || hasTiming || request;
  const summary = reportBy ? <q>{label}</q> : <span>{label}</span>;
  return (
    <>
      {canExpand ? (
        <button type="button" className="channel-run__summary" aria-expanded={open}
          title={reportBy ? t("runProgress.latest", { name: reportBy }) : t("runProgress.records")}
          onClick={() => setOpen(!open)}>
          {summary}
          <Icon name={open ? "chevronUp" : "chevronDown"} size={14} />
        </button>
      ) : <span className="channel-run__summary">{summary}</span>}
      {progress.blocker && (
        <span className="channel-run__next">{t(`runProgress.next.${progress.blocker}`)}</span>
      )}
      {open && (
        <div className="channel-run__details">
          {request && <p>
            <span>{t(progress.intent === "followup" ? "runProgress.additional" : "runProgress.request")}</span>
            <bdi>{request}</bdi>
          </p>}
          {actions.length > 0 && (
            <ol className="channel-run__events" aria-label={t("runProgress.actions")}>
              {actions.map((action, index) => (
                <li key={index} data-activity={action.state}>
                  {index > 0 && <Icon name="chevronRight" size={14} />}
                  {t(activityLabel(action))}
                </li>
              ))}
            </ol>
          )}
          {hasTiming && (
            <details className="channel-run__timing">
              <summary>{t("runProgress.timing")}</summary>
              <ol aria-label={t("runProgress.times")}>
                {milestones(progress).map(({ key, at, seconds, label: step, activity }) => (
                  <li key={key} data-activity={activity?.state}>
                    <span>{t(step)}</span>
                    <time dateTime={at} title={new Date(at).toLocaleString(i18n.language)}>
                      {new Date(at).toLocaleTimeString(i18n.language, { hourCycle: "h23" })}
                    </time>
                    <span className="channel-run__offset">{seconds !== undefined &&
                      <>+{t("run.elapsedSeconds", { n: seconds.toLocaleString(i18n.language) })}</>}</span>
                  </li>
                ))}
              </ol>
            </details>
          )}
        </div>
      )}
    </>
  );
}

export function ChannelReplyProgress({ value }: { value: unknown }) {
  const { t } = useTranslation();
  const progress = channelProgress(value, true);
  if (!progress || (progress.phase === "replied" && !progress.blocker && !progress.outcome &&
      !progress.activities?.length)) return null;
  return (
    <div className="channel-run channel-run--reply small" data-phase={progress.phase} data-blocker={progress.blocker}>
      <ProgressDetails progress={progress} label={t(progressLabel(progress))} />
    </div>
  );
}

export function ChannelRunRow({ run, name, request }: { run: LiveRun; name: string; request?: string }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const { canStop, stop } = useStopRun();
  const progress = run.runProgress;
  if (!progress) return null;
  const work = run.projectWork;
  const phase = work?.phase;
  const title = requestPreview(request);
  const label = progressLabel(progress, phase);
  return (
    <div className="channel-run channel-run--active" data-blocker={progress.blocker}
      data-phase={label.startsWith("projectProgress.") ? phase : progress.phase}>
      <span className="channel-run__agent">
        <Icon name={progress.blocker ? "alert" : progress.phase === "queued" ? "clock" : "waiting"} size={16} />
        <strong>{name}</strong>
      </span>
      {work ? (
        <Link className="channel-run__link" title={work.title} to="/org/$orgId/issues/$number"
          params={{ orgId: org.id, number: String(work.issueNumber) }}>#{work.issueNumber} {work.title}</Link>
      ) : (
        <Link className="channel-run__link" to="/org/$orgId/threads/$threadId"
          params={{ orgId: org.id, threadId: run.threadId }} search={{ m: run.triggerMessageId ?? undefined }}>
          {title || t("runProgress.topic")}
        </Link>
      )}
      <ProgressDetails progress={progress} label={t(label)}
        reportBy={label.startsWith("runProgress.stage.") ? name : undefined}
        request={request && request !== (work?.title || title) ? request : undefined} />
      {org.role === "owner" && isStoppable(run) && canStop(run) &&
        <StopButton run={run} onStop={stop} place="row" />}
    </div>
  );
}
