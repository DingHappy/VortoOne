import { type ApiClient, ApiError, createRequester, keys, type Me, useAiStatus } from "@vortoone/client";
import { isMainChannelAgent } from "@vortoone/client/lib/channel-access";
import { draftKeyOf } from "@vortoone/client/lib/composer-drafts";
import { setDraftFor } from "@vortoone/client/lib/drafts";
import { errorText } from "@vortoone/client/lib/errors";
import { freeHandle } from "@vortoone/client/lib/new-agent";
import { Button, Dialog, DialogBody, SettingNote } from "@vortoone/ui";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useCallback, useEffect, useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { readComposerDraft } from "@/hooks/useComposerDraft";
import { NATIVE_MODEL_TESTED_EVENT, openDesktopModelSetup } from "@/lib/desktop-metadata";
import { isLocalCodexOwner } from "./new-agent/PersonalCodexSessions";
import { useOrg } from "./org-context";
import "./desktop-ai-setup.css";

const request = createRequester();
export type LocalAi = "codex" | "opencode" | "pi";
export type LocalAiTarget = { agentId: string; piDraft?: string } | { openCodeSessionId: string };
type PiStatus = "ready" | "cli_missing" | "cli_untrusted" | "pi_config_missing" | "pi_config_unsupported" | "unavailable";

export function piTaskDraft(text: string) {
  const clean = text.trimStart();
  if (/^\/pi\s/.test(clean)) return clean;
  return clean === "/pi" ? "/pi " : `/pi ${text}`;
}

export async function prepareLocalAi(
  api: ApiClient,
  orgId: string,
  choice: LocalAi,
  sessionTitle: string,
): Promise<LocalAiTarget> {
  if (choice === "opencode") {
    const sessions = await api.personalOpenCode.sessions(orgId);
    const session = sessions.find(({ title, nativeId }) => title === sessionTitle && !nativeId) ??
      await api.personalOpenCode.create(orgId, sessionTitle);
    return { openCodeSessionId: session.id };
  }
  const agents = await api.agents.list(orgId);
  if (choice === "pi") {
    const main = agents.find(isMainChannelAgent);
    if (!main) throw new Error("Main assistant missing");
    return { agentId: main.id, piDraft: "/pi " };
  }
  const existing = agents.find((agent) =>
    agent.personalCodex && !agent.personalCodexProject && agent.canTalk !== false && agent.name === "Codex",
  );
  if (existing) return { agentId: existing.id };
  const handles = new Set(agents.map(({ handle }) => handle));
  const agent = await api.agents.createPersonalCodex(orgId, {
    name: "Codex",
    handle: handles.has("codex") ? freeHandle("codex", handles) : "codex",
  });
  return { agentId: agent.id };
}

export function useOpenLocalAi() {
  const navigate = useNavigate();
  return useCallback((orgId: string, target: LocalAiTarget, replace = false) => {
    if ("openCodeSessionId" in target) {
      return navigate({
        to: "/org/$orgId/codex-sessions",
        params: { orgId },
        search: { backend: "opencode", sessionId: target.openCodeSessionId },
        replace,
      });
    }
    if (target.piDraft) setDraftFor(`agent:${target.agentId}`, target.piDraft);
    return navigate({
      to: "/org/$orgId/dm/agent/$agentId",
      params: { orgId, agentId: target.agentId },
      replace,
    });
  }, [navigate]);
}

