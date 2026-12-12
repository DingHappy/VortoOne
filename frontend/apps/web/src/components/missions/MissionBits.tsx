import type {
  Mission,
  ThreadMissionSummary,
} from "@vortoone/client";
import { type PlanCell, tickFor } from "@vortoone/client/lib/missions";
import { Chip, type IconName, PlanStrip } from "@vortoone/ui";
import { type ReactNode, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { AgentAvatar, AgentSpinner } from "@/components/AgentAvatar";
import { useOrg } from "@/components/org-context";
import { colorOf } from "@/components/Sky";
import { useDirectory } from "@/hooks/useDirectory";
import "./missions.css";

/**
 * Pieces every topic-goal screen shares: the plan strip in the agent's tones,
 * the state chip (an icon and a word, never a dot) and a ticking clock.
 */

/** Re-renders every `ms` while `active` (live durations). */
export function useNow(active: boolean, ms = 1000) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(timer);
  }, [active, ms]);
  return now;
}

/** A clock for "há 58 s": every second at first, coarser as the time grows (`tickFor`). */
export function useElapsedNow(since: string | null | undefined, active: boolean) {
  const start = since ? Date.parse(since) : Number.NaN;
  const [now, setNow] = useState(() => Date.now());
  const ms = tickFor(Number.isFinite(start) ? (now - start) / 1000 : 0);
  useEffect(() => {
    if (!active) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(timer);
  }, [active, ms]);
  return now;
}

/** "4 de 12 itens" as pixels, in the mission agent's own tones; `titles` (the items') give each cell a tooltip. */
export function MissionStrip({
  cells,
  agentId,
  label,
  titles,
}: {
  cells: PlanCell[];
  agentId: string;
  label: string;
  titles?: string[];
}) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const dir = useDirectory(org.id);
  if (cells.length === 0) return null;
  const hints = cells.map((cell, i) => {
    const status = t(`missions.strip.${cell}` as const);
    const title = titles?.[i];
    return title ? t("missions.strip.cell", { title, status }) : status;
  });
  return <PlanStrip cells={cells} color={colorOf(dir.agentById.get(agentId))} label={label} titles={hints} />;
}

export type MissionStatusKey =
  | "needsYou"
  | "proposed"
  | "queued"
  | "working"
  | "active"
  | "paused"
  | "awaitingClose"
  | "readyToClose"
  | "done"
  | "canceled";

export function missionStatusKey(
  m: Pick<Mission, "status" | "runningTasks" | "pending" | "canAct" | "latestStep">,
): MissionStatusKey {
  if (m.status === "done" || m.status === "canceled" || m.status === "proposed" || m.status === "paused") {
    return m.status;
  }
  // Everything done, nothing runs: on whoever concludes it (the others read "Pronta para concluir").
  if (m.status === "awaiting_close") return m.canAct ? "awaitingClose" : "readyToClose";
  const waiting = m.canAct && m.pending.decisions + m.pending.provisional + m.pending.deliveries > 0;
  if (waiting) return "needsYou";
  if (m.latestStep?.status === "queued") return "queued";
  return m.runningTasks > 0 ? "working" : "active";
}

/** The same state from a thread row's summary (`working`: an agent run in the thread). */
export function missionSummaryStatusKey(m: Pick<ThreadMissionSummary, "status" | "waitingYou">, working: boolean) {
  if (m.status === "done" || m.status === "canceled" || m.status === "proposed" || m.status === "paused") {
    return m.status;
  }
  if (m.status === "awaiting_close") return m.waitingYou > 0 ? "awaitingClose" : "readyToClose";
  if (m.waitingYou > 0) return "needsYou";
  return working ? "working" : "active";
}

const STATUS_ICON: Record<MissionStatusKey, IconName> = {
  needsYou: "waiting",
  proposed: "document",
  queued: "clock",
  working: "spinner",
  active: "play",
  paused: "pause",
  awaitingClose: "flag",
  readyToClose: "flag",
  done: "check",
  canceled: "close",
};

export function MissionStatusChip({
  mission,
  status,
  agentId,
}: {
  mission?: Pick<Mission, "status" | "runningTasks" | "pending" | "canAct" | "agentId" | "latestStep" | "pendingNote">;
  /** A state already known (a thread row's summary). */
  status?: MissionStatusKey;
  /** Whose work it is ("Trabalhando" in that agent's tones); the mission's agent by default. */
  agentId?: string;
}) {
  const { t } = useTranslation();
  const key = status ?? (mission ? missionStatusKey(mission) : "active");
  const who = agentId ?? mission?.agentId;
  return (
    <Chip
      icon={STATUS_ICON[key]}
      lead={key === "working" && who ? <AgentSpinner agentId={who} /> : undefined}
      tone={key === "needsYou" || key === "awaitingClose" ? "waiting" : "neutral"}
      title={mission?.pendingNote ?? undefined}
    >
      {key === "queued" ? t("channelBoard.queued") : t(`missions.status.${key}`)}
    </Chip>
  );
}

/**
 * A mission card's header (the Missões tab, the link card in a conversation):
 * the agent's avatar | the title and, on the same left edge right under it,
 * one quiet meta line; `right` (the status chip, a menu) at the end.
 */
export function MissionHead({
  agentId,
  agentName,
  title,
  meta,
  right,
  running,
}: {
  agentId: string;
  agentName: string;
  /** The title (a link, or plain text). */
  title: ReactNode;
  /** The meta line's parts, joined by a quiet "·". */
  meta: ReactNode[];
  right?: ReactNode;
  running?: boolean;
}) {
  const parts = meta.filter(Boolean);
  return (
    <div className="mi-head ac-mediarow">
      <span className="ac-mediarow__face">
        <AgentAvatar agentId={agentId} name={agentName} size="md" running={running} />
      </span>
      <div className="ac-mediarow__head mi-head__t">
        <h3>{title}</h3>
      </div>
      {right && <div className="mi-head__r ac-mediarow__end ac-mediarow__end--wrap">{right}</div>}
      <div className="ac-mediarow__body">
        {parts.length > 0 && (
          <p className="mi-head__meta">
            {parts.map((part, i) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: fixed parts in a fixed order
              <span key={i} className="mi-head__part">
                {i > 0 && (
                  <span className="mi-head__dot" aria-hidden="true">
                    ·
                  </span>
                )}
                {part}
              </span>
            ))}
          </p>
        )}
      </div>
    </div>
  );
}

