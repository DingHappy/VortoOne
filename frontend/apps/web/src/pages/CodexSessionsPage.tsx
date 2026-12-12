import type { Agent, CodexSessionDirectory, PersonalCodexSessionSummary } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { relativeTime } from "@vortoone/client/lib/format";
import {
  Button, Dialog, DialogBody, DialogFooter, EmptyState, Icon, Menu, MenuItem, PageHeader, Select,
} from "@vortoone/ui";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { type ReactNode, useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { ErrorState, LoadingList } from "@/components/Loading";
import { PersonalCodexHandoff } from "@/components/new-agent/PersonalCodexHandoff";
import { isLocalCodexOwner, usePersonalCodexSessions } from "@/components/new-agent/PersonalCodexSessions";
import { useOrg } from "@/components/org-context";
import { useDirectory } from "@/hooks/useDirectory";
import { useToast } from "@/lib/toast";
import { ExternalCodexSessions } from "./ExternalCodexSessions";
import { OpenCodeSessionsPanel } from "./OpenCodeSessionsPanel";
import { SessionTitleDialog } from "./SessionTitleDialog";
import "./codex-sessions.css";

export function CodexSessionsPage({ agentId, backend, sessionId, create, source, ref }: {
  agentId?: string;
  backend?: "opencode";
  sessionId?: string;
  create?: true;
  source?: "local";
  ref?: string;
}) {
  const { t } = useTranslation();
  const { org, me } = useOrg();
  const navigate = useNavigate();
  const directory = useDirectory(org.id);
  const agents = directory.agents.filter((agent) => agent.personalCodex);
  const selected = agents.find((agent) => agent.id === agentId) ?? agents[0];
  if (!isLocalCodexOwner(org.role)) {
    return <div className="page page--mid"><EmptyState icon="lock">{t("personalCodex.sessions.localOnly")}</EmptyState></div>;
  }
  const local = source === "local" || (!selected && !directory.loading && !agentId && !create);
  const toSessions = (search: { backend: "opencode" } | { source: "local" } | { agentId: string }) =>
    void navigate({ to: "/org/$orgId/codex-sessions", params: { orgId: org.id }, search });
  const runtimePicker = (
    <div className="codex-sessions__providers" role="group" aria-label={t("personalSessions.runtimePicker")}>
      <Button size="sm" variant={!backend && local ? "default" : "ghost"} aria-pressed={!backend && local}
        onClick={() => toSessions({ source: "local" })}>{t("externalCodex.localHistory")}</Button>
      {selected && <Button size="sm" variant={!backend && !local ? "default" : "ghost"} aria-pressed={!backend && !local}
        onClick={() => toSessions({ agentId: selected.id })}>{t("externalCodex.agentSessions")}</Button>}
      <Button size="sm" variant={backend ? "default" : "ghost"} aria-pressed={Boolean(backend)}
        onClick={() => toSessions({ backend: "opencode" })}>OpenCode</Button>
    </div>
  );
  if (backend === "opencode") {
    return <OpenCodeSessionsPanel key={org.id} sessionId={sessionId} runtimePicker={runtimePicker} />;
  }
  if (local) {
    return <ExternalCodexSessions key={`${org.id}:${me.user.id}`} sessionRef={ref} runtimePicker={runtimePicker} />;
  }
  if (directory.loading || !selected) {
    return (
      <div className="page page--list codex-sessions">
        <PageHeader title={t("personalSessions.title")} actions={runtimePicker} />
        {directory.loading ? <LoadingList /> :
          <EmptyState icon="agent">{t("personalCodex.sessions.noAgent")}</EmptyState>}
      </div>
    );
  }
  return (
    <SessionList key={`${selected.id}:${create}`} agent={selected} startNew={create} runtimePicker={runtimePicker} agentPicker={agents.length > 1 ? (
      <Select aria-label={t("personalCodex.sessions.agent")} value={selected.id}
        options={agents.map((agent) => ({ value: agent.id, label: agent.name }))}
        onValueChange={(id) => void navigate({ to: "/org/$orgId/codex-sessions", params: { orgId: org.id },
          search: { agentId: id } })} />
    ) : undefined} />
  );
}

function SessionList({ agent, agentPicker, runtimePicker, startNew }: {
  agent: Agent;
  agentPicker?: ReactNode;
  runtimePicker: ReactNode;
  startNew?: true;
}) {
  const { t, i18n } = useTranslation();
  const { org } = useOrg();
  const api = useApi();
  const cache = useQueryClient();
  const toast = useToast();
  const navigate = useNavigate();
  const { query, queryKey } = usePersonalCodexSessions(agent.id);
  const [archived, setArchived] = useState(false);
  const [agentStarts, setAgentStarts] = useState(false);
  const [editing, setEditing] = useState<"new" | PersonalCodexSessionSummary | null>(startNew ? "new" : null);
  const [archiving, setArchiving] = useState<PersonalCodexSessionSummary | null>(null);
  const [enabling, setEnabling] = useState<PersonalCodexSessionSummary | null>(null);
  const remember = async (row: PersonalCodexSessionSummary) => {
    await cache.cancelQueries({ queryKey });
    cache.setQueryData<CodexSessionDirectory>(queryKey, (old) => ({
      ...old,
      sessions: [row, ...(old?.sessions ?? []).filter((item) => item.id !== row.id)],
    }));
    void cache.invalidateQueries({ queryKey });
  };
  const archive = useMutation({
    mutationFn: (row: PersonalCodexSessionSummary) =>
      api.agents.updatePersonalCodexSession(org.id, agent.id, row.id, { archived: !row.archived }),
    meta: { silent: true },
    onError: (error) => toast.show(errorText(t, error), "error"),
    onSuccess: async (row) => { await remember(row); setArchiving(null); },
  });
  const enable = useMutation({
    mutationFn: (row: PersonalCodexSessionSummary) =>
      api.agents.updatePersonalCodexSession(org.id, agent.id, row.id, { managed: true }),
    meta: { silent: true },
    onSuccess: async (row) => {
      await remember(row);
      setEnabling(null);
      void navigate({ to: "/org/$orgId/dm/agent/$agentId", params: { orgId: org.id, agentId: agent.id }, search: { sessionId: row.id } });
    },
  });
  const sessions = (query.data?.sessions ?? []).filter((row) => row.archived === archived)
    .sort((a, b) => (b.updatedAt ?? b.createdAt ?? "").localeCompare(a.updatedAt ?? a.createdAt ?? ""));
  const canCreateManaged = query.data?.managedAvailable && (!agent.personalCodexProject || query.data.projectManagedAvailable);
  return (
    <div className="page page--list codex-sessions">
      <PageHeader title={t("personalSessions.title")} actions={
        <>{runtimePicker}{agentPicker}<Button variant="primary" icon="plus" disabled={!query.isSuccess}
          onClick={() => setEditing("new")}>{t("personalCodex.sessions.new")}</Button></>
      } />
      {query.isPending && <LoadingList />}
      {query.isError && !query.data && <ErrorState error={query.error} onRetry={() => void query.refetch()} />}
      {query.data && (
        <>
          <div className="codex-sessions__filters" aria-label={t("personalCodex.sessions.filter")} role="group">
            <Button size="sm" variant={archived ? "ghost" : "default"} aria-pressed={!archived}
              onClick={() => setArchived(false)}>{t("personalCodex.sessions.active")}</Button>
            <Button size="sm" variant={archived ? "default" : "ghost"} aria-pressed={archived}
              onClick={() => setArchived(true)}>{t("personalCodex.sessions.archived")}</Button>
          </div>
          {sessions.length === 0 ? (
            <EmptyState icon={archived ? "archiveBox" : "message"}>{t(archived ? "personalCodex.sessions.noArchive" :
              "personalCodex.sessions.noActive")}</EmptyState>
          ) : (
            <ul className="codex-sessions__rows">
              {sessions.map((session) => {
                const title = session.title || t("personalCodex.sessions.original");
                const date = session.updatedAt ?? session.createdAt;
                return (
                  <li key={session.id} className="codex-sessions__row">
                    <Link className="codex-sessions__open" to="/org/$orgId/dm/agent/$agentId"
                      params={{ orgId: org.id, agentId: agent.id }} search={{ sessionId: session.id }}>
                      <Icon name="message" size={20} />
                      <span className="codex-sessions__text">
                        <span className="codex-sessions__name">{title}</span>
                        <span className="small muted codex-sessions__meta">
                          {agent.personalCodexProject && <span>{agent.personalCodexProject}</span>}
                          {session.managed && <span>{t("personalCodex.control.managed")}</span>}
                          {session.runtimeStatus ? <span>{t(`personalCodex.control.status.${session.runtimeStatus}`)}</span> :
                            session.running ? <span>{t("personalCodex.sessions.running")}</span> : null}
                          {!session.managed && !session.threadId && !session.running && <span>{t("personalCodex.sessions.empty")}</span>}
                          {date && <time dateTime={date}>{relativeTime(t, i18n.language, date)}</time>}
                        </span>
                      </span>
                    </Link>
                    <div className="codex-sessions__actions">
                      {!session.managed && <PersonalCodexHandoff agentId={agent.id} sessionId={session.id} snapshot={session} />}
                      <Menu label={t("personalCodex.sessions.actions", { title })} align="end" trigger={
                        <Button iconOnly icon="more" size="sm" variant="ghost"
                          aria-label={t("personalCodex.sessions.actions", { title })} />
                      }>
                        <MenuItem icon="edit" onSelect={() => setEditing(session)}>
                          {t("personalCodex.sessions.rename")}
                        </MenuItem>
                        {session.canEnableManaged && <MenuItem icon="message" onSelect={() => { enable.reset(); setEnabling(session); }}>
                          {t("personalCodex.control.enable")}
                        </MenuItem>}
                        <MenuItem icon={session.archived ? "unarchive" : "archiveBox"} disabled={session.running || archive.isPending}
                          onSelect={() => session.archived ? archive.mutate(session) : setArchiving(session)}>
                          {t(session.archived ? "personalCodex.sessions.restore" : "personalCodex.sessions.archive")}
                        </MenuItem>
                      </Menu>
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </>
      )}
      {editing && (editing !== "new" || query.isSuccess) && <SessionTitleDialog currentTitle={editing === "new" ? undefined : editing.title}
        extra={editing === "new" && canCreateManaged ? <label className="codex-sessions__managed-option">
          <input type="checkbox" checked={agentStarts} onChange={(event) => setAgentStarts(event.currentTarget.checked)} />
          {t("personalCodex.control.allowAgent", { agent: agent.name })}
        </label> : undefined}
        save={(title) => editing === "new" ? api.agents.createPersonalCodexSession(org.id, agent.id, title,
          canCreateManaged ? { managed: true, controller: agentStarts ? "agent" : "human" } : undefined) :
          api.agents.updatePersonalCodexSession(org.id, agent.id, editing.id, { title })}
        onClose={() => {
          setEditing(null);
          setAgentStarts(false);
          if (startNew) void navigate({ to: "/org/$orgId/codex-sessions", params: { orgId: org.id }, search: { agentId: agent.id }, replace: true });
        }} onSave={async (row) => {
          await remember(row);
          const newSession = editing === "new";
          setEditing(null);
          setAgentStarts(false);
          if (newSession) void navigate({ to: "/org/$orgId/dm/agent/$agentId",
            params: { orgId: org.id, agentId: agent.id }, search: { sessionId: row.id } });
        }} />}
      {archiving && <Dialog open title={t("personalCodex.sessions.archive")} closeLabel={t("common.close")}
        onOpenChange={(open) => { if (!open && !archive.isPending) setArchiving(null); }}>
        <DialogBody>{t(archiving.managed ? "personalCodex.control.archiveHint" : "personalCodex.sessions.archiveHint", { title: archiving.title })}</DialogBody>
        <DialogFooter>
          <Button disabled={archive.isPending} onClick={() => setArchiving(null)}>{t("common.cancel")}</Button>
          <Button variant="primary" loading={archive.isPending} onClick={() => archive.mutate(archiving)}>
            {t("personalCodex.sessions.archive")}
          </Button>
        </DialogFooter>
      </Dialog>}
      {enabling && <Dialog open title={t("personalCodex.control.enable")} closeLabel={t("common.close")}
        onOpenChange={(open) => { if (!open && !enable.isPending) setEnabling(null); }}>
        <DialogBody>
          <p>{t("personalCodex.control.enableHint", { title: enabling.title })}</p>
          {enable.isError && <p role="alert">{errorText(t, enable.error)}</p>}
        </DialogBody>
        <DialogFooter>
          <Button disabled={enable.isPending} onClick={() => setEnabling(null)}>{t("common.cancel")}</Button>
          <Button variant="primary" loading={enable.isPending} onClick={() => enable.mutate(enabling)}>
            {t("personalCodex.control.enable")}
          </Button>
        </DialogFooter>
      </Dialog>}
    </div>
  );
}
