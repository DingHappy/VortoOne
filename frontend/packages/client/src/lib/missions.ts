import type { TFunction } from "i18next";
import type { Message, Mission, MissionSummary, PlanItem } from "../api/types";

/**
 * Topic goals (ADR-038 step 7; formerly missions, ADR 0029): the pure
 * pieces the topic, the pinned card and the goals list share. The plan is a
 * living checklist (no phases, no gates), drawn as one pixel cell per item.
 */

/** One cell of the plan strip: done (filled), doing (moving), waiting for you (outlined), stopped with the computer (dim outline), dropped (faint diagonal), to do (faint solid). */
export type PlanCell = "done" | "doing" | "waiting" | "stopped" | "dropped" | "todo";

/** The cell of one plan item. `offline`: what was being done stopped with the computer. */
export function planCell(status: PlanItem["status"], options: { offline?: boolean } = {}): PlanCell {
  if (status === "done") return "done";
  if (status === "doing") return options.offline ? "stopped" : "doing";
  if (status === "waiting_you") return "waiting";
  if (status === "dropped") return "dropped";
  return "todo";
}

/**
 * The strip from the plan's items, in order. Dropped items are left out, as
 * in "N de M itens" (`planCounts`), so the strip and the count agree.
 */
export function planCells(items: Pick<PlanItem, "status">[], options: { offline?: boolean } = {}): PlanCell[] {
  return items.filter((i) => i.status !== "dropped").map((i) => planCell(i.status, options));
}

/** The item titles in the strip's order (dropped left out), for each cell's tooltip. */
export function planCellTitles(items: Pick<PlanItem, "status" | "title">[]): string[] {
  return items.filter((i) => i.status !== "dropped").map((i) => i.title);
}

/**
 * The strip when only the counts are known (the Missões tab's list): done
 * first, then what waits for people, then as many moving cells as tasks
 * running, then what is left.
 */
export function cellsFromCounts(
  plan: { done: number; total: number; waiting: number },
  running = 0,
  options: { offline?: boolean } = {},
): PlanCell[] {
  const total = Math.max(0, plan.total);
  const done = Math.min(total, Math.max(0, plan.done));
  const waiting = Math.min(total - done, Math.max(0, plan.waiting));
  const doing = Math.min(total - done - waiting, Math.max(0, running));
  return [
    ...Array<PlanCell>(done).fill("done"),
    ...Array<PlanCell>(waiting).fill("waiting"),
    ...Array<PlanCell>(doing).fill(options.offline ? "stopped" : "doing"),
    ...Array<PlanCell>(total - done - waiting - doing).fill("todo"),
  ];
}

/** The item titles of a mission view's strip (empty when only the counts are known). */
export function missionCellTitles(m: Pick<Mission, "plan">): string[] {
  return planCellTitles(m.plan.items ?? []);
}

/**
 * The strip of a mission view: its plan items when the server sent them
 * (`plan.items`), else the counts (an older server), with what is in
 * progress (`plan.doing`) as the moving cells.
 */
export function missionCells(
  m: Pick<Mission, "plan" | "runningTasks">,
  options: { offline?: boolean } = {},
): PlanCell[] {
  const items = m.plan.items ?? [];
  if (items.some((i) => i.status !== "dropped")) return planCells(items, options);
  return cellsFromCounts(m.plan, m.plan.doing ?? m.runningTasks, options);
}

/** "N de M itens": dropped items don't count (same as the server's plan counts). */
export function planCounts(items: Pick<PlanItem, "status">[]) {
  const live = items.filter((i) => i.status !== "dropped");
  return {
    total: live.length,
    done: live.filter((i) => i.status === "done").length,
    doing: live.filter((i) => i.status === "doing").length,
    waiting: live.filter((i) => i.status === "waiting_you").length,
  };
}

/** A mission still being worked on (the pinned card's controls, the composer commands). */
export const isOpenMission = (m: Pick<Mission, "status">) =>
  m.status === "proposed" || m.status === "active" || m.status === "paused" || m.status === "awaiting_close";

/** What waits for people, in the order the cards show it ("2 decisões, 1 revisão"). */
export type WaitingKey = "decisions" | "provisional" | "deliveries";
export function waitingParts(m: Pick<Mission, "pending" | "canAct">): { key: WaitingKey; count: number }[] {
  if (!m.canAct) return [];
  const parts: { key: WaitingKey; count: number }[] = [
    { key: "decisions", count: m.pending.decisions },
    { key: "provisional", count: m.pending.provisional },
    { key: "deliveries", count: m.pending.deliveries },
  ];
  return parts.filter((p) => p.count > 0);
}

