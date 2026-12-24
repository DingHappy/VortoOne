import { useBlocker } from "@tanstack/react-router";
import { WorkbenchApiError, type WorkbenchDesk } from "@vortoone/client";
import { useCallback, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useWorkbench } from "./WorkbenchProvider";

export interface FileDraft {
  sessionId: string;
  path: string;
  saved: string;
  content: string;
  sha: string;
  loading?: boolean;
  saving?: boolean;
  error?: string;
  conflict?: boolean;
  savedLines?: number;
}

function fileKey(sessionId: string, path: string) {
  return JSON.stringify([sessionId, path]);
}

export function isDirty(file: FileDraft) {
  return file.content !== file.saved;
}

/** Edits survive same-desk view changes. Leaving the mounted desk requires an explicit discard. */
export function useWorktreeFiles(desk: WorkbenchDesk) {
  const { t } = useTranslation();
  const { client, bumpDiffRevision } = useWorkbench();
  const [files, setFiles] = useState(new Map<string, FileDraft>());
  // The synchronous snapshot also guards two keyboard saves before React renders.
  const latest = useRef(files);
  const viewers = useRef(new Map<string, number>());
  const put = useCallback((file: FileDraft) => {
    const next = new Map(latest.current);
    next.set(fileKey(file.sessionId, file.path), file);
    latest.current = next;
    setFiles(next);
  }, []);

  const drafts = [...files.values()].filter(isDirty);
  const retain = useCallback((sessionId: string, path: string) => {
    const key = fileKey(sessionId, path);
    viewers.current.set(key, (viewers.current.get(key) ?? 0) + 1);
  }, []);
  const release = useCallback((sessionId: string, path?: string) => {
    if (path) {
      const key = fileKey(sessionId, path);
      const remaining = (viewers.current.get(key) ?? 1) - 1;
      if (remaining) {
        viewers.current.set(key, remaining);
        return;
      }
      viewers.current.delete(key);
    }
    const next = new Map(latest.current);
    for (const [key, file] of next) {
      if (file.sessionId !== sessionId || (path && file.path !== path)) continue;
      // When a pane closes only its edits survive. A deleted session has no remaining panes.
      if (!path || !isDirty(file)) next.delete(key);
    }
    if (next.size === latest.current.size) return;
    latest.current = next;
    setFiles(next);
  }, []);
  useBlocker({
    disabled: drafts.length === 0,
    shouldBlockFn: ({ current, next }) => {
      if (current.pathname === next.pathname && next.routeId === "/workbench/$deskId") {
        const { sessionId } = next.search;
        if (!sessionId || desk.sessions?.some((s) => s.id === sessionId && s.desk_id === desk.id)) return false;
      }
      return !window.confirm(t("workbench.files.discardAll"));
    },
  });

  const read = useCallback(async (sessionId: string, path: string, reload = false) => {
    const key = fileKey(sessionId, path);
    const prev = latest.current.get(key);
    if (prev?.saving || prev?.loading) return;
    if (prev && isDirty(prev) && (!reload || !window.confirm(t("workbench.files.discardFile", { path })))) return;
    const pending = {
      ...(prev ?? { sessionId, path, sha: "", saved: "", content: "" }),
      loading: true, error: undefined, savedLines: undefined,
    };
    put(pending);
    try {
      const res = await client.readSessionFile(sessionId, path);
      if (latest.current.get(key) !== pending) return;
      put({ sessionId, path, sha: res.sha256, saved: res.content, content: res.content });
    } catch (err) {
      if (latest.current.get(key) === pending) {
        put({ ...pending, loading: false, error: err instanceof Error ? err.message : String(err) });
      }
    }
  }, [client, put, t]);

  const edit = (file: FileDraft, content: string) => {
    if (file.loading || file.saving || !file.sha || latest.current.get(fileKey(file.sessionId, file.path)) !== file) return;
    put({ ...file, content, savedLines: undefined });
  };

  const save = async (file: FileDraft) => {
    const key = fileKey(file.sessionId, file.path);
    if (latest.current.get(key) !== file || !file.sha || !isDirty(file) || file.saving || file.loading || file.conflict) return;
    const pending = { ...file, saving: true, error: undefined, savedLines: undefined };
    put(pending);
    try {
      const res = await client.writeSessionFile(file.sessionId, {
        path: file.path, content: file.content, expectedSha256: file.sha,
      });
      if (latest.current.get(key) !== pending) return;
      put({ ...pending, saving: false, saved: file.content, sha: res.sha256, savedLines: res.lineCount });
      bumpDiffRevision(file.sessionId);
    } catch (err) {
      if (latest.current.get(key) !== pending) return;
      const conflict = err instanceof WorkbenchApiError && err.status === 409;
      put({ ...pending, saving: false, conflict, error: conflict ? undefined : err instanceof Error ? err.message : String(err) });
    }
  };

  const get = (sessionId: string, path: string) => files.get(fileKey(sessionId, path));
  return { get, drafts, read, edit, save, retain, release };
}
