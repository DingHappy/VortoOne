import { keys, type PersonalCodexSessionSummary } from "@vortoone/client";
import { DEFAULT_CODEX_SESSION } from "@vortoone/client/lib/personal-codex-sessions";
import { isLoopback } from "@vortoone/client/lib/server";
import { Button, Menu, MenuHeading, MenuItem, MenuSeparator } from "@vortoone/ui";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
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
  const queryKey = [...keys.org(org.id), "personal-codex-agent", me.user.id, agentId, "sessions"] as const;
  const query = useQuery({
    queryKey,
    enabled: Boolean(agentId) && isLocalCodexOwner(org.role),
    queryFn: () => api.agents.personalCodexSessions(org.id, agentId ?? ""),
    retry: false,
    refetchInterval: (state) => state.state.status === "error" ? false : 8_000,
  });
  return { query, queryKey };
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
