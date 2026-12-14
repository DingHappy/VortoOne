import type { TFunction } from "i18next";
import type { OffsiteBackup, OffsiteRun } from "../api/types";
import { formatBytes } from "./files";
import { keepWhole, relativeTime } from "./format";

/** What the off-site backup card says on top: a word, and whether it waits on the owner (colors only say state). */
export type OffsiteStatus = "off" | "paused" | "incomplete" | "failing" | "waiting" | "working";

export function offsiteStatus(b: OffsiteBackup): OffsiteStatus {
  if (b.state === "off") return b.paused ? "paused" : "off";
  if (b.state === "incomplete") return "incomplete";
  if ((b.backup && !b.backup.ok) || (b.drill && !b.drill.ok)) return "failing";
  return b.backup?.ok ? "working" : "waiting";
}

/** The chip's tone: `waiting` only where the owner has something to do on the server; `done` once it works. */
export const offsiteTone = (status: OffsiteStatus): "neutral" | "waiting" | "done" =>
  status === "incomplete" || status === "failing" ? "waiting" : status === "working" ? "done" : "neutral";

/** A failed run: when, why, how many in a row, and when it last worked. */
function failedLine(
  t: TFunction,
  locale: string,
  key: "storage.offsite.backupFailed" | "storage.offsite.drillFailed",
  run: OffsiteRun,
  now: Date,
) {
  const failed = t(key, {
    when: relativeTime(t, locale, run.at, now),
    error: run.error ?? "",
    count: run.failures,
  });
  const last = run.lastOk
    ? t("storage.offsite.lastOk", {
        when: relativeTime(t, locale, run.lastOk, now),
      })
    : t("storage.offsite.neverOk");
  return `${failed} ${last}`;
}

/**
 * The card's lines when it is on: where the copies go and how many are kept, the last backup, the last weekly check.
 * Nothing when off, paused or incomplete: the card says what to do instead.
 */
export function offsiteLines(t: TFunction, locale: string, b: OffsiteBackup, now = new Date()): string[] {
  if (b.state !== "on") return [];
  const lines = [
    t("storage.offsite.where", {
      bucket: b.store.bucket,
      keep: b.keep,
      hour: b.hour,
    }),
  ];
  const { backup, drill } = b;
  if (b.running) lines.push(t("storage.offsite.running"));
  else if (!backup) lines.push(t("storage.offsite.backupNone", { hour: b.hour }));
  else if (backup.ok)
    lines.push(
      t(backup.bytes === null ? "storage.offsite.backupOkNoSize" : "storage.offsite.backupOk", {
        when: relativeTime(t, locale, backup.at, now),
        size: keepWhole(formatBytes(locale, backup.bytes ?? 0)),
      }),
    );
  else lines.push(failedLine(t, locale, "storage.offsite.backupFailed", backup, now));
  if (!drill) lines.push(t("storage.offsite.drillNone"));
  else if (drill.ok)
    lines.push(
      t("storage.offsite.drillOk", {
        when: relativeTime(t, locale, drill.at, now),
        count: drill.copies ?? 0,
      }),
    );
  else lines.push(failedLine(t, locale, "storage.offsite.drillFailed", drill, now));
  return lines;
}
