import type { Agent, PersonalCodexSessionSummary } from "@vortoone/client";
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
import { OpenCodeSessionsPanel } from "./OpenCodeSessionsPanel";
import { SessionTitleDialog } from "./SessionTitleDialog";
import "./codex-sessions.css";

export function CodexSessionsPage({ agentId, backend, sessionId }: {
  agentId?: string;
  backend?: "opencode";
  sessionId?: string;
}) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const navigate = useNavigate();
  const directory = useDirectory(org.id);
  const agents = directory.agents.filter((agent) => agent.personalCodex);
  const selected = agents.find((agent) => agent.id === agentId) ?? agents[0];
  if (!isLocalCodexOwner(org.role)) {
    return <div className="page page--mid"><EmptyState icon="lock">{t("personalCodex.sessions.localOnly")}</EmptyState></div>;
  }
  const runtimePicker = (
    <div className="codex-sessions__providers" role="group" aria-label={t("personalSessions.runtimePicker")}>
      <Button size="sm" variant={backend ? "ghost" : "default"} aria-pressed={!backend} onClick={() => {
        if (backend) void navigate({ to: "/org/$orgId/codex-sessions", params: { orgId: org.id }, search: {} });
      }}>Codex</Button>
      <Button size="sm" variant={backend ? "default" : "ghost"} aria-pressed={Boolean(backend)} onClick={() => {
        if (!backend) void navigate({ to: "/org/$orgId/codex-sessions", params: { orgId: org.id },
          search: { backend: "opencode" } });
      }}>OpenCode</Button>
    </div>
  );
  if (backend === "opencode") {
    return <OpenCodeSessionsPanel key={org.id} sessionId={sessionId} runtimePicker={runtimePicker} />;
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
    <SessionList key={selected.id} agent={selected} runtimePicker={runtimePicker} agentPicker={agents.length > 1 ? (
      <Select aria-label={t("personalCodex.sessions.agent")} value={selected.id}
        options={agents.map((agent) => ({ value: agent.id, label: agent.name }))}
        onValueChange={(id) => void navigate({ to: "/org/$orgId/codex-sessions", params: { orgId: org.id },
          search: { agentId: id } })} />
    ) : undefined} />
  );
}

function SessionList({ agent, agentPicker, runtimePicker }: {
  agent: Agent;
  agentPicker?: ReactNode;
  runtimePicker: ReactNode;
}) {
  const { t, i18n } = useTranslation();
  const { org } = useOrg();
  const api = useApi();
  const cache = useQueryClient();
  const toast = useToast();
  const navigate = useNavigate();
  const { query, queryKey } = usePersonalCodexSessions(agent.id);
  const [archived, setArchived] = useState(false);
  const [editing, setEditing] = useState<"new" | PersonalCodexSessionSummary | null>(null);
  const [archiving, setArchiving] = useState<PersonalCodexSessionSummary | null>(null);
  const remember = async (row: PersonalCodexSessionSummary) => {
    await cache.cancelQueries({ queryKey });
    cache.setQueryData<PersonalCodexSessionSummary[]>(queryKey, (old = []) => [
      row, ...old.filter((item) => item.id !== row.id),
    ]);
    void cache.invalidateQueries({ queryKey });
  };
  const archive = useMutation({
    mutationFn: (row: PersonalCodexSessionSummary) =>
      api.agents.updatePersonalCodexSession(org.id, agent.id, row.id, { archived: !row.archived }),
    meta: { silent: true },
    onError: (error) => toast.show(errorText(t, error), "error"),
    onSuccess: async (row) => { await remember(row); setArchiving(null); },
  });
  const sessions = (query.data ?? []).filter((row) => row.archived === archived)
    .sort((a, b) => (b.updatedAt ?? b.createdAt ?? "").localeCompare(a.updatedAt ?? a.createdAt ?? ""));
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
                          {session.running && <span>{t("personalCodex.sessions.running")}</span>}
                          {!session.threadId && !session.running && <span>{t("personalCodex.sessions.empty")}</span>}
                          {date && <time dateTime={date}>{relativeTime(t, i18n.language, date)}</time>}
                        </span>
                      </span>
                    </Link>
                    <div className="codex-sessions__actions">
                      <PersonalCodexHandoff agentId={agent.id} sessionId={session.id} snapshot={session} />
                      <Menu label={t("personalCodex.sessions.actions", { title })} align="end" trigger={
                        <Button iconOnly icon="more" size="sm" variant="ghost"
                          aria-label={t("personalCodex.sessions.actions", { title })} />
                      }>
                        <MenuItem icon="edit" onSelect={() => setEditing(session)}>
                          {t("personalCodex.sessions.rename")}
                        </MenuItem>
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
      {editing && <SessionTitleDialog currentTitle={editing === "new" ? undefined : editing.title}
        save={(title) => editing === "new" ? api.agents.createPersonalCodexSession(org.id, agent.id, title) :
          api.agents.updatePersonalCodexSession(org.id, agent.id, editing.id, { title })}
        onClose={() => setEditing(null)} onSave={async (row) => {
          await remember(row);
          const newSession = editing === "new";
          setEditing(null);
          if (newSession) void navigate({ to: "/org/$orgId/dm/agent/$agentId",
            params: { orgId: org.id, agentId: agent.id }, search: { sessionId: row.id } });
        }} />}
      {archiving && <Dialog open title={t("personalCodex.sessions.archive")} closeLabel={t("common.close")}
        onOpenChange={(open) => { if (!open && !archive.isPending) setArchiving(null); }}>
        <DialogBody>{t("personalCodex.sessions.archiveHint", { title: archiving.title })}</DialogBody>
        <DialogFooter>
          <Button disabled={archive.isPending} onClick={() => setArchiving(null)}>{t("common.cancel")}</Button>
          <Button variant="primary" loading={archive.isPending} onClick={() => archive.mutate(archiving)}>
            {t("personalCodex.sessions.archive")}
          </Button>
        </DialogFooter>
      </Dialog>}
    </div>
  );
}
