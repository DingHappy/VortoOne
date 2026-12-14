import type { TFunction } from "i18next";
import type { RemovalPreview } from "../api/types";
import { joinNames } from "./format";

/**
 * What the confirmation of "Remover do workspace" (or "Sair do workspace") says, one fact per line, from the server's
 * preview: their access ends, who answers for their agents, which agents lose a plan of theirs, their computers and
 * routines, what goes to the successor when one is chosen (docs/DEPARTURE_HANDOVER.md), and that the messages stay.
 * Pure, for the web and the phone app.
 */
export function removalLines(
  t: TFunction,
  p: RemovalPreview,
  who: { name: string; org: string; mine: boolean; meId: string; drive?: boolean },
): string[] {
  const { name, mine } = who;
  const names = (list: { name: string }[]) =>
    joinNames(
      list.map((x) => x.name),
      t,
    );
  const heir = p.heir ? (p.heir.userId === who.meId ? t("members.remove.you") : p.heir.name) : "";
  const own = mine ? "Mine" : "";
  const lines = [
    mine ? t("members.remove.accessMine") : t("members.remove.access", { name, org: who.org }),
    p.agents.length > 0 &&
      p.heir &&
      t(`members.remove.agents${own}`, { count: p.agents.length, name, heir, names: names(p.agents) }),
    p.losePlan.length > 0 &&
      t(`members.remove.losePlan${own}`, { count: p.losePlan.length, name, names: names(p.losePlan) }),
    p.computers.length > 0 &&
      t(`members.remove.computers${own}`, { count: p.computers.length, name, names: names(p.computers) }),
    // With a successor their routines are counted with what goes to them; without one they only pause.
    !p.handover && p.routines > 0 && t(`members.remove.routines${own}`, { count: p.routines, name }),
    ...(p.handover && p.heir ? handoverLines(t, p.handover, name, p.heir.name) : []),
    // Their Drive: moved to the successor when ticked, otherwise deleted with their space after 7 days.
    !mine &&
      (p.driveFiles ?? 0) > 0 &&
      (who.drive && p.heir
        ? t("members.remove.handover.driveMoved", { count: p.driveFiles, name, heir: p.heir.name })
        : t("members.remove.handover.driveKept", { count: p.driveFiles, name })),
    mine ? t("members.remove.messagesMine") : t("members.remove.messages", { name }),
  ];
  return lines.filter((l): l is string => typeof l === "string");
}

const HANDOVER_KINDS = ["missions", "cards", "routines", "requests", "channels"] as const;

/** One line per kind that goes to the successor, then what they can't see; or that there is nothing to hand over. */
function handoverLines(
  t: TFunction,
  h: NonNullable<RemovalPreview["handover"]>,
  name: string,
  heir: string,
): string[] {
  const lines = HANDOVER_KINDS.filter((kind) => h[kind] > 0).map((kind) =>
    t(`members.remove.handover.${kind}`, { count: h[kind], name, heir }),
  );
  if (lines.length === 0 && h.skipped === 0) return [t("members.remove.handover.nothing", { name, heir })];
  if (h.skipped > 0) lines.push(t("members.remove.handover.skipped", { count: h.skipped, heir }));
  return lines;
}
