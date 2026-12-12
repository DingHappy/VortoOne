import { useState } from "react";
import type { ChannelRunProgress, LiveRun } from "@vortoone/client";
import { channelProgress, elapsedSeconds, milestones, progressPhase } from "@vortoone/client/lib/channel-run-progress";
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
  if (!times.length) return <span className="channel-run__summary">{summary}</span>;
  return (
    <>
      <button type="button" className="channel-run__summary" aria-expanded={open}
        title={t("runProgress.times")} onClick={() => setOpen(!open)}>
        {summary}
        <Icon name={open ? "chevronUp" : "chevronDown"} size={14} />
      </button>
      {open && (
        <ol className="channel-run__events" aria-label={t("runProgress.times")}>
          {times.map(({ key, at, seconds }) => (
            <li key={key}>
              <span>{t(`runProgress.${key}`)}</span>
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
    <div className="channel-run channel-run--reply small" data-phase={progress.phase}>
      <ProgressDetails progress={progress} label={t(`runProgress.${progress.phase}`)} />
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
  // Keep concrete project observations when they are more specific than the execution phase.
  const specific = phase && (["edited", "checking", "waiting", "failed", "quota", "unchanged", "stopped", "unknown"].includes(phase)
    || (phase === "preparing" && progress.phase === "preparing"));
  const label = specific && progress.phase !== "blocked"
    ? t(`projectProgress.${phase}`) : t(`runProgress.${progressPhase(progress)}`);
  return (
    <div className="channel-run channel-run--active" data-phase={specific ? phase : progress.phase}>
      <span className="channel-run__agent">
        <Icon name={progress.phase === "queued" ? "clock" : "waiting"} size={16} />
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
      <ProgressDetails progress={progress} label={label} />
      {org.role === "owner" && isStoppable(run) && canStop(run) &&
        <StopButton run={run} onStop={stop} place="row" />}
    </div>
  );
}
