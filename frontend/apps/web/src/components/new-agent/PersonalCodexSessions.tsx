import { keys, type PersonalCodexSessionSummary } from "@vortoone/client";
import { DEFAULT_CODEX_SESSION } from "@vortoone/client/lib/personal-codex-sessions";
import { isLoopback } from "@vortoone/client/lib/server";
import { Button, Menu, MenuHeading, MenuItem, MenuSeparator } from "@vortoone/ui";
import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { useOrg } from "@/components/org-context";
import { desktopPlatform } from "@/lib/desktop";
import "./personal-codex.css";

export function isLocalCodexOwner(role: string): boolean {
  return role === "owner" && typeof window !== "undefined" && desktopPlatform() === "mac" &&
    isLoopback(window.location.origin);
}

export function usePersonalCodexSessions(agentId?: string) {
  const { org, me } = useOrg();
  const api = useApi();
  const queryKey = keys.codexSessionDirectory(org.id, agentId, me.user.id);
  const query = useQuery({
    queryKey,
    enabled: Boolean(agentId) && isLocalCodexOwner(org.role),
    queryFn: () => api.agents.personalCodexSessionDirectory(org.id, agentId ?? ""),
    retry: false,
    refetchInterval: (state) => state.state.status === "error" ? false : 8_000,
  });
  return { query, queryKey };
}

export function PersonalCodexSidebarSessions({ agentId }: { agentId: string }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const { query } = usePersonalCodexSessions(agentId);
  const sessions = query.data?.sessions.filter(({ archived }) => !archived) ?? [];
  return (
    <div className="personal-codex-sidebar" aria-label={t("personalCodex.sessions.title")}>
      {query.isPending && <span className="small muted" role="status">{t("common.loading")}</span>}
      {query.isError && <Button size="sm" variant="ghost" onClick={() => void query.refetch()}>{t("common.retry")}</Button>}
      {sessions.map((session) => (
        <Link key={session.id} className="sidebar__item personal-codex-sidebar__session"
          to="/org/$orgId/dm/agent/$agentId" params={{ orgId: org.id, agentId }} search={{ sessionId: session.id }}
          activeOptions={{ exact: true, includeSearch: true }}>
          <span>{session.title || t("personalCodex.sessions.original")}</span>
          {session.runtimeStatus ? <small>{t(`personalCodex.control.status.${session.runtimeStatus}`)}</small> :
            session.running && <small>{t("personalCodex.sessions.running")}</small>}
        </Link>
      ))}
      <Link className="sidebar__item personal-codex-sidebar__session" to="/org/$orgId/codex-sessions"
        params={{ orgId: org.id }} search={{ agentId, create: true }}>
        <span>＋ {t("personalCodex.sessions.new")}</span>
      </Link>
    </div>
  );
}

export function PersonalCodexSessionPicker({ agentId, current, sessions }: {
  agentId: string;
  current?: PersonalCodexSessionSummary;
  sessions: readonly PersonalCodexSessionSummary[];
}) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const navigate = useNavigate();
  const title = current?.title || t("personalCodex.sessions.original");
  const active = sessions.filter((session) => !session.archived);
  const currentId = current?.id ?? DEFAULT_CODEX_SESSION;

  return (
    <Menu
      align="end"
      label={t("personalCodex.sessions.switch")}
      trigger={
        <Button variant="ghost" size="sm" icon="message" className="personal-codex-session-picker"
          title={title} aria-label={t("personalCodex.sessions.switch")}>
          <span className="personal-codex-session-picker__title">{title}</span>
        </Button>
      }
    >
      {active.length > 0 && (
        <>
          <MenuHeading>{t("personalCodex.sessions.title")}</MenuHeading>
          {active.map(({ id, title }) => (
            <MenuItem key={id} icon={id === currentId ? "check" : "message"} disabled={id === currentId}
              onSelect={() => void navigate({ to: "/org/$orgId/dm/agent/$agentId",
                params: { orgId: org.id, agentId }, search: { sessionId: id } })}>
              {title || t("personalCodex.sessions.original")}
            </MenuItem>
          ))}
          <MenuSeparator />
        </>
      )}
      <MenuItem icon="issues" onSelect={() => void navigate({ to: "/org/$orgId/codex-sessions",
        params: { orgId: org.id }, search: { agentId } })}>
        {t("personalCodex.sessions.manage")}
      </MenuItem>
    </Menu>
  );
}
