import { ApiError, type ExternalCodexAction, type ExternalCodexHistory, type ExternalCodexRow,
  type ExternalCodexSessionScope, type ExternalCodexTransition, newClientId } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { relativeTime } from "@vortoone/client/lib/format";
import { Button, Dialog, DialogBody, DialogFooter, EmptyState, Icon, PageHeader } from "@vortoone/ui";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { type ReactNode, useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { ErrorState, LoadingList } from "@/components/Loading";
import { ExternalCodexControlPanel } from "@/components/new-agent/CodexSessionPanel";
import { ExternalCodexAssociation } from "@/components/new-agent/ExternalCodexAssociation";
import { useOrg } from "@/components/org-context";
import { sessionStore } from "@/lib/storage";
import "./external-codex-sessions.css";

const privateKey = (orgId: string, viewerId: string) => ["org", orgId, "personal-codex-external", viewerId] as const;
const nonCached = { gcTime: 0, retry: false, meta: { quiet: true } } as const;
const isLive = (control: ExternalCodexHistory["control"]) => control === "controlled" || control === "shared";
type PendingTransition = { action: ExternalCodexAction; request: ExternalCodexTransition };

export function ExternalCodexSessions({ sessionRef, runtimePicker }: { sessionRef?: string; runtimePicker: ReactNode }) {
  const { t } = useTranslation();
  const { org, me } = useOrg();
  const api = useApi().personalCodexExternal;
  const cache = useQueryClient();
  const scopeKey = privateKey(org.id, me.user.id);
  const statusKey = [...scopeKey, "status"] as const;
  const [confirm, setConfirm] = useState<"connect" | "disconnect">();
  const status = useQuery({
    ...nonCached,
    queryKey: statusKey,
    queryFn: ({ signal }) => api.status(org.id, signal),
    refetchInterval: (query) => query.state.data?.connected ? 30_000 : false,
  });
  const change = useMutation({
    meta: { silent: true },
    mutationFn: (action: "connect" | "disconnect") => api[action](org.id),
    onSuccess: async (result) => {
      await cache.cancelQueries({ queryKey: scopeKey });
      cache.setQueryData(statusKey, result);
      if (!result.connected) {
        cache.removeQueries({ queryKey: [...scopeKey, "sessions"] });
        cache.removeQueries({ queryKey: [...scopeKey, "history"] });
      }
      setConfirm(undefined);
      void status.refetch();
    },
  });
  const connected = !status.isError && status.data?.connected === true;

  function dialog(action: "connect" | "disconnect") {
    change.reset();
    setConfirm(action);
  }

  if (connected && sessionRef) {
    return <ExternalCodexDetail key={sessionRef} sessionRef={sessionRef} runtimePicker={runtimePicker}
      sharedAvailable={status.data?.sharedAvailable === true} associationAvailable={status.data?.associationAvailable === true} />;
  }

  return (
    <div className="page page--list codex-sessions">
      <PageHeader title={t("personalSessions.title")} actions={<>{runtimePicker}{connected &&
        <Button variant="ghost" size="sm" onClick={() => dialog("disconnect")}>{t("externalCodex.disconnect")}</Button>}</>} />
      {status.isPending ? <LoadingList /> : status.isError ? (
        <ErrorState error={status.error} onRetry={() => void status.refetch()} />
      ) : connected ? (
        <ExternalCodexDirectory />
      ) : (
        <EmptyState icon="lock" actions={status.data?.available &&
          <Button variant="primary" onClick={() => dialog("connect")}>{t("externalCodex.connect")}</Button>}>
          {t(status.data?.available ? "externalCodex.connectDescription" : "externalCodex.unavailable")}
        </EmptyState>
      )}
      {confirm && <Dialog open title={t(`externalCodex.${confirm}`)} closeLabel={t("common.close")}
        onOpenChange={(open) => { if (!open && !change.isPending) setConfirm(undefined); }}>
        <DialogBody>
          <p>{t(`externalCodex.${confirm}Description`)}</p>
          {change.error && <p role="alert">{errorText(t, change.error)}</p>}
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" disabled={change.isPending} onClick={() => setConfirm(undefined)}>{t("common.cancel")}</Button>
          <Button variant="primary" loading={change.isPending} onClick={() => change.mutate(confirm)}>
            {t(`externalCodex.${confirm}`)}
          </Button>
        </DialogFooter>
      </Dialog>}
    </div>
  );
}

function ExternalCodexDirectory() {
  const { org, me } = useOrg();
  const { t, i18n } = useTranslation();
  const api = useApi().personalCodexExternal;
  const projectId = useId();
  const [projectText, setProjectText] = useState("");
  const [project, setProject] = useState("");
  const directory = useInfiniteQuery({
    ...nonCached,
    queryKey: [...privateKey(org.id, me.user.id), "sessions", project],
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam, signal }) => api.sessions(org.id, { cursor: pageParam, project: project || undefined, signal }),
    getNextPageParam: (page) => page.nextCursor ?? undefined,
  });

  const groups = new Map<string, ExternalCodexRow[]>();
  const seen = new Set<string>();
  for (const { items } of directory.isError ? [] : directory.data?.pages ?? []) {
    for (const row of items) {
      if (seen.has(row.ref)) continue;
      seen.add(row.ref);
      const group = row.projectLabel || t("externalCodex.noProject");
      const rows = groups.get(group);
      if (rows) rows.push(row);
      else groups.set(group, [row]);
    }
  }
  return (
    <div className="external-codex__groups">
      <form className="external-codex__project-filter" onSubmit={(event) => {
        event.preventDefault();
        setProject(projectText.trim());
      }}>
        <label htmlFor={projectId}>{t("externalCodex.projectName")}</label>
        <input id={projectId} className="ac-input" type="search" maxLength={120} value={projectText}
          onChange={(event) => setProjectText(event.currentTarget.value)} />
        <Button type="submit" size="sm">{t("externalCodex.filterProjects")}</Button>
        {project && <Button size="sm" variant="ghost" onClick={() => { setProjectText(""); setProject(""); }}>
          {t("externalCodex.allProjects")}
        </Button>}
      </form>
      {directory.isPending && <LoadingList />}
      {directory.isError && <ErrorState error={directory.error} onRetry={() => void directory.refetch()} />}
      {directory.isSuccess && !groups.size && !directory.hasNextPage &&
        <EmptyState icon="message">{t("externalCodex.noSessions")}</EmptyState>}
      {Array.from(groups, ([project, rows]) => (
        <section key={project}>
          <h2>{project}</h2>
          <ul className="codex-sessions__rows">
            {rows.map(({ ref, title, updatedAt }) => (
              <li key={ref} className="codex-sessions__row">
                <Link className="codex-sessions__open" to="/org/$orgId/codex-sessions" params={{ orgId: org.id }}
                  search={{ source: "local", ref }}>
                  <Icon name="message" size={20} />
                  <span className="codex-sessions__text">
                    <span className="codex-sessions__name">{title || t("externalCodex.untitled")}</span>
                    {updatedAt && <time className="small muted" dateTime={updatedAt}>{relativeTime(t, i18n.language, updatedAt)}</time>}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        </section>
      ))}
      {directory.hasNextPage && <Button size="sm" loading={directory.isFetchingNextPage}
        onClick={() => void directory.fetchNextPage()}>{t("externalCodex.moreSessions")}</Button>}
    </div>
  );
}

function ExternalCodexDetail({ sessionRef, sharedAvailable, associationAvailable, runtimePicker }: {
  sessionRef: string;
  sharedAvailable: boolean;
  associationAvailable: boolean;
  runtimePicker: ReactNode;
}) {
  const { org, me } = useOrg();
  const { t } = useTranslation();
  const api = useApi().personalCodexExternal;
  const history = useInfiniteQuery({
    ...nonCached,
    queryKey: [...privateKey(org.id, me.user.id), "history", sessionRef],
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam, signal }) => api.history({ orgId: org.id, source: "local", ref: sessionRef }, pageParam, signal),
    getNextPageParam: (page) => page.nextCursor ?? undefined,
  });
  const [showEarlier, setShowEarlier] = useState(false);
  const [showAssociation, setShowAssociation] = useState(false);
  const [action, setAction] = useState<ExternalCodexAction>();
  const [unknown, setUnknown] = useState(false);
  const receiptKey = ["agentes.codex.transition", me.user.id, org.id, sessionRef].join(":");
  const [pending, setPending] = useState(() => readTransition(receiptKey));
  const scope = { orgId: org.id, source: "local", ref: sessionRef } satisfies ExternalCodexSessionScope;
  const transition = useMutation({
    meta: { silent: true },
    mutationFn: async ({ operation, sourceVersion }: { operation: ExternalCodexAction; sourceVersion?: string }) => {
      const previous = readTransition(receiptKey);
      if (previous && previous.action !== operation) throw new Error(t("externalCodex.unknownTransition"));
      const input = previous?.request ?? { commandId: newClientId(), ...(sourceVersion ? { sourceVersion } : {}) };
      const entry = { action: operation, request: input };
      sessionStore.set(receiptKey, JSON.stringify(entry));
      setPending(entry);
      try {
        const result = await api.transition(scope, operation, input);
        if (result.status === "failed") throw new ApiError(409, result.code ?? "native_failed", result.message ?? "");
        const unconfirmed = result.status !== "completed" || result.commandId !== input.commandId;
        if (!unconfirmed) {
          sessionStore.remove(receiptKey);
          setPending(undefined);
        }
        return { unconfirmed };
      } catch (error) {
        if (error instanceof ApiError && error.status >= 400 && error.status < 500) {
          sessionStore.remove(receiptKey);
          setPending(undefined);
          void history.refetch();
        }
        throw error;
      }
    },
    onSuccess: async ({ unconfirmed }) => {
      setUnknown(unconfirmed);
      if (!unconfirmed) {
        setAction(undefined);
        setShowEarlier(false);
      }
      void history.refetch();
    },
  });
  const latest = history.data?.pages[0];
  const back = <Link className="ac-link small" to="/org/$orgId/codex-sessions" params={{ orgId: org.id }}
    search={{ source: "local" }}>{t("externalCodex.localHistory")}</Link>;

  function dialog(operation: ExternalCodexAction) {
    transition.reset();
    setUnknown(Boolean(pending));
    setAction(operation);
  }

  if (history.isPending || history.isError || !latest) {
    return <div className="page page--list codex-sessions">
      <PageHeader title={t("externalCodex.localHistory")} actions={runtimePicker} />
      {back}
      {history.isPending ? <LoadingList /> : <ErrorState error={history.error} onRetry={() => void history.refetch()} />}
    </div>;
  }

  const row = latest.session;
  const title = row.title || t("externalCodex.untitled");
  const live = isLive(latest.control);
  const associationAction = associationAvailable && !pending && latest.control !== "shared" && <Button size="sm" variant="ghost"
    onClick={() => setShowAssociation(true)}>{t("externalCodex.association.title")}</Button>;
  const associationDialog = showAssociation && <ExternalCodexAssociation scope={scope} sourceVersion={row.sourceVersion}
    close={() => setShowAssociation(false)} />;
  const checkTransition = pending && <Button size="sm" variant="default" onClick={() => dialog(pending.action)}>
    {t("externalCodex.checkTransition")}
  </Button>;
  const dialogNode = action && (
    <Dialog open title={t(`externalCodex.action.${action}.label`)} closeLabel={t("common.close")}
      onOpenChange={(open) => { if (!open && !transition.isPending) setAction(undefined); }}>
      <DialogBody>
        <p>{t(`externalCodex.action.${action}.description`, { project: row.projectLabel || t("externalCodex.noProject") })}</p>
        {unknown && <p role="alert">{t("externalCodex.unknownTransition")}</p>}
        {transition.error && <p role="alert">{errorText(t, transition.error)}</p>}
      </DialogBody>
      <DialogFooter>
        <Button variant="ghost" disabled={transition.isPending} onClick={() => setAction(undefined)}>{t("common.cancel")}</Button>
        <Button variant="primary" loading={transition.isPending}
          onClick={() => transition.mutate({ operation: action, sourceVersion: action === "return-to-codex" ? undefined : row.sourceVersion })}>
          {t(unknown ? "externalCodex.checkTransition" : `externalCodex.action.${action}.label`)}
        </Button>
      </DialogFooter>
    </Dialog>
  );
  if (live && !showEarlier) {
    return <div className="external-codex__live">
      <ExternalCodexControlPanel key={`${sessionRef}:${latest.control}`} sessionRef={sessionRef} title={title}
        project={row.projectLabel} shared={latest.control === "shared"} paused={Boolean(pending || action)} headerActions={<>
          <Button variant="ghost" size="sm" onClick={() => setShowEarlier(true)}>{t("externalCodex.earlierHistory")}</Button>
          {associationAction}
          {checkTransition ?? <Button variant="default" size="sm" onClick={() => dialog("return-to-codex")}>
            {t("externalCodex.action.return-to-codex.label")}
          </Button>}
        </>} />
      {dialogNode}
      {associationDialog}
    </div>;
  }
  return (
    <div className="page page--list codex-sessions">
      <PageHeader title={title} actions={runtimePicker} />
      <div className="external-codex__detail-actions">
        {back}
        {checkTransition}
        {associationAction}
        {!pending && !live && latest.control === "available" && <Button size="sm" variant="primary" onClick={() => dialog("continue")}>
          {t("externalCodex.action.continue.label")}
        </Button>}
        {!pending && !live && sharedAvailable && <Button size="sm" onClick={() => dialog("shared")}>
          {t("externalCodex.action.shared.label")}
        </Button>}
        {live && <Button size="sm" variant="primary" onClick={() => setShowEarlier(false)}>{t("externalCodex.liveSession")}</Button>}
        <Button size="sm" variant="ghost" loading={history.isRefetching} onClick={() => void history.refetch()}>
          {t("externalCodex.refreshHistory")}
        </Button>
      </div>
      {!live && latest.control === "read-only" && <p className="muted">{t("externalCodex.readOnly")}</p>}
      <NativeHistory pages={history.data?.pages ?? []} older={history.hasNextPage} loading={history.isFetchingNextPage}
        loadOlder={() => void history.fetchNextPage()} />
      {dialogNode}
      {associationDialog}
    </div>
  );
}