/** "Esperando você: 2 decisões, 1 revisão" (empty when nothing waits for this person). */
export function waitingText(t: TFunction, m: Pick<Mission, "pending" | "canAct">): string {
  return waitingParts(m)
    .map((p) => t(`missions.waiting.${p.key}`, { count: p.count }))
    .join(", ");
}

/** "1 h 25", "14 min", "40 s": a span in the person's language. */
/** How often an elapsed label must tick: 1 s under a minute, 15 s under an hour, then a minute. */
export function tickFor(ageSeconds: number): number {
  if (ageSeconds < 60) return 1000;
  if (ageSeconds < 3600) return 15_000;
  return 60_000;
}

export function formatSpan(t: TFunction, seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return t("missions.span.s", { s });
  const m = Math.floor(s / 60);
  if (m < 60) return t("missions.span.m", { m });
  const h = Math.floor(m / 60);
  const rest = m % 60;
  if (h < 24)
    return rest ? t("missions.span.hm", { h, m: String(rest).padStart(2, "0") }) : t("missions.span.h", { h });
  return t("missions.span.d", { count: Math.floor(h / 24) });
}

/** `/summary`: the counts as lines in the person's language (the server's text is English). */
export type SummaryKey = "plan" | "doing" | "running" | "decisions" | "provisional" | "waiting";
export function summaryParts(s: MissionSummary): { key: SummaryKey; count: number; total?: number }[] {
  const parts: { key: SummaryKey; count: number; total?: number }[] = [
    { key: "plan", count: s.plan.done, total: s.plan.total },
    { key: "doing", count: s.plan.doing },
    { key: "running", count: s.running },
    { key: "decisions", count: s.pendingDecisions },
    { key: "provisional", count: s.provisionalDecisions },
    { key: "waiting", count: s.plan.waiting },
  ];
  return parts.filter((p) => p.key === "plan" || p.count > 0);
}

/** Composer commands (English, like the server's): `/mission <goal>`, `/stop`, `/pause`, `/resume`, `/summary`, `/plan`. */
export const MISSION_COMMANDS = ["mission", "stop", "pause", "resume", "summary", "plan"] as const;
export type MissionCommand = (typeof MISSION_COMMANDS)[number];

export function parseMissionCommand(text: string): { command: MissionCommand; arg: string } | null {
  const m = /^\/(mission|stop|pause|resume|summary|plan)(?:\s+([\s\S]*))?$/i.exec(text.trim());
  if (!m?.[1]) return null;
  const command = m[1].toLowerCase() as MissionCommand;
  const arg = (m[2] ?? "").trim();
  if (command === "mission" && !arg) return null;
  if (command !== "mission" && arg) return null;
  return { command, arg };
}

// ── Message meta ─────────────────────────────────────────────────────────────

const obj = (v: unknown): Record<string, unknown> | null =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
const str = (v: unknown) => (typeof v === "string" ? v : "");

export function missionCardRef(meta: Message["meta"], key: "missionDecision" | "missionDelivery") {
  const p = obj(meta?.[key]);
  return p && str(p.id) && str(p.missionId) ? { id: str(p.id), missionId: str(p.missionId) } : null;
}

/** A commit as people may see it: the first 7 characters ("a1b2c3d"). */
export const shortSha = (sha: string | null | undefined) => (sha ? sha.slice(0, 7) : "");

/**
 * The server's notices about a computer and its tasks (offline, back, a task that ended) and, ADR 0036 §8,
 * an agent's folder request on it (`machine_access_requested|granted|denied|expired`, params
 * `agent`, `folder`, `computer`, optional `command`): event lines.
 */
export function taskNoticeOf(meta: Message["meta"]): { code: string; params: Record<string, string> } | null {
  const code = str(meta?.bodyCode);
  if (!/^machine_(offline|task_[a-z]+|access_(requested|granted|denied|expired))$/.test(code)) return null;
  const params = obj(meta?.bodyParams) ?? {};
  return { code, params: Object.fromEntries(Object.entries(params).map(([k, v]) => [k, String(v ?? "")])) };
}
