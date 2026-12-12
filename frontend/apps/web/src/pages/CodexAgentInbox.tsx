import { type Agent, type CodexAgentOverview, type CodexOverviewWork, keys, newClientId } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { Button, Dialog, DialogBody, DialogFooter } from "@vortoone/ui";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { AgentAvatar } from "@/components/AgentAvatar";
import { NavToggle } from "@/components/NavDrawer";
import { PersonalCodexModelButton } from "@/components/new-agent/PersonalCodexDialog";
import { isLocalCodexOwner } from "@/components/new-agent/PersonalCodexSessions";
import { codexWorkspaceLine } from "@/components/new-agent/PersonalCodexWorkspace";
import { useOrg } from "@/components/org-context";
import { useComposerDraft } from "@/hooks/useComposerDraft";
import "@/components/new-agent/codex-session-panel.css";

export function CodexAgentInbox({ agent, workId }: { agent: Agent; workId?: string }) {
  const { t } = useTranslation();
  const { org, me } = useOrg();
  const api = useApi();
  const cache = useQueryClient();
  const navigate = useNavigate();
  const id = useId();
  const [draft, setDraft] = useComposerDraft(me.user.id, `codex-inbox:${org.id}:${agent.id}`);
  const [opened, setOpened] = useState<CodexOverviewWork | null>();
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
  const canStart = data?.managedAvailable && (!data.project || data.projectManagedAvailable);
  const linkedWork = workId ? data?.works.find(({ id }) => id === workId) : undefined;
  const dialog = canStart && (opened === undefined ? linkedWork : opened);
  const reviewSessions = dialog ? data?.sessions.filter((session) => !session.archived && session.managed && session.work?.id === dialog.id) ?? [] : [];

  return (
    <main className="channel codex-control">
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
        <Link to="/org/$orgId/codex-sessions" params={{ orgId: org.id }} search={{ agentId: agent.id }}>
          {t("personalCodex.sessions.manage")}
        </Link>
      </header>
      <section className="codex-control__timeline" aria-label={t("personalCodex.overview.title")}>
        {overview.isPending && <p className="muted" role="status">{t("common.loading")}</p>}
        {overview.isError && <p role="alert">{errorText(t, overview.error)} <Button variant="ghost" size="sm"
          onClick={() => void overview.refetch()}>{t("common.retry")}</Button></p>}
        {data && <>
          {workId && (!linkedWork || !canStart) && <p className="small muted" role="status">{t("personalCodex.overview.workUnavailable")}</p>}
          <div className="codex-overview__cards codex-overview__sessions">
            <div className="codex-overview__heading">
              <h2>{local && data.project
                ? t("personalCodex.workspace.projectTitle", { agent: agent.name, project: data.project })
                : t("personalCodex.sessions.title")}</h2>
              <Link to="/org/$orgId/codex-sessions" params={{ orgId: org.id }} search={{ agentId: agent.id, create: true }}>
                + {t("personalCodex.sessions.new")}
              </Link>
            </div>
            {local && <span className="small muted">
              {data.project ? t("personalCodex.workspace.delivery") : t("personalCodex.workspace.chatOnly")}
            </span>}
            {data.sessions.filter((session) => !session.archived).map((session) => (
              <Link key={session.id} className="codex-overview__row codex-overview__session"
                to="/org/$orgId/dm/agent/$agentId" params={{ orgId: org.id, agentId: agent.id }} search={{ sessionId: session.id }}>
                <span className="codex-overview__session-title">
                  <strong>{session.title || t("personalCodex.sessions.original")}</strong>
                  {session.work && <span className="small muted">{session.work.title}</span>}
                </span>
                {session.runtimeStatus ? <span className="small muted">{t(`personalCodex.control.status.${session.runtimeStatus}`)}</span> :
                  session.running && <span className="small muted">{t("personalCodex.sessions.running")}</span>}
                <span className="ac-btn ac-btn--sm ac-btn--primary">
                  {local && data.project && !session.managed && !session.running
                    ? t("personalCodex.workspace.develop") : t("personalCodex.workspace.open")}
                  <span aria-hidden="true">→</span>
                </span>
              </Link>
            ))}
          </div>
          {(data.works.length > 0 || !local || !data.project) && <div className="codex-overview__cards">
            <h2>{t("personalCodex.workspace.available")}</h2>
            {!data.works.length && <p className="small muted">{t("personalCodex.overview.noWork")}</p>}
            {data.works.map((work) => <div className="codex-overview__row" key={work.id}>
              <div>{work.number ? <Link to="/org/$orgId/issues/$number" params={{ orgId: org.id, number: String(work.number) }}>
                #{work.number} {work.title}</Link> : work.title}
                <div className="small muted">{t(`issues.status.${work.status}`, { defaultValue: work.status })}</div>
              </div>
              {canStart && <Button variant="ghost" size="sm" onClick={() => { start.reset(); setOpened(work); }}>
                {t("personalCodex.overview.start", { agent: agent.name })}
              </Button>}
            </div>)}
          </div>}
        </>}
        {conversation.length > 0 && <div className="codex-overview__questions" role="log">
          {conversation.map(({ id: itemId, question, answer }) => <div key={itemId} className="codex-control__entry">
            <strong>{question}</strong><p>{answer}</p>
          </div>)}
        </div>}
      </section>
      <form className="codex-control__footer" onSubmit={(event) => {
        event.preventDefault();
        if (draft.trim() && overview.isSuccess && !response.isPending) response.mutate(draft.trim());
      }}>
        <div className="codex-control__compose">
          <label htmlFor={id}>{t("personalCodex.overview.compose", { agent: agent.name })}</label>
          {local && data.project && <span className="small muted">{t("personalCodex.workspace.progress")}</span>}
          <textarea id={id} rows={2} maxLength={2000} value={draft} onChange={(event) => setDraft(event.currentTarget.value)}
            onKeyDown={(event) => {
              if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
              event.preventDefault();
              event.currentTarget.form?.requestSubmit();
            }} />
          {response.isError && <span role="alert">{errorText(t, response.error)}</span>}
          <Button type="submit" variant={local && data.project ? "default" : "primary"} size="sm" loading={response.isPending} disabled={!draft.trim() || !overview.isSuccess}>
            {t("personalCodex.overview.ask")}
          </Button>
        </div>
      </form>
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