export function DesktopAiChoices({
  orgId, userId, detectLocal, configured, onUse, onConfigure, onTest, testLabel, busy = false,
}: {
  orgId: string;
  userId: string;
  detectLocal: boolean;
  configured: boolean;
  onUse: (tool: LocalAi) => void;
  onConfigure?: () => void;
  onTest?: () => void;
  testLabel?: string;
  busy?: boolean;
}) {
  const { t } = useTranslation();
  const api = useApi();
  const localTitle = useId();
  const codex = useQuery({
    queryKey: keys.personalCodexStatus(orgId, userId),
    queryFn: () => api.agents.personalCodexStatus(orgId),
    enabled: detectLocal,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const opencode = useQuery({
    queryKey: ["personal-opencode", orgId, userId, "status"],
    queryFn: () => api.personalOpenCode.status(orgId),
    enabled: detectLocal,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const pi = useQuery({
    queryKey: [...keys.org(orgId), "executor", userId, "pi"],
    queryFn: () => request<{ status: PiStatus }>(`/api/app/organizations/${encodeURIComponent(orgId)}/pi/status`),
    enabled: detectLocal,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const tools = [
    { id: "codex", name: codex.data?.version ? `Codex CLI ${codex.data.version}` : "Codex", query: codex, status: t(`personalCodex.status.${codex.data?.status ?? "missing"}`) },
    {
      id: "opencode", name: "OpenCode", query: opencode,
      status: opencode.data?.status === "ready" ? t("executors.openCodeDetected") :
        t(`personalOpenCode.status.${opencode.data?.status ?? "missing"}`),
    },
    {
      id: "pi", name: "Pi", query: pi,
      status: pi.data?.status === "ready" ? t("onboarding.desktopSetup.localAiPiReady") :
        t(`executors.status.${pi.data?.status ?? "unavailable"}`),
    },
  ] as const;
  const ready = detectLocal ? tools.filter(({ query }) =>
    query.isSuccess && !query.isFetching && query.data.status === "ready"
  ) : [];
  const checking = detectLocal && tools.some(({ query }) => query.isFetching);
  const test = configured && onTest;
  return (
    <div className="desktop-ai-choices" aria-busy={busy || undefined}>
      {ready.length > 0 && (
        <section aria-labelledby={localTitle}>
          <h2 id={localTitle}>{t("onboarding.desktopSetup.localAiTitle")}</h2>
          <p>{t("onboarding.desktopSetup.localAiLead")}</p>
          <ul className="desktop-ai-choices__list">
            {ready.map(({ id, name, status }, index) => (
              <li className="desktop-ai-choices__row" key={id}>
                <div>
                  <strong>{name}</strong>
                  <p className="small muted">{status}</p>
                </div>
                <Button type="button" size="sm" variant={index === 0 && !test ? "primary" : "default"}
                  disabled={busy} onClick={() => onUse(id)}>
                  {t(id === "pi" ? "onboarding.desktopSetup.localAiUsePi" : "onboarding.desktopSetup.localAiUse", { tool: name })}
                </Button>
              </li>
            ))}
          </ul>
        </section>
      )}
      {(onConfigure || test) && <section>
        <h2>{t("executors.defaultModel")}</h2>
        <p>{t(configured ? "onboarding.desktopSetup.modelSaved" : "onboarding.desktopSetup.modelSettingsLead")}</p>
        <div className="desktop-ai-choices__actions">
          {test && <Button type="button" variant="primary" disabled={busy} onClick={test}>
            {testLabel ?? t("onboarding.desktopSetup.testModelConnection")}
          </Button>}
          {onConfigure && <Button type="button" variant={ready.length || test ? "default" : "primary"}
            disabled={busy} onClick={onConfigure}>
            {t(configured ? "onboarding.desktopSetup.manageModels" : "onboarding.desktopSetup.configureAssistant")}
          </Button>}
        </div>
      </section>}
      {detectLocal && (
        <details className="desktop-ai-choices__details">
          <summary>
            {t("onboarding.desktopSetup.localAiDetectionDetails")}
            <span role="status">
              {checking ? t("common.loading") : t(ready.length ? "executors.status.ready" : "onboarding.desktopSetup.localAiNoneReady")}
            </span>
          </summary>
          <ul className="desktop-ai-choices__list">
            {tools.map(({ id, name, query, status }) => (
              <li className="desktop-ai-choices__row" key={id}>
                <div>
                  <strong>{name}</strong>
                  <p className="small muted">
                    {query.isFetching ? t("common.loading") : query.isError ? t("executors.status.unavailable") : status}
                  </p>
                </div>
              </li>
            ))}
          </ul>
          <Button type="button" size="sm" variant="ghost" icon="refresh" disabled={checking || busy}
            onClick={() => void Promise.all(tools.map(({ query }) => query.refetch()))}>
            {t("executors.detectAgain")}
          </Button>
        </details>
      )}
    </div>
  );
}

/** Home and the main conversation return to the same choices as initial setup. */
export function DesktopAiSetupDialog({ onClose, usePiHere }: {
  onClose: () => void;
  usePiHere?: () => boolean;
}) {
  const { t } = useTranslation();
  const { org, me } = useOrg();
  const api = useApi();
  const cache = useQueryClient();
  const open = useOpenLocalAi();
  const status = useAiStatus(org.id);
  const configured = status.data?.apiKey === true;
  const [piBlocked, setPiBlocked] = useState(false);
  const choose = useMutation({
    meta: { silent: true },
    mutationFn: async (choice: LocalAi) => {
      const target = await prepareLocalAi(api, org.id, choice, t("onboarding.desktopSetup.localAiSession"));
      if (!("agentId" in target) || !target.piDraft || usePiHere) return target;
      const dm = await api.dms.open(org.id, { agentId: target.agentId });
      const draft = readComposerDraft(me.user.id, draftKeyOf(dm.channelId));
      if (draft?.missionReply) return null;
      return { ...target, piDraft: piTaskDraft(draft?.text ?? "") };
    },
    onSuccess: async (target, choice) => {
      if (!target || ("agentId" in target && target.piDraft && usePiHere && !usePiHere())) {
        setPiBlocked(true);
        return;
      }
      if (choice === "codex") await cache.invalidateQueries({ queryKey: keys.agents(org.id) });
      if (choice === "opencode") {
        void cache.invalidateQueries({ queryKey: ["personal-opencode", org.id, me.user.id, "sessions"] });
      }
      if (!("agentId" in target && target.piDraft && usePiHere)) void open(org.id, target);
      onClose();
    },
  });
  const verify = useMutation({
    meta: { silent: true },
    mutationFn: async () => {
      let conflict: ApiError | undefined;
      try {
        await request("/api/app/desktop-setup", { method: "PATCH", json: { step: "model" } });
      } catch (error) {
        if (!(error instanceof ApiError) || error.status !== 409) throw error;
        conflict = error;
      }
      await cache.refetchQueries({ queryKey: keys.me, exact: true }, { throwOnError: true });
      const profile = cache.getQueryData<Me>(keys.me);
      if (!profile || profile.desktopModelDeferred) {
        throw conflict ?? new Error("Desktop setup has not confirmed the default model");
      }
    },
    onSuccess: onClose,
  });
  const { isPending: verifying, mutate: verifyModel } = verify;
  const refetchStatus = status.refetch;
  useEffect(() => {
    const refresh = () => { void refetchStatus(); };
    window.addEventListener("vortoone:desktop-models-changed", refresh);
    window.addEventListener("focus", refresh);
    return () => {
      window.removeEventListener("vortoone:desktop-models-changed", refresh);
      window.removeEventListener("focus", refresh);
    };
  }, [refetchStatus]);
  useEffect(() => {
    const apply = () => {
      if (me.desktopModelDeferred && !verifying) verifyModel();
      else if (!me.desktopModelDeferred) onClose();
    };
    window.addEventListener(NATIVE_MODEL_TESTED_EVENT, apply);
    return () => window.removeEventListener(NATIVE_MODEL_TESTED_EVENT, apply);
  }, [me.desktopModelDeferred, onClose, verifying, verifyModel]);
  const busy = choose.isPending || verifying;
  const error = verify.error ?? choose.error;
  return (
    <Dialog open onOpenChange={(value) => { if (!value && !busy) onClose(); }}
      title={t("onboarding.desktopSetup.modelTitle")} closeLabel={t("common.close")} width={520}>
      <DialogBody>
        <DesktopAiChoices
          orgId={org.id}
          userId={me.user.id}
          detectLocal={isLocalCodexOwner(org.role)}
          configured={configured}
          busy={busy}
          onUse={(choice) => { setPiBlocked(false); choose.mutate(choice); }}
          onConfigure={() => openDesktopModelSetup(configured)}
          onTest={me.desktopModelDeferred ? verifyModel : undefined}
        />
        {piBlocked && <SettingNote icon="alert" live>{t("onboarding.desktopSetup.localAiPiDraftBlocked")}</SettingNote>}
        {error && (
          <SettingNote icon="alert" live>{error instanceof ApiError
            ? errorText(t, error)
            : t(verify.error ? "onboarding.desktopSetup.setupStatusRetry" : "onboarding.desktopSetup.localAiMissingTarget")}</SettingNote>
        )}
      </DialogBody>
    </Dialog>
  );
}
