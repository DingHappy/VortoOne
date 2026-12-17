import { type Agent, type CodexAgentOverview, type CodexOverviewWork, keys, newClientId } from "@vortoone/client";
import { reviewCount } from "@vortoone/client/lib/channel-work-rows";
import { codexFocus, focusTitle, needsAttention, topicRoots, type CodexFocusGroup, type CodexFocusRow } from "@vortoone/client/lib/codex-focus";
import { DEFAULT_CODEX_SESSION } from "@vortoone/client/lib/personal-codex-sessions";
import { errorText } from "@vortoone/client/lib/errors";
import { Button, Dialog, DialogBody, DialogFooter, Icon } from "@vortoone/ui";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { ContinueChannelWork } from "@/components/ContinueChannelWork";
import { channelWork, followUpChoices } from "@/lib/codex-continuation";
import { AgentAvatar } from "@/components/AgentAvatar";
import { NavToggle } from "@/components/NavDrawer";
import { PersonalCodexModelButton } from "@/components/new-agent/PersonalCodexDialog";
import { isLocalCodexOwner } from "@/components/new-agent/PersonalCodexSessions";
import { codexWorkspaceLine } from "@/components/new-agent/PersonalCodexWorkspace";
import { useOrg } from "@/components/org-context";
import { useComposerDraft } from "@/hooks/useComposerDraft";
import "@/components/new-agent/codex-session-panel.css";
import "./codex-focus.css";

const groupIcons = { attention: "approve", active: "waiting", recent: "check", available: "channel" } as const;
const RECENT_LIMIT = 5;

type InboxSession = CodexAgentOverview["sessions"][number];

function SessionLink({ session, develop, agentId }: { session: InboxSession; develop: boolean; agentId: string }) {
  const { org } = useOrg();
  const { t } = useTranslation();
  const status = session.runtimeStatus ?? (session.running ? "running" : null);
  return (
    <Link className="codex-focus__link" to="/org/$orgId/dm/agent/$agentId"
      params={{ orgId: org.id, agentId }} search={{ sessionId: session.id }}>
      <Icon name="message" size={16} />
      <span className="codex-focus__title">{session.title || t("personalCodex.sessions.original")}</span>
      {status && <span className="small muted">{t(`personalCodex.control.status.${status}`)}</span>}
      <span className="codex-focus__action">
        {status === "waiting" ? t("codexFocus.answer") : develop && !session.managed && !session.running
          ? t("personalCodex.workspace.develop") : t("personalCodex.workspace.open")}
        <Icon name="chevronRight" size={14} />
      </span>
    </Link>
  );
}

