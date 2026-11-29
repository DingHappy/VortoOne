import { keys, type PersonalCodexSession } from "@vortoone/client";
import { DEFAULT_CODEX_SESSION } from "@vortoone/client/lib/personal-codex-sessions";
import { isLoopback } from "@vortoone/client/lib/server";
import { Button } from "@vortoone/ui";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { useOrg } from "@/components/org-context";
import { desktopPlatform } from "@/lib/desktop";
import { desktopMetadata, NATIVE_OPEN_CODEX_PATH } from "@/lib/desktop-metadata";
import { useToast } from "@/lib/toast";
import "./personal-codex.css";

const THREAD_ID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;

/** Only a Mac shell advertising the native path offers it in the owner's private chat. */
export function PersonalCodexHandoff({ agentId, sessionId, snapshot }: {
  agentId: string;
  sessionId?: string;
  /** A list already has the status; only refetch the specific session before opening it. */
  snapshot?: PersonalCodexSession;
}) {
  const { org } = useOrg();
  if (org.role !== "owner" || desktopPlatform() !== "mac" ||
      desktopMetadata()?.personalCodexHandoff !== true || !isLoopback(window.location.origin)) {
    return null;
  }
  return <HandoffControl key={JSON.stringify([org.id, agentId, sessionId ?? DEFAULT_CODEX_SESSION])}
    agentId={agentId} sessionId={sessionId} snapshot={snapshot} />;
}

function HandoffControl({ agentId, sessionId, snapshot }: {
  agentId: string; sessionId?: string; snapshot?: PersonalCodexSession;
}) {
  const { t } = useTranslation();
  const { org, me } = useOrg();
  const api = useApi();
  const toast = useToast();
  const statusId = useId();
  const active = useRef(false);
  const pendingOpen = useRef(false);
  const [opening, setOpening] = useState(false);
  useEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);
  const session = useQuery({
    queryKey: [...keys.org(org.id), "personal-codex-agent", me.user.id, agentId, "session", sessionId ?? DEFAULT_CODEX_SESSION],
    queryFn: () => api.agents.personalCodexSession(org.id, agentId, sessionId),
    enabled: snapshot === undefined,
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: "always",
    refetchInterval: (query) => query.state.status === "error" ? false :
      query.state.data?.threadId && !query.state.data.running ? 8_000 : 3_000,
  });
  const info = snapshot ?? session.data;
  const id = info?.threadId;
  const state = !info && session.isPending ? "checking" : !snapshot && session.isError ? "unavailable" :
    info?.running ? "running" : id === null ? "empty" : id && THREAD_ID.test(id) ? "ready" : "unavailable";
  const status = t(`personalCodex.handoff.${state}`);

  const open = async () => {
    if (state !== "ready" || !id || pendingOpen.current) return;
    pendingOpen.current = true;
    setOpening(true);
    try {
      // The same session must still be idle and authorized at the moment of handoff.
      const latest = await session.refetch({ cancelRefetch: false });
      if (!active.current) return;
      if (!latest.isSuccess || latest.data.threadId !== id || latest.data.running) {
        toast.show(t("personalCodex.handoff.changed"), "error");
        return;
      }
      const path = sessionId === undefined && snapshot === undefined ? id :
        `${encodeURIComponent(agentId)}/${encodeURIComponent(sessionId ?? DEFAULT_CODEX_SESSION)}/${id}`;
      window.location.assign(`${NATIVE_OPEN_CODEX_PATH}/${path}`);
    } catch {
      if (active.current) toast.show(t("personalCodex.handoff.unavailable"), "error");
    } finally {
      pendingOpen.current = false;
      if (active.current) setOpening(false);
    }
  };

  return (
    <span className="personal-codex-handoff">
      <Button
        size="sm"
        variant="ghost"
        icon="external"
        className="personal-codex-handoff__button"
        loading={opening}
        aria-disabled={state !== "ready" || undefined}
        aria-label={t("personalCodex.handoff.open")}
        aria-describedby={statusId}
        title={status}
        onClick={() => void open()}
      >
        <span className="personal-codex-handoff__label">{t("personalCodex.handoff.open")}</span>
      </Button>
      <span id={statusId} className="ac-visually-hidden" role="status">{status}</span>
    </span>
  );
}
