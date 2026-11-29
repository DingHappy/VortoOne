import { replaceEqualDeep, useIsMutating, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import type { PersonalOpenCodeSession, PersonalOpenCodeTurn } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { formatTime, relativeTime } from "@vortoone/client/lib/format";
import { Button, Composer, EmptyState, Icon, Message, MessageText, PageHeader } from "@vortoone/ui";
import { type ReactNode, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { ErrorState, LoadingList } from "@/components/Loading";
import { useOrg } from "@/components/org-context";
import { useComposerDraft } from "@/hooks/useComposerDraft";
import { useWindowActive } from "@/hooks/useWindowActive";
import {
  desktopMetadata,
  NATIVE_OPEN_OPENCODE_DESKTOP_PATH,
  NATIVE_OPEN_OPENCODE_PATH,
} from "@/lib/desktop-metadata";
import { SessionTitleDialog } from "./SessionTitleDialog";

const openCodeKey = (orgId: string, userId: string) => ["personal-opencode", orgId, userId] as const;
const nativeSessionId = /^ses_[A-Za-z0-9]{1,124}$/;
const FOLLOW_BOTTOM_DISTANCE = 64;
type OpenCodeTarget = "desktop" | "terminal";
type CachedOpenCodeTurn = PersonalOpenCodeTurn & { retainedNativeHistory?: boolean };

function shareOpenCodeHistory(previous: unknown, incoming: unknown): CachedOpenCodeTurn {
  const cached = previous as CachedOpenCodeTurn | undefined;
  const latest = incoming as CachedOpenCodeTurn;
  if (latest.historySynced === false && cached?.session.nativeId === latest.session.nativeId &&
      (cached?.historySynced === true || cached?.retainedNativeHistory)) {
    return replaceEqualDeep(cached, {
      ...latest,
      messages: cached.messages,
      retainedNativeHistory: true,
    });
  }
  return replaceEqualDeep(cached, latest);
}

export function OpenCodeSessionsPanel({ sessionId, runtimePicker }: { sessionId?: string; runtimePicker: ReactNode }) {
  const { t, i18n } = useTranslation();
  const { org, me } = useOrg();
  const api = useApi().personalOpenCode;
  const cache = useQueryClient();
  const navigate = useNavigate();
  const [creating, setCreating] = useState(false);
  const scope = openCodeKey(org.id, me.user.id);
  const sessionsKey = [...scope, "sessions"] as const;
  const status = useQuery({
    queryKey: [...scope, "status"],
    queryFn: () => api.status(org.id),
    staleTime: 30_000,
    retry: false,
  });
  const sessions = useQuery({
    queryKey: sessionsKey,
    queryFn: () => api.sessions(org.id),
    retry: false,
  });
  const availability = status.data?.status;
  const ready = availability === "ready";
  const remember = async (session: PersonalOpenCodeSession) => {
    await cache.cancelQueries({ queryKey: sessionsKey });
    cache.setQueryData<PersonalOpenCodeSession[]>(sessionsKey, (previous = []) => [
      session, ...previous.filter((row) => row.id !== session.id),
    ].sort((a, b) => b.updatedAt.localeCompare(a.updatedAt)));
  };
  return (
    <div className="page page--list codex-sessions codex-sessions--split">
      <PageHeader className="opencode-sessions__pagehead" title={t("personalSessions.title")} actions={
        <>{runtimePicker}<Button variant="primary" icon="plus" disabled={!ready} onClick={() => setCreating(true)}>
          {t("personalCodex.sessions.new")}
        </Button></>
      } />
      {status.isError && <ErrorState error={status.error} onRetry={() => void status.refetch()} />}
      {availability && availability !== "ready" && (
        <p role="status" className="small muted opencode-sessions__configuration">
          {t(`personalOpenCode.status.${availability}`)}
        </p>
      )}
      <div className="opencode-sessions">
        <nav className="opencode-sessions__list" aria-label={t("personalOpenCode.title")}>
          {sessions.isPending && <LoadingList />}
          {sessions.isError && !sessions.data && (
            <ErrorState error={sessions.error} onRetry={() => void sessions.refetch()} />
          )}
          {sessions.data?.length === 0 && <EmptyState size="inline">{t("personalOpenCode.empty")}</EmptyState>}
          {Boolean(sessions.data?.length) && (
            <ul className="codex-sessions__rows">
              {sessions.data?.map((row) => (
                <li key={row.id} className="codex-sessions__row">
                  <Link className="codex-sessions__open" aria-current={row.id === sessionId ? "page" : undefined}
                    to="/org/$orgId/codex-sessions" params={{ orgId: org.id }}
                    search={{ backend: "opencode", sessionId: row.id }}>
                    <Icon name="message" size={18} />
                    <span className="codex-sessions__text">
                      <span className="codex-sessions__name">{row.title}</span>
                      <time className="small muted" dateTime={row.updatedAt}>
                        {relativeTime(t, i18n.language, row.updatedAt)}
                      </time>
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </nav>
        {sessionId ? <OpenCodeConversation key={`${me.user.id}:${sessionId}`} sessionId={sessionId}
          canChat={ready} remember={remember} model={status.data?.model} /> :
          <div className="opencode-sessions__empty">
            <EmptyState size="panel" icon="message">{t("personalOpenCode.select")}</EmptyState>
          </div>}
      </div>
      {creating && <SessionTitleDialog save={(title) => api.create(org.id, title)} onClose={() => setCreating(false)}
        onSave={async (session) => {
          await remember(session);
          setCreating(false);
          void navigate({ to: "/org/$orgId/codex-sessions", params: { orgId: org.id },
            search: { backend: "opencode", sessionId: session.id } });
        }} />}
    </div>
  );
}

function OpenCodeConversation({ sessionId, canChat, remember, model }: {
  sessionId: string;
  canChat: boolean;
  remember: (session: PersonalOpenCodeSession) => Promise<void>;
  model?: string;
}) {
  const { t, i18n } = useTranslation();
  const { org, me } = useOrg();
  const api = useApi().personalOpenCode;
  const cache = useQueryClient();
  const scope = openCodeKey(org.id, me.user.id);
  const queryKey = [...scope, "messages", sessionId] as const;
  const sendKey = [...scope, "send", sessionId] as const;
  const [draft, setDraft] = useComposerDraft(me.user.id, `opencode:${org.id}:${sessionId}`);
  const [renaming, setRenaming] = useState(false);
  const [openingError, setOpeningError] = useState<OpenCodeTarget>();
  const attempted = useRef<{ body: string; clientId: string } | null>(null);
  const sending = useIsMutating({ mutationKey: sendKey }) > 0;
  const transcript = useRef<HTMLDivElement>(null);
  const followBottom = useRef(true);
  const active = useWindowActive();
  const wasActive = useRef(active);
  const updateHistory = async (data: PersonalOpenCodeTurn) => {
    await cache.cancelQueries({ queryKey });
    cache.setQueryData(queryKey, data);
    await remember(data.session);
  };
  const send = useMutation({
    mutationKey: sendKey,
    mutationFn: (input: { body: string; clientId: string }) => api.send(org.id, sessionId, input),
    meta: { silent: true },
    onSuccess: async (data) => {
      attempted.current = null;
      await updateHistory(data);
    },
    onSettled: () => { void cache.invalidateQueries({ queryKey }); },
  });
  const history = useQuery<CachedOpenCodeTurn>({
    queryKey,
    queryFn: () => api.messages(org.id, sessionId),
    structuralSharing: shareOpenCodeHistory,
    retry: false,
    refetchInterval: (query) => query.state.status === "error" ? false :
      sending || query.state.data?.session.running ? 1_500 : 8_000,
  });
  const session = history.data?.session;
  const messages = history.data?.messages;
  const syncUnavailable = history.data?.historySynced === false;
  const lastMessage = messages?.at(-1);
  const refetchHistory = history.refetch;
  const busy = Boolean(session?.running || sending);
  useEffect(() => {
    if (active && !wasActive.current) void refetchHistory();
    wasActive.current = active;
  }, [active, refetchHistory]);
  useLayoutEffect(() => {
    const panel = transcript.current;
    if (panel && followBottom.current) panel.scrollTop = panel.scrollHeight;
  }, [messages, busy, syncUnavailable]);

  const native = session?.nativeId;
  const canOpen = Boolean(native && nativeSessionId.test(native) && !busy);
  const opener = useMutation({
    mutationFn: (_target: OpenCodeTarget) => api.session(org.id, sessionId),
    meta: { silent: true },
  });
  if (!session || !messages) {
    return (
      <div className="opencode-sessions__loading">
        {history.isError ?
          <ErrorState error={history.error} onRetry={() => void history.refetch()} /> : <LoadingList />}
      </div>
    );
  }
  const desktop = desktopMetadata();
  const hasDesktop = desktop?.personalOpenCodeDesktopHandoff === true;
  const canOpenDesktop = canOpen && session.desktopReady === true;
  const open = (target: OpenCodeTarget) => {
    if (!canOpen || opener.isPending || (target === "desktop" && !canOpenDesktop)) return;
    setOpeningError(undefined);
    // Per-call callbacks are discarded when this conversation unmounts.
    opener.mutate(target, {
      onSuccess: (latest) => {
        if (latest.id !== sessionId || latest.running || latest.nativeId !== native ||
            (target === "desktop" && latest.desktopReady !== true)) {
          setOpeningError(target);
          void cache.invalidateQueries({ queryKey });
          return;
        }
        const path = target === "desktop" ? NATIVE_OPEN_OPENCODE_DESKTOP_PATH : NATIVE_OPEN_OPENCODE_PATH;
        window.location.assign(`${path}/${sessionId}/${native}`);
      },
      onError: () => setOpeningError(target),
    });
  };
  const openBlockedHint = busy ? "personalOpenCode.pending" : "personalOpenCode.openAfterMessage";
  const composerLabel = t("personalOpenCode.compose");
  return (
    <section className="opencode-sessions__conversation" aria-label={session.title}>
      <header className="opencode-sessions__header">
        <div>
          <h2>{session.title}</h2>
          {model && <p className="small muted">{model}</p>}
        </div>
        <div className="opencode-sessions__actions">
          <Button variant="ghost" size="sm" icon="edit" onClick={() => setRenaming(true)}>
            {t("personalCodex.sessions.rename")}
          </Button>
          {desktop?.personalOpenCodeHandoff === true && (
            <Button variant={hasDesktop ? "ghost" : "default"} size="sm" icon="external"
              loading={opener.isPending && opener.variables === "terminal"} aria-disabled={!canOpen || opener.isPending}
              title={t(canOpen ? "personalOpenCode.openHint" : openBlockedHint)} onClick={() => open("terminal")}>
              {t("personalOpenCode.open")}
            </Button>
          )}
          {hasDesktop && (
            <Button variant="primary" size="sm" icon="external"
              loading={opener.isPending && opener.variables === "desktop"} aria-disabled={!canOpenDesktop || opener.isPending}
              title={t(canOpenDesktop ? "personalOpenCode.openDesktopHint" : canOpen ?
                "personalOpenCode.openDesktopUnavailable" : openBlockedHint)} onClick={() => open("desktop")}>
              {t("personalOpenCode.openDesktop")}
            </Button>
          )}
        </div>
      </header>
      {openingError && <p role="alert" className="ac-field__error opencode-sessions__error">
        {t(openingError === "desktop" ? "personalOpenCode.openDesktopUnavailable" : "personalOpenCode.openUnavailable")}
      </p>}
      {syncUnavailable && <div className="small muted opencode-sessions__error">
        <span role="status">{t("personalOpenCode.syncUnavailable")}</span>{" "}
        <Button variant="ghost" size="sm" disabled={history.isFetching} onClick={() => void refetchHistory()}>
          {t("common.retry")}
        </Button>
      </div>}
      <div className="opencode-sessions__messages" ref={transcript} onScroll={({ currentTarget: panel }) => {
        followBottom.current = panel.scrollHeight - panel.scrollTop - panel.clientHeight <= FOLLOW_BOTTOM_DISTANCE;
      }}>
        {messages.length === 0 && !sending && <div className="opencode-sessions__empty">
          <EmptyState size="panel" icon="message">{t("personalOpenCode.start")}</EmptyState>
        </div>}
        {messages.map((message) => {
          const assistant = message.role === "assistant";
          return (
            <Message key={message.id} agent={assistant} own={!assistant} author={assistant ? "OpenCode" : me.user.name}
              time={<time dateTime={message.createdAt}>{formatTime(i18n.language, message.createdAt)}</time>}>
              <MessageText className="opencode-sessions__body">
                {message.status === "running" ? <span role="status">{t("personalOpenCode.pending")}</span> :
                  message.status === "failed" ? <span role="alert">{message.body || t("personalOpenCode.failed")}</span> :
                  message.body}
              </MessageText>
            </Message>
          );
        })}
        {busy && lastMessage?.status !== "running" && (
          <p className="small muted" role="status">{t("personalOpenCode.pending")}</p>
        )}
      </div>
      {send.isError && <p role="alert" className="ac-field__error opencode-sessions__error">{errorText(t, send.error)}</p>}
      <Composer className="opencode-sessions__compose" value={draft} onChange={setDraft} label={composerLabel}
        placeholder={composerLabel} sendLabel={t("personalOpenCode.send")}
        disabled={!canChat} sendBlocked={busy || opener.isPending}
        onSend={(body) => {
          if (!canChat || busy || opener.isPending || cache.isMutating({ mutationKey: sendKey })) return;
          if (attempted.current?.body !== body) attempted.current = { body, clientId: crypto.randomUUID() };
          followBottom.current = true;
          setDraft("");
          send.mutate(attempted.current, {
            onError: () => setDraft((current) => current || body),
          });
        }} />
      {renaming && <SessionTitleDialog currentTitle={session.title}
        save={(title) => api.rename(org.id, sessionId, title)} onClose={() => setRenaming(false)}
        onSave={async (renamed) => {
          cache.setQueryData<PersonalOpenCodeTurn>(queryKey, (data) => data && {
            ...data, session: { ...data.session, ...renamed },
          });
          await remember(renamed);
          void cache.invalidateQueries({ queryKey });
          setRenaming(false);
        }} />}
    </section>
  );
}