function FocusList({ data, handle, develop, onStart }: {
  data: CodexAgentOverview;
  handle: string;
  develop: boolean;
  onStart?: (work: CodexOverviewWork) => void;
}) {
  const { org } = useOrg();
  const { t } = useTranslation();
  const { groups, unlinked } = codexFocus(data);
  const rootOf = topicRoots(data.works);
  const otherSessions = unlinked.filter(s => !develop || s.id !== DEFAULT_CODEX_SESSION || s.managed);
  const assigned = (work: CodexOverviewWork) => work.assignee?.type === "agent" && work.assignee.id === data.agent.id;

  function statusLine(work: CodexOverviewWork) {
    if (work.phase) return t(`projectProgress.${work.phase}`);
    const review = work.review;
    if (work.status !== "in_review" || !review?.reviewHint) return null;
    const count = reviewCount(review);
    return count ? t("projectProgress.checkRequirements", { version: review.revision, count })
      : t(`projectProgress.${review.reviewHint}`, { version: review.revision });
  }
  const sessionLink = (session: InboxSession) =>
    <SessionLink key={session.id} session={session} agentId={data.agent.id} develop={develop} />;

  function renderRow(row: CodexFocusRow) {
    if ("session" in row) return <li key={`session:${row.session.id}`}>{sessionLink(row.session)}</li>;
    const { work, sessions } = row;
    const follow = develop && sessions.length === 0 && channelWork(work, data.agent.id);
    const waiting = sessions.filter(s => s.runtimeStatus === "waiting");
    const other = sessions.filter(s => s.runtimeStatus !== "waiting");
    const phase = statusLine(work);
    const root = rootOf(work);
    const blocked = assigned(work) && needsAttention(work);
    const topicId = work.threadId || work.messageId;
    const title = <>
      {work.number && <span className="codex-focus__number">#{work.number}</span>}
      <span className="codex-focus__title" title={work.title}>
        <span className="codex-focus__subject">{focusTitle(work.title)}</span>
        {phase && <span className="codex-focus__signal">{phase}</span>}
        {root && <span className="codex-focus__topic">{t("codexFocus.sameTopic", { number: root.number })} {focusTitle(root.title)}</span>}
      </span>
      <span className="codex-focus__action">
        {work.status === "in_review" ? t("codexFocus.review") : phase ? t("channelBoard.openTask")
          : t(`channelBoard.status.${work.status}`, { defaultValue: work.status })}
        {work.number && <Icon name="chevronRight" size={14} />}
      </span>
    </>;
    return (
      <li key={work.id}>
        {work.number ? <Link className="codex-focus__link" to="/org/$orgId/issues/$number"
          params={{ orgId: org.id, number: String(work.number) }}>{title}</Link> :
          <div className="codex-focus__link">{title}</div>}
        {blocked && !sessions.length && topicId && <Link className="ac-btn ac-btn--sm" to="/org/$orgId/threads/$threadId"
          params={{ orgId: org.id, threadId: topicId }} aria-label={`${t("channelBoard.openThread")} #${work.number}`}>
          {t("channelBoard.openThread")}
        </Link>}
        {follow && <ContinueChannelWork work={work} agentId={data.agent.id} />}
        {waiting.map(sessionLink)}
        {other.length === 1 && sessionLink(other[0]!)}
        {other.length > 1 && <details className="codex-focus__related">
          <summary><Icon name="chevronRight" size={14} />{t("codexFocus.related")} · {other.length}</summary>
          {other.map(sessionLink)}
        </details>}
        {onStart && !follow && !blocked && !work.review && !sessions.length && <Button className="codex-focus__start" variant="ghost" size="sm" icon="plus" iconOnly
          aria-label={t("codexFocus.start", { work: work.title })} title={t("codexFocus.start", { work: work.title })}
          onClick={() => onStart(work)} />}
      </li>
    );
  }

  const group = (kind: CodexFocusGroup) => {
    const rows = groups[kind];
    if (!rows.length) return null;
    const heading = <><Icon name={groupIcons[kind]} size={18} />{t(`codexFocus.${kind}`)}
      <span className="codex-focus__count">{rows.length}</span></>;
    if (kind === "available") return <details className="codex-focus__group" data-group={kind}>
      <summary>{heading}<Icon name="chevronRight" size={16} /></summary>
      <ul>{rows.map(renderRow)}</ul>
    </details>;
    const limit = kind === "active" ? 3 : RECENT_LIMIT;
    return <section className="codex-focus__group" data-group={kind}>
      <h2>{heading}</h2>
      <ul>{rows.slice(0, limit).map(renderRow)}</ul>
      {rows.length > limit && <details>
        <summary><Icon name="chevronRight" size={14} />{kind === "recent" ? t("codexFocus.older")
          : t("projectProgress.more", { total: rows.length })}</summary>
        <ul>{rows.slice(limit).map(renderRow)}</ul>
      </details>}
    </section>;
  };
  return <>
    {!groups.attention.length && !groups.active.length && !groups.recent.length &&
      <p className="codex-focus__empty">{t("codexFocus.empty", { agent: handle })}</p>}
    {group("active")}
    {group("attention")}
    {group("recent")}
    {otherSessions.length > 0 && <section className="codex-focus__group">
      <h2><Icon name="message" size={18} />{t("codexFocus.unlinked")}
        <span className="codex-focus__count">{otherSessions.length}</span></h2>
      <ul>{otherSessions.slice(0, RECENT_LIMIT).map(session => <li key={session.id}>{sessionLink(session)}</li>)}</ul>
      {otherSessions.length > RECENT_LIMIT && <details>
        <summary><Icon name="chevronRight" size={14} />{t("codexFocus.moreSessions")} · {otherSessions.length - RECENT_LIMIT}</summary>
        <ul>{otherSessions.slice(RECENT_LIMIT).map(session => <li key={session.id}>{sessionLink(session)}</li>)}</ul>
      </details>}
    </section>}
    {group("available")}
  </>;
}

export function CodexAgentInbox({ agent, workId }: { agent: Agent; workId?: string }) {
  const { t } = useTranslation();
  const { org, me } = useOrg();
  const api = useApi();
  const cache = useQueryClient();
  const navigate = useNavigate();
  const id = useId();
  const [draft, setDraft, editor] = useComposerDraft(me.user.id, `codex-inbox:${org.id}:${agent.id}`);
  const [choosing, setChoosing] = useState(false);
  const [opened, setOpened] = useState<CodexOverviewWork | null>();
  const log = useRef<HTMLDetailsElement>(null);
  const lastQuestion = useRef<{ q: string; clientId: string } | undefined>(undefined);
  const overviewKey = ["org", org.id, "codex-overview", me.user.id, agent.id] as const;
  const overview = useQuery({
    queryKey: overviewKey,
    queryFn: () => api.agents.personalCodexAgentOverview(org.id, agent.id),
    refetchInterval: 12_000,
    retry: false,
  });
  const response = useMutation({
    mutationFn: (q: string) => {
      if (lastQuestion.current?.q !== q) lastQuestion.current = { q, clientId: newClientId() };
      return api.agents.personalCodexAgentOverview(org.id, agent.id, lastQuestion.current);
    },
    meta: { silent: true },
    onSuccess: async (answer, question) => {
      await cache.cancelQueries({ queryKey: overviewKey });
      const legacyAnswer = { id: lastQuestion.current?.clientId ?? newClientId(), question,
        answer: answer.answer ?? t("personalCodex.overview.choose") };
      cache.setQueryData<CodexAgentOverview>(overviewKey, (old) => ({
        ...answer,
        conversation: answer.conversation ?? [...old?.conversation ?? [], legacyAnswer],
      }));
      lastQuestion.current = undefined;
      requestAnimationFrame(() => {
        if (!log.current) return;
        log.current.open = true;
        log.current.lastElementChild?.lastElementChild?.scrollIntoView({ block: "nearest" });
      });
      setDraft((value) => value.trim() === question ? "" : value);
    },
  });
  const start = useMutation({
    mutationFn: (work: CodexOverviewWork) => api.agents.createPersonalCodexSession(org.id, agent.id, work.title.slice(0, 80), {
      managed: true, controller: "agent", work: {
        channelId: work.channelId, issueId: work.id,
        ...(work.threadId && { threadId: work.threadId }), ...(work.messageId && { messageId: work.messageId }),
      },
    }),
    meta: { silent: true },
    onSuccess: (session) => {
      void cache.invalidateQueries({ queryKey: keys.codexSessionDirectory(org.id, agent.id, me.user.id) });
      void cache.invalidateQueries({ queryKey: overviewKey });
      void navigate({ to: "/org/$orgId/dm/agent/$agentId", params: { orgId: org.id, agentId: agent.id }, search: { sessionId: session.id } });
    },
  });
  const data = overview.isSuccess ? overview.data : undefined;
  const local = data && isLocalCodexOwner(org.role);
  const conversation = data?.conversation ?? [];
  const hasChannelWork = local && data.project && followUpChoices(data, "").length > 0;
  const choices = choosing && local ? followUpChoices(data, draft) : [];
  const canStart = data?.managedAvailable && (!data.project || data.projectManagedAvailable);
  const linkedWork = workId ? data?.works.find(({ id }) => id === workId) : undefined;
  const dialog = canStart && (opened === undefined ? linkedWork : opened);
  const reviewSessions = dialog ? data?.sessions.filter((session) => !session.archived && session.managed && session.work?.id === dialog.id) ?? [] : [];

  return (
    <main className="channel codex-control codex-focus-page">
      <header className="channel__header codex-control__header">
        <NavToggle />
        <AgentAvatar agentId={agent.id} name={agent.name} />
        <div className="codex-control__identity">
          <h1>{agent.name}</h1>
          <span className="small muted">
            {local ? codexWorkspaceLine(t, data.project) : t("personalCodex.overview.title")}
          </span>
        </div>
        {local && <PersonalCodexModelButton agent={agent} />}
        <Link className="ac-link small" to="/org/$orgId/codex-sessions" params={{ orgId: org.id }} search={{ agentId: agent.id }}>
          {t("personalCodex.sessions.manage")}
        </Link>
      </header>
      <section className="codex-control__timeline" aria-label={t("personalCodex.overview.title")}>
        {overview.isPending && <p className="muted" role="status">{t("common.loading")}</p>}
        {overview.isError && <p role="alert">{errorText(t, overview.error)} <Button variant="ghost" size="sm"
          onClick={() => void overview.refetch()}>{t("common.retry")}</Button></p>}
        {data && <>
          {workId && (!linkedWork || !canStart) && <p className="small muted" role="status">{t("personalCodex.overview.workUnavailable")}</p>}
          <div className="codex-focus">
            <div className="codex-focus__toolbar">
              <h2>{t("codexFocus.title")}</h2>
              {local && data.sessions.some(s => s.id === DEFAULT_CODEX_SESSION && !s.archived) &&
                <Link className="ac-btn ac-btn--sm ac-btn--primary" to="/org/$orgId/dm/agent/$agentId"
                  params={{ orgId: org.id, agentId: agent.id }} search={{ sessionId: DEFAULT_CODEX_SESSION }}>
                  <Icon name="message" size={16} />{t("codexFocus.chat", { agent: agent.name })}
                </Link>}
              <Link className="ac-btn ac-btn--sm" to="/org/$orgId/codex-sessions"
                params={{ orgId: org.id }} search={{ agentId: agent.id, create: true }}>
                <Icon name="plus" size={16} />{t("personalCodex.sessions.new")}
              </Link>
              {local && <p className="small muted">
                {data.project ? t("personalCodex.workspace.delivery") : t("personalCodex.workspace.chatOnly")}
              </p>}
            </div>
            <FocusList data={data} handle={agent.handle} develop={!!local && !!data.project}
              onStart={canStart ? work => { start.reset(); setOpened(work); } : undefined} />
          </div>
        </>}
        {conversation.length > 0 && <details ref={log} className="codex-focus__history">
          <summary>{t("codexFocus.history")} · {conversation.length}</summary>
          <div className="codex-overview__questions" role="log">
            {conversation.map(({ id: itemId, question, answer }) => <div key={itemId} className="codex-control__entry">
              <strong>{question}</strong><p>{answer}</p>
            </div>)}
          </div>
        </details>}
      </section>
      <form className="codex-control__footer" onSubmit={(event) => {
        event.preventDefault();
        if (draft.trim() && overview.isSuccess && !response.isPending) response.mutate(draft.trim());
      }}>
        <div className="codex-control__compose">
          <label htmlFor={id}>{t("personalCodex.overview.compose", { agent: agent.name })}</label>
          {hasChannelWork && <span className="small muted">{t("personalCodex.workspace.progress")}</span>}
          <textarea id={id} rows={2} placeholder={t("codexFocus.example")} maxLength={2000} value={draft} onChange={(event) => setDraft(event.currentTarget.value)}
            onKeyDown={(event) => {
              if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
              event.preventDefault();
              event.currentTarget.form?.requestSubmit();
            }} />
          {response.isError && <span role="alert">{errorText(t, response.error)}</span>}
          <div className="codex-focus__commands">
            <Button type="submit" variant="primary" size="sm" loading={response.isPending}
              disabled={!draft.trim() || !overview.isSuccess}>{t("personalCodex.overview.ask")}</Button>
            {hasChannelWork && <Button type="button" variant="default" size="sm" disabled={response.isPending}
              onClick={() => setChoosing(true)}>{t("codexFocus.choose")}</Button>}
          </div>
        </div>
      </form>
      {choosing && <Dialog open title={t("codexFocus.choose")} closeLabel={t("common.close")} onOpenChange={setChoosing}>
        <DialogBody>
          <p>{t(choices.length ? "codexFocus.copy" : "codexFocus.noMatch")}</p>
          {draft.trim() && <p className="codex-focus__draft">{draft}</p>}
          <div className="codex-overview__cards">
            {choices.map(work => <div key={work.id} className="codex-overview__row">
              <span className="codex-focus__title" title={work.title}>#{work.number} {focusTitle(work.title)}
                {work.review && <span className="codex-focus__signal">{t("projectProgress.review", { version: work.review.revision })}</span>}
              </span>
              <ContinueChannelWork work={work} agentId={agent.id} instruction={draft.trim()}
                onPrepared={() => editor.confirmSend(editor.value)} />
            </div>)}
          </div>
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" onClick={() => setChoosing(false)}>{t("common.cancel")}</Button>
        </DialogFooter>
      </Dialog>}
      {dialog && <Dialog open title={t("personalCodex.overview.start", { agent: agent.name })} closeLabel={t("common.close")}
        onOpenChange={(open) => { if (!open && !start.isPending) setOpened(null); }}>
        <DialogBody>
          {reviewSessions.length > 0 && <div className="codex-overview__cards">
            <h2>{t("personalCodex.submission.existingSessions")}</h2>
            {reviewSessions.map((session) => <Link key={session.id} to="/org/$orgId/dm/agent/$agentId"
              params={{ orgId: org.id, agentId: agent.id }} search={{ sessionId: session.id }}>{session.title}</Link>)}
          </div>}
          <p>{t("personalCodex.overview.authorize", { title: dialog.title })}</p>
          {local && <p className="small muted">{codexWorkspaceLine(t, data.project)}</p>}
          {start.error && <p role="alert">{errorText(t, start.error)}</p>}
        </DialogBody>
        <DialogFooter>
          <Button variant="ghost" disabled={start.isPending} onClick={() => setOpened(null)}>{t("common.cancel")}</Button>
          <Button variant={reviewSessions.length ? "default" : "primary"} loading={start.isPending}
            onClick={() => start.mutate(dialog)}>{t("personalCodex.sessions.create")}</Button>
        </DialogFooter>
      </Dialog>}
    </main>
  );
}
