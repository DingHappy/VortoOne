import { ApiError, type CodexCommand, type CodexCommandReceipt, type CodexSessionScope, newClientId } from "@vortoone/client";
import { useEffect, useRef, useState } from "react";
import { useApi } from "@/api/context";
import { sessionStore } from "@/lib/storage";

const confirmed = (receipt: CodexCommandReceipt) => ["queued", "accepted", "completed"].includes(receipt.status);
const unresolved = (receipt: CodexCommandReceipt) => ["sending", "unknown"].includes(receipt.status);

type Pending = { id: string; draftAt?: number };

function readPending(key: string): Pending | null {
  try {
    const data = JSON.parse(sessionStore.get(key) ?? "null") as Partial<Pending> | null;
    return typeof data?.id === "string" ? { id: data.id, draftAt: data.draftAt } : null;
  } catch {
    return null;
  }
}

/** A lost response is checked against its original ID before the composer accepts more input. */
export function useCodexCommands(scope: CodexSessionScope, localKey: string, connected: boolean,
  refresh: () => Promise<void>, restoreConfirmation: (draftAt: number) => void) {
  const api = useApi();
  const storageKey = `agentes.codex.receipt.${localKey}`;
  const [pending, setPending] = useState(() => readPending(storageKey));
  const [receipt, setReceipt] = useState<CodexCommandReceipt>();
  const [error, setError] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  const inflight = useRef(false);
  const command = useRef<CodexCommand | null>(null);
  const onConfirmed = useRef<(() => void) | null>(null);

  function remember(value: Pending | null) {
    setPending(value);
    if (value) sessionStore.set(storageKey, JSON.stringify(value));
    else sessionStore.remove(storageKey);
  }

  function acknowledge(result: CodexCommandReceipt) {
    setReceipt(result);
    if (confirmed(result)) {
      if (onConfirmed.current) onConfirmed.current();
      else if (pending?.draftAt !== undefined) restoreConfirmation(pending.draftAt);
    }
    if (!unresolved(result)) {
      remember(null);
      command.current = null;
      onConfirmed.current = null;
    }
    void refresh();
  }

  async function check() {
    if (!pending || inflight.current || !connected) return;
    inflight.current = true;
    setBusy(true);
    setError(undefined);
    try {
      acknowledge(await api.agents.codexCommandReceipt(scope, pending.id));
    } catch (failure) {
      // If the server has no record, keep the original ID when the payload is still available in this tab.
      if (failure instanceof ApiError && failure.code === "unknown_command" && !command.current) remember(null);
      setError(failure);
    } finally {
      inflight.current = false;
      setBusy(false);
    }
  }

  async function post(payload: CodexCommand) {
    inflight.current = true;
    setBusy(true);
    setError(undefined);
    try {
      acknowledge(await api.agents.codexCommand(scope, payload));
    } catch (failure) {
      if (failure instanceof ApiError && failure.status < 500) {
        remember(null);
        command.current = null;
        onConfirmed.current = null;
        void refresh();
      }
      setError(failure);
    } finally {
      inflight.current = false;
      setBusy(false);
    }
  }

  async function send(fields: Omit<CodexCommand, "commandId">, accepted?: () => void, draftAt?: number) {
    if (pending || inflight.current || !connected) return;
    setReceipt(undefined);
    const payload = { ...fields, commandId: newClientId() };
    command.current = payload;
    onConfirmed.current = accepted ?? null;
    remember({ id: payload.commandId, draftAt });
    await post(payload);
  }

  async function retry() {
    if (inflight.current || !connected || !command.current) return;
    // Check before resubmission. The server enforces idempotency with the same payload and ID.
    const payload = command.current;
    inflight.current = true;
    setBusy(true);
    try {
      acknowledge(await api.agents.codexCommandReceipt(scope, payload.commandId));
    } catch (failure) {
      if (failure instanceof ApiError && failure.code === "unknown_command") {
        await post(payload);
        return;
      }
      setError(failure);
    } finally {
      inflight.current = false;
      setBusy(false);
    }
  }

  // Pending writes stay visible across a reload. Reconnection only reads the receipt.
  useEffect(() => {
    if (connected && pending && !inflight.current && !receipt) void check();
    // The operation is scoped to the current mount and these receipt coordinates.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [connected, pending]);

  return { send, busy, pending, receipt, error, check, retry, canRetry: Boolean(command.current) && !receipt };
}