function NativeHistory({ pages, older, loading, loadOlder }: {
  pages: ExternalCodexHistory[];
  older: boolean;
  loading: boolean;
  loadOlder: () => void;
}) {
  const { t, i18n } = useTranslation();
  const items = new Map(pages.slice().reverse().flatMap((page) => page.items.map((item) => [item.id, item] as const)));
  const observedAt = pages[0]?.observedAt;
  return (
    <section className="external-codex__history" aria-label={t("externalCodex.localHistory")}>
      {observedAt && <p className="small muted">{t("externalCodex.historyUpdated", { time: relativeTime(t, i18n.language, observedAt) })}</p>}
      {pages.some((page) => page.incomplete) && <p className="small muted" role="status">{t("externalCodex.historyIncomplete")}</p>}
      {older && <Button size="sm" loading={loading} onClick={loadOlder}>{t("personalCodex.control.older")}</Button>}
      {!items.size && !older && <EmptyState icon="message">{t("externalCodex.noHistory")}</EmptyState>}
      {Array.from(items.values(), (item) => item.kind === "command" || item.kind === "files" ? (
        <details className="codex-control__tool" key={item.id}>
          <summary>{t(`externalCodex.historyKind.${item.kind}`)}</summary>
          <pre>{item.text}</pre>
          {item.truncated && <span className="small muted">{t("externalCodex.historyTruncated")}</span>}
        </details>
      ) : (
        <article key={item.id} className="codex-control__entry" data-kind={item.kind}>
          <strong>{t(`externalCodex.historyKind.${item.kind}`)}</strong>
          <p>{item.text}</p>
          {item.truncated && <span className="small muted">{t("externalCodex.historyTruncated")}</span>}
        </article>
      ))}
    </section>
  );
}

function readTransition(key: string): PendingTransition | undefined {
  try {
    const row = JSON.parse(sessionStore.get(key) ?? "null") as Partial<PendingTransition> | null;
    if (row?.action !== "continue" && row?.action !== "shared" && row?.action !== "return-to-codex") return undefined;
    if (typeof row.request?.commandId === "string" &&
      (row.request.sourceVersion === undefined || typeof row.request.sourceVersion === "string")) {
      return { action: row.action, request: { commandId: row.request.commandId, sourceVersion: row.request.sourceVersion } };
    }
  } catch {
    // An unreadable browser receipt cannot identify a transition.
  }
  return undefined;
}
