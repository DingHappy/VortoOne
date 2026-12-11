import { ApiError, type CodexRuntime, type CodexSessionEvent, type CodexSessionScope, keys } from "@vortoone/client";
import { contiguousCodexEvents, mergeCodexEvents } from "@vortoone/client/lib/codex-session-events";
import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useApi } from "@/api/context";

const denied = (error: unknown) => error instanceof ApiError && [401, 403, 404].includes(error.status);

/** Private stream state belongs to one viewer and Session. Only the directory lives in the shared query client. */
export function useCodexRuntime(orgId: string, agentId: string, sessionId: string, viewerId: string) {
  const api = useApi();
  const cache = useQueryClient();
  const scope = useMemo<CodexSessionScope>(() => ({ orgId, agentId, sessionId }), [agentId, orgId, sessionId]);
  const [runtime, setRuntime] = useState<CodexRuntime>();
  const [events, setEvents] = useState<CodexSessionEvent[]>([]);
  const [cursor, setCursor] = useState<string | number | null>(null);
  const [incomplete, setIncomplete] = useState(false);
  const [connected, setConnected] = useState(false);
  const [syncedAt, setSyncedAt] = useState<Date>();
  const [error, setError] = useState<unknown>();
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const refresh = useRef<() => Promise<void>>(async () => {});
  const access = useRef(0);
  const retry = useCallback(() => setAttempt((current) => current + 1), []);

  useEffect(() => {
    const lifetime = new AbortController();
    let connection: AbortController | undefined;
    let pendingRefresh: Promise<void> | undefined;
    let reloadNeeded = false;
    let snapshotAt = 0;
    access.current += 1;

    const clearPrivateState = () => {
      access.current += 1;
      setRuntime(undefined);
      setEvents([]);
      setCursor(null);
    };
    const setSnapshot = (snapshot: CodexRuntime) => {
      if (lifetime.signal.aborted) return;
      setRuntime((previous) => previous && previous.lastSeq > snapshot.lastSeq ? previous : snapshot);
      snapshotAt = Date.now();
      setSyncedAt(new Date());
    };

    const readRuntime = () => {
      // If requests arrive during a read, finish it and read once more for the latest change.
      reloadNeeded = true;
      pendingRefresh ??= (async () => {
        while (reloadNeeded && !lifetime.signal.aborted) {
          reloadNeeded = false;
          try {
            setSnapshot(await api.agents.codexRuntime(scope));
          } catch (failure) {
            if (lifetime.signal.aborted) return;
            if (denied(failure)) clearPrivateState();
            setError(failure);
            setConnected(false);
            connection?.abort();
            return;
          }
        }
      })().finally(() => { pendingRefresh = undefined; });
      return pendingRefresh;
    };
    refresh.current = readRuntime;

    const directoryKey = keys.codexSessionDirectory(orgId, agentId, viewerId);
    const restart = () => connection?.abort();
    const offline = () => {
      setConnected(false);
      restart();
    };
    window.addEventListener("online", restart);
    window.addEventListener("offline", offline);

    async function connect() {
      let retryMs = 500;
      while (!lifetime.signal.aborted) {
        connection = new AbortController();
        let watchdog: ReturnType<typeof setTimeout> | undefined;
        const watch = () => {
          clearTimeout(watchdog);
          watchdog = setTimeout(() => connection?.abort(), 25_000);
        };
        try {
          const initial = await api.agents.codexRuntime(scope);
          if (lifetime.signal.aborted) return;
          setSnapshot(initial);
          if (!initial.managed) return;

          const history = await api.agents.codexHistory(scope);
          if (lifetime.signal.aborted) return;
          setEvents(mergeCodexEvents(history.items));
          setCursor(history.nextCursor);
          setIncomplete(history.incomplete);
          let after = initial.lastSeq;
          watch();
          await api.agents.streamCodexEvents(scope, after, (batch) => {
            if (lifetime.signal.aborted || connection?.signal.aborted) return;
            watch();
            retryMs = 500;
            const incoming = contiguousCodexEvents(batch, after);
            if (incoming === null) {
              connection?.abort();
              return;
            }
            setError(undefined);
            setConnected(true);
            setSyncedAt(new Date());
            if (Date.now() - snapshotAt > 10_000) void readRuntime();
            if (!incoming.length) return;
            after = incoming.at(-1)?.seq ?? after;
            setEvents((previous) => mergeCodexEvents(previous, incoming));
            if (incoming.some((event) => event.type === "runtime" || event.type === "turn/started" ||
              event.type === "turn/completed" || event.type === "serverRequest/resolved" || event.type === "serverRequest/denied")) {
              void readRuntime();
              void cache.invalidateQueries({ queryKey: directoryKey });
            }
          }, connection.signal);
        } catch (failure) {
          if (lifetime.signal.aborted) return;
          if (denied(failure)) {
            clearPrivateState();
            setError(failure);
            setConnected(false);
            return;
          }
          if (!connection.signal.aborted) setError(failure);
        } finally {
          clearTimeout(watchdog);
        }
        if (lifetime.signal.aborted) return;
        setConnected(false);
        await new Promise<void>((resolve) => {
          const finish = () => {
            clearTimeout(timer);
            lifetime.signal.removeEventListener("abort", finish);
            resolve();
          };
          const timer = setTimeout(finish, retryMs);
          lifetime.signal.addEventListener("abort", finish, { once: true });
        });
        retryMs = Math.min(retryMs * 2, 5000);
      }
    }

    void connect();
    return () => {
      lifetime.abort();
      connection?.abort();
      window.removeEventListener("online", restart);
      window.removeEventListener("offline", offline);
      refresh.current = async () => {};
    };
  }, [agentId, api, attempt, cache, orgId, scope, viewerId]);

  async function loadOlder() {
    if (cursor == null || loadingOlder) return;
    const generation = access.current;
    setLoadingOlder(true);
    try {
      const page = await api.agents.codexHistory(scope, cursor);
      if (access.current !== generation) return;
      setEvents((previous) => mergeCodexEvents(page.items, previous));
      setCursor(page.nextCursor);
      setIncomplete((value) => value || page.incomplete);
    } catch (failure) {
      if (access.current !== generation) return;
      if (denied(failure)) retry();
      setError(failure);
    } finally {
      setLoadingOlder(false);
    }
  }

  return {
    scope, runtime, events, cursor, incomplete, connected, syncedAt, error, loadingOlder, loadOlder,
    refresh: () => refresh.current(), retry,
  };
}
