import { useState } from "react";
import type { ChannelRunProgress, LiveRun } from "@vortoone/client";
import { channelProgress, elapsedSeconds, milestones, progressLabel } from "@vortoone/client/lib/channel-run-progress";
import { Icon } from "@vortoone/ui";
import { Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";
import { isStoppable, StopButton, useStopRun } from "@/components/StopRun";
import { useSecond } from "@/hooks/useSecond";
import "./channel-run-progress.css";

function Duration({ progress }: { progress: ChannelRunProgress }) {
  const { t } = useTranslation();
  const now = useSecond(Boolean(progress.queuedAt) && !progress.repliedAt && !progress.finishedAt);
  const seconds = elapsedSeconds(progress, now);
  if (seconds === undefined) return null;
  const duration = seconds < 60 ? t("run.elapsedSeconds", { n: seconds })
    : t("run.elapsedMinutes", { m: Math.floor(seconds / 60), s: seconds % 60 });
  return (
    <span className="channel-run__duration ac-num" aria-live="off">
      {progress.repliedAt ? <>· {t("runProgress.took", { duration })}</> : duration}
    </span>
  );
}

function ProgressDetails({ progress, label }: { progress: ChannelRunProgress; label: string }) {
  const [open, setOpen] = useState(false);
  const { t, i18n } = useTranslation();
  const times = milestones(progress);
  const summary = (
    <>
      <span>{label}</span>
      <Duration progress={progress} />
    </>
  );
  return (
    <>
      {!times.length ? <span className="channel-run__summary">{summary}</span> : <button type="button" className="channel-run__summary" aria-expanded={open}
        title={t("runProgress.times")} onClick={() => setOpen(!open)}>
        {summary}
        <Icon name={open ? "chevronUp" : "chevronDown"} size={14} />
      </button>}
      {progress.blocker && (
        <span className="channel-run__next">{t(`runProgress.next.${progress.blocker}`)}</span>
      )}
      {open && times.length > 0 && (
        <ol className="channel-run__events" aria-label={t("runProgress.times")}>
          {times.map(({ key, at, seconds, activity, label }) => (
            <li key={key} data-activity={activity?.state}>
              <span>{t(label)}</span>
              <time className="ac-num" dateTime={at} title={new Date(at).toLocaleString(i18n.language)}>
                {new Date(at).toLocaleTimeString(i18n.language, { hourCycle: "h23" })}
              </time>
              <span className="channel-run__offset ac-num">{seconds !== undefined &&
                <>+{t("run.elapsedSeconds", { n: seconds.toLocaleString(i18n.language) })}</>}</span>
            </li>
          ))}
        </ol>
      )}
    </>
  );
}

export function ChannelReplyProgress({ value }: { value: unknown }) {
  const { t } = useTranslation();
  const progress = channelProgress(value, true);
  return progress ? (
    <div className="channel-run channel-run--reply small" data-phase={progress.phase} data-blocker={progress.blocker}>
      <ProgressDetails progress={progress} label={t(progressLabel(progress))} />
    </div>
  ) : null;
}

export function ChannelRunRow({ run, name, request }: { run: LiveRun; name: string; request?: string }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const { canStop, stop } = useStopRun();
  const progress = run.runProgress;
  if (!progress) return null;
  const work = run.projectWork;
  const phase = work?.phase;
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
          {request || t("runProgress.topic")}
        </Link>
      )}
      <ProgressDetails progress={progress} label={t(label)} />
      {org.role === "owner" && isStoppable(run) && canStop(run) &&
        <StopButton run={run} onStop={stop} place="row" />}
    </div>
  );
}
