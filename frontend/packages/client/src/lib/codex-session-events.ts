import type { CodexCommandAction, CodexEventBatch, CodexSessionEvent } from "../api/types";

export interface CodexTimelineEntry {
  id: string;
  turnId?: string;
  kind: "user" | "assistant" | "plan" | "command" | "diff" | "turn" | "notice";
  text: string;
  details?: string;
  status?: string;
  exitCode?: number;
}

const object = (value: unknown): Record<string, unknown> | undefined =>
  value !== null && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : undefined;
const string = (value: unknown): string | undefined => typeof value === "string" ? value : undefined;

/** Snapshot/history overlap is expected. An incoming hole is recovered from the server. */
export function contiguousCodexEvents(batch: CodexEventBatch, after: number): CodexSessionEvent[] | null {
  if (batch.reset) return null;
  const incoming = mergeCodexEvents(batch.events).filter(({ seq }) => seq > after);
  return incoming.every(({ seq }, index) => seq === after + index + 1) &&
    batch.lastSeq <= after + incoming.length ? incoming : null;
}

export function mergeCodexEvents(...groups: CodexSessionEvent[][]): CodexSessionEvent[] {
  return [...new Map(groups.flat().map((event) => [event.seq, event])).values()].sort((a, b) => a.seq - b.seq);
}

/** Replaces incremental text with the finalized item, keyed by turn and item. */
export function codexTimeline(events: CodexSessionEvent[]): CodexTimelineEntry[] {
  const rows = new Map<string, CodexTimelineEntry>();
  const complete = new Set<string>();

  for (const event of events) {
    const payload = event.params ?? {};
    const turn = object(payload.turn);
    const turnId = event.turnId ?? string(payload.turnId) ?? string(turn?.id);
    const item = object(payload.item);
    const itemId = event.itemId ?? string(payload.itemId) ?? string(item?.id);
    const id = itemId ? `${turnId ?? ""}:${itemId}` : `${turnId ?? ""}:${event.type}`;
    const previous = rows.get(id);
    const delta = string(payload.delta);
    switch (event.type) {
      case "input": {
        const text = string(payload.text);
        if (text) rows.set(`input:${event.seq}`, { id: `input:${event.seq}`, turnId, kind: "user", text });
        break;
      }
      case "item/agentMessage/delta":
      case "item/plan/delta":
        if (itemId && delta && !complete.has(id)) rows.set(id, {
          id, turnId, kind: event.type === "item/plan/delta" ? "plan" : "assistant", text: (previous?.text ?? "") + delta,
        });
        break;
      case "item/commandExecution/outputDelta":
        if (itemId && delta && !complete.has(id)) rows.set(id, {
          id, turnId, kind: "command", text: previous?.text ?? "", details: (previous?.details ?? "") + delta,
        });
        break;
      case "item/started":
      case "item/completed": {
        if (!itemId || !item || complete.has(id)) break;
        if (event.type === "item/completed") complete.add(id);
        if (item.type === "agentMessage" || item.type === "plan") {
          rows.set(id, {
            id, turnId, kind: item.type === "plan" ? "plan" : "assistant", text: string(item.text) || previous?.text || "",
          });
        } else if (item.type === "commandExecution") {
          rows.set(id, {
            id, turnId, kind: "command", text: string(item.command) ?? previous?.text ?? "",
            details: string(item.aggregatedOutput) ?? previous?.details,
            status: string(item.status), exitCode: typeof item.exitCode === "number" ? item.exitCode : undefined,
          });
        } else if (item.type === "fileChange" && Array.isArray(item.changes)) {
          const details = item.changes.map((change) => {
            const value = object(change);
            return [string(value?.path), string(value?.diff)].filter(Boolean).join("\n");
          }).filter(Boolean).join("\n\n");
          if (details) rows.set(id, { id, turnId, kind: "diff", text: "", details });
        }
        break;
      }
      case "turn/plan/updated": {
        const steps = Array.isArray(payload.plan) ? payload.plan.map((row) => string(object(row)?.step)).filter(Boolean) : [];
        const text = [string(payload.explanation), ...steps].filter(Boolean).join("\n");
        if (text) rows.set(id, { id, turnId, kind: "plan", text });
        break;
      }
      case "turn/diff/updated": {
        const details = string(payload.diff);
        if (details) rows.set(id, { id, turnId, kind: "diff", text: "", details });
        break;
      }
      case "turn/completed":
        rows.set(id, {
          id, turnId, kind: "turn", status: string(turn?.status ?? payload.status),
          text: string(object(turn?.error)?.message ?? payload.message) ?? "",
        });
        break;
      case "request/denied":
      case "serverRequest/denied":
        rows.set(`${id}:${event.seq}`, { id: `${id}:${event.seq}`, turnId, kind: "notice", text: "" });
        break;
    }
  }

  return [...rows.values()];
}

/** Feed Enter to Codex only after the IME has finished composing. */
export function codexEnterAction(event: {
  key: string;
  shiftKey: boolean;
  metaKey: boolean;
  ctrlKey: boolean;
  isComposing: boolean;
  keyCode: number;
}, status: string): Extract<CodexCommandAction, "send" | "enqueue" | "steer"> | null {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing || event.keyCode === 229) return null;
  if (status === "idle") return "send";
  if (status === "running") return event.metaKey || event.ctrlKey ? "steer" : "enqueue";
  if (status === "waiting" && !event.metaKey && !event.ctrlKey) return "enqueue";
  return null;
}
