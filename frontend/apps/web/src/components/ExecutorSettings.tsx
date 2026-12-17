import { createRequester, keys, newClientId } from "@vortoone/client";
import { isMainChannelAgent } from "@vortoone/client/lib/channel-access";
import { errorText } from "@vortoone/client/lib/errors";
import {
  Alert,
  Button,
  Card,
  CardHeader,
  Dialog,
  DialogBody,
  DialogFooter,
  Field,
  Select,
  Textarea,
} from "@vortoone/ui";
import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { CommandBlock } from "@/components/machine-bits";
import { HarnessHubCard } from "@/components/HarnessHubCard";
import {
  PersonalCodexDialog,
  usePersonalCodexStatus,
} from "@/components/new-agent/PersonalCodexDialog";
import { isLocalCodexOwner } from "@/components/new-agent/PersonalCodexSessions";
import { useOrg } from "@/components/org-context";
import { useDirectory } from "@/hooks/useDirectory";
import { canOpenDesktopModelSettings, openDesktopDeepSeekModelSetup, openDesktopModelSetup } from "@/lib/desktop-metadata";

const request = createRequester();
const TOOLS = [
  { id: "antigravity", name: "Antigravity", install: "https://antigravity.google/docs/cli-getting-started" },
  { id: "deepseek-harness", name: "DeepSeek Harness", install: "https://www.deepseek.com/en/download/" },
  { id: "pi", name: "Pi", install: "https://github.com/earendil-works/pi/tree/main/packages/coding-agent" },
] as const;
const CODEX_INSTALL = "https://developers.openai.com/codex/cli/";
const OPENCODE_INSTALL = "https://opencode.ai/docs/";
const OPENCODE_PROVIDERS = "https://opencode.ai/docs/providers/";
type Tool = (typeof TOOLS)[number];
type Status =
  | "ready"
  | "cli_missing"
  | "cli_untrusted"
  | "login_required"
  | "setup_required"
  | "check_required"
  | "key_missing"
  | "key_choice_required"
  | "pi_config_missing"
  | "pi_config_unsupported"
  | "busy"
  | "unavailable";

type ExecutorStatus = {
  status: Status;
  model?: string;
  credentialId?: string | null;
  credentials?: { id: string; label: string }[];
};

export function ExecutorSettings() {
  const { org, me } = useOrg();
  const { t } = useTranslation();
  const navigate = useNavigate();
  const api = useApi();
  const cache = useQueryClient();
  const local = !org.deletion && isLocalCodexOwner(org.role);
  const nativeModels = !org.deletion && org.role === "owner" && canOpenDesktopModelSettings(me.desktopManaged);
  const dir = useDirectory(org.id);
  const main = dir.agents.find(isMainChannelAgent);
  const codexAgents = local
    ? dir.agents.filter((agent) => agent.personalCodex)
    : [];
  const [creating, setCreating] = useState(false);
  const [task, setTask] = useState<Tool | null>(null);
  const [antigravityLoginRequired, setAntigravityLoginRequired] = useState(false);
  const models = useQuery({
    queryKey: keys.platformKey(org.id),
    queryFn: () => api.agents.platformKeyAvailable(org.id),
    enabled: nativeModels,
    retry: false,
  });
  const codex = usePersonalCodexStatus(local);
  const opencode = useQuery({
    queryKey: ["personal-opencode", org.id, me.user.id, "status"],
    queryFn: () => api.personalOpenCode.status(org.id),
    enabled: local,
    retry: false,
  });
  const base = `/api/app/organizations/${encodeURIComponent(org.id)}`;
  const tools = useQueries({
    queries: TOOLS.map(({ id }) => ({
      queryKey: [...keys.org(org.id), "executor", me.user.id, id],
      queryFn: () => request<ExecutorStatus>(`${base}/${id}/status`),
      enabled: local,
      refetchOnWindowFocus: false,
      retry: false,
    })),
  });
  useEffect(() => {
    if (!nativeModels) return;
    const refreshModels = () => {
      void cache.invalidateQueries({ queryKey: keys.platformKey(org.id) });
      if (local) {
        void cache.invalidateQueries({
          queryKey: [...keys.org(org.id), "executor", me.user.id, "deepseek-harness"],
        });
      }
    };
    window.addEventListener("vortoone:desktop-models-changed", refreshModels);
    return () => window.removeEventListener("vortoone:desktop-models-changed", refreshModels);
  }, [cache, local, me.user.id, nativeModels, org.id]);
  const connect = useMutation({
    meta: { silent: true },
    retry: false,
    mutationFn: (verifyOnly: boolean) =>
      request<{ connected: boolean }>(`${base}/antigravity/connect`, {
        method: "POST",
        json: { verifyOnly },
      }),
    onSuccess: (result) => {
      setAntigravityLoginRequired(!result.connected);
      if (result.connected) return tools[0]?.refetch();
    },
  });
  const chooseDeepSeek = useMutation({
    meta: { silent: true },
    retry: false,
    mutationFn: (credentialId: string) =>
      request(`${base}/deepseek-harness/credential`, { method: "POST", json: { credentialId } }),
    onSuccess: () => tools[1]?.refetch(),
  });
  const detect = () => {
    connect.reset();
    chooseDeepSeek.reset();
    if (nativeModels) void models.refetch();
    if (local) void Promise.all([codex.recheck(), opencode.refetch(), ...tools.map((query) => query.refetch())]);
  };
  const checking =
    (nativeModels && models.isFetching) ||
    (local && (codex.isFetching || opencode.isFetching || tools.some((query) => query.isFetching)));
  const status = (value: ReactNode, fetching: boolean, error: unknown) =>
    fetching
      ? t("common.loading")
      : error
        ? errorText(t, error)
        : (value ?? t("executors.unknown"));
  const codexStatus = codex.data?.status;
  const openCodeStatus = opencode.data?.status;
  const actions = (
    <Button
      icon="refresh"
      variant="ghost"
      loading={checking}
      disabled={checking || connect.isPending || chooseDeepSeek.isPending}
      onClick={detect}
    >
      {t("executors.detectAgain")}
    </Button>
  );
  return (
    <>
      <Card aria-labelledby="executors-title">
        <CardHeader
          id="executors-title"
          icon="computer"
          title={t("executors.title")}
          subtitle={t(local || nativeModels ? "executors.lead" : "executors.desktopRequired")}
          action={local || nativeModels ? actions : undefined}
        />
        {nativeModels && (
          <ConnectionRow name={t("executors.defaultModel")} status={status(
            models.data === undefined ? undefined : t(models.data ? "executors.modelConfigured" : "executors.modelMissing"),
            models.isFetching, models.error,
          )}>
            <Button size="sm" variant="primary" onClick={() => openDesktopModelSetup(models.data !== false)}>
              {t("onboarding.desktopSetup.manageModels")}
            </Button>
          </ConnectionRow>
        )}
        {local && (
          <ConnectionRow name={codex.data?.version ? `Codex CLI ${codex.data.version}` : "Codex"} status={status(
            codexStatus && t(`personalCodex.status.${codexStatus}`), codex.isFetching, codex.error,
          )} detail={codexAgents.map((agent) => (
            <Link key={agent.id} to="/org/$orgId/agents/$agentId"
              params={{ orgId: org.id, agentId: agent.id }} className="ac-link">
              {agent.name}
            </Link>
          ))}>
            {codex.isSuccess && codexStatus === "missing" && <SetupLink href={CODEX_INSTALL} />}
            {codex.isSuccess && codexStatus === "signed_out" && <CommandBlock command="codex login" labelled />}
            {codex.isSuccess && codexStatus === "ready" && (
              <Button size="sm" icon="plus" onClick={() => setCreating(true)}>
                {t("personalCodex.title")}
              </Button>
            )}
          </ConnectionRow>
        )}
        {local && TOOLS.map((tool, index) => {
          const anti = tool.id === "antigravity";
          const query = tools[index];
          if (!query) return null;
          const current = query.data?.status;
          const model = query.data?.model;
          const needsLogin = current === "setup_required" || current === "login_required" ||
            (anti && current === "check_required" && antigravityLoginRequired);
          const credentials = tool.id === "deepseek-harness" ? query.data?.credentials : undefined;
          return (
            <ConnectionRow key={tool.id} name={tool.name} status={status(
              current === "ready" && model ? t("executors.localModel", { model }) :
                current && t(`executors.status.${needsLogin ? "login_required" : current}`), query.isFetching, query.error,
            )}>
              {query.isSuccess && (current === "cli_missing" || current === "cli_untrusted" ||
                current === "pi_config_missing" || current === "pi_config_unsupported") && (
                <SetupLink href={tool.install} />
              )}
              {anti && query.isSuccess && (current === "check_required" || current === "login_required" || current === "setup_required") && (
                <Button size="sm" loading={connect.isPending} disabled={query.isFetching || connect.isPending}
                  onClick={() => connect.mutate(!needsLogin)}>
                  {t(needsLogin ? "executors.connectAntigravity" : "executors.verifyAntigravity")}
                </Button>
              )}
              {tool.id === "deepseek-harness" && nativeModels && query.isSuccess && current === "key_missing" && (
                <Button size="sm" onClick={openDesktopDeepSeekModelSetup}>{t("executors.configureDeepSeek")}</Button>
              )}
              {query.isSuccess && !!credentials?.length && (
                <Select size="sm" aria-label={t("executors.chooseDeepSeekCredential")}
                  placeholder={t("executors.chooseDeepSeekCredential")}
                  value={query.data?.credentialId ?? ""}
                  disabled={query.isFetching || chooseDeepSeek.isPending}
                  onValueChange={(id) => chooseDeepSeek.mutate(id)}
                  options={credentials.map(({ id, label }, index) => ({
                    value: id,
                    label: credentials.some((option) => option.label === label && option.id !== id)
                      ? t("executors.deepSeekCredentialNumbered", { index: index + 1, label })
                      : label,
                  }))}
                />
              )}
              {main && query.isSuccess && current === "ready" && !query.isFetching &&
                (tool.id !== "deepseek-harness" || !chooseDeepSeek.isPending) && (
                <Button size="sm" onClick={() => setTask(tool)}>{t("executors.prepareTask")}</Button>
              )}
            </ConnectionRow>
          );
        })}
        {local && (
          <ConnectionRow name="OpenCode" status={status(
            openCodeStatus === "ready" ? t("executors.openCodeDetected") :
              openCodeStatus && t(`personalOpenCode.status.${openCodeStatus}`),
            opencode.isFetching, opencode.error,
          )}>
            {opencode.isSuccess && openCodeStatus === "missing" && <SetupLink href={OPENCODE_INSTALL} />}
            {opencode.isSuccess && openCodeStatus === "unconfigured" && <SetupLink href={OPENCODE_PROVIDERS} />}
            {opencode.isSuccess && openCodeStatus === "ready" && (
              <Link to="/org/$orgId/codex-sessions" params={{ orgId: org.id }} search={{ backend: "opencode" }}
                className="ac-btn ac-btn--ghost ac-btn--sm">
                {t("personalOpenCode.title")}
              </Link>
            )}
          </ConnectionRow>
        )}
        {local && connect.isError && (
          <Alert tone="danger">{errorText(t, connect.error)}</Alert>
        )}
        {local && chooseDeepSeek.isError && (
          <Alert tone="danger">{errorText(t, chooseDeepSeek.error)}</Alert>
        )}
      </Card>
      <HarnessHubCard />
      {local && creating && (
        <PersonalCodexDialog
          orgId={org.id}
          handles={new Set(dir.agents.map((agent) => agent.handle))}
          preflight={codex}
          onClose={() => setCreating(false)}
          onCreated={(agentId) => {
            setCreating(false);
            void navigate({
              to: "/org/$orgId/dm/agent/$agentId",
              params: { orgId: org.id, agentId },
              search: { agentInbox: true },
            });
          }}
        />
      )}
      {local && task && main && (
        <ExecutorTaskDialog
          tool={task}
          agentId={main.id}
          onClose={() => setTask(null)}
        />
      )}
    </>
  );
}

function ConnectionRow({ name, status, detail, children }: {
  name: string; status: ReactNode; detail?: ReactNode[]; children: ReactNode;
}) {
  return (
    <div className="settings-row ac-actrow">
      <div className="settings-row__text ac-actrow__text">
        <strong>{name}</strong>
        <p className="small muted" role="status">{status}</p>
        {detail?.length ? <div className="row small">{detail}</div> : null}
      </div>
      {children}
    </div>
  );
}

function SetupLink({ href }: { href: string }) {
  const { t } = useTranslation();
  return (
    <a href={href} target="_blank" rel="noreferrer" className="ac-btn ac-btn--ghost ac-btn--sm">
      {t("executors.setupGuide")}
    </a>
  );
}

function ExecutorTaskDialog({
  tool,
  agentId,
  onClose,
}: {
  tool: Tool;
  agentId: string;
  onClose: () => void;
}) {
  const { org } = useOrg();
  const { t } = useTranslation();
  const api = useApi();
  const navigate = useNavigate();
  const [task, setTask] = useState("");
  const attemptIds = useRef(new Map<string, string>());
  const send = useMutation({
    meta: { silent: true },
    retry: false,
    mutationFn: async (input: { body: string; clientId: string }) => {
      const dm = await api.dms.open(org.id, { agentId });
      return api.chat.post(org.id, dm.channelId, input);
    },
    onSuccess: () => {
      void navigate({
        to: "/org/$orgId/dm/agent/$agentId",
        params: { orgId: org.id, agentId },
      });
      onClose();
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const text = task.trim();
    if (!text || send.isPending) return;
    const body = `/${tool.id} ${text}`;
    // A lost response can be retried, but the assistant rejects the same ID with a different body.
    const clientId = attemptIds.current.get(body) ?? newClientId();
    attemptIds.current.set(body, clientId);
    send.mutate({ body, clientId });
  };
  return (
    <Dialog
      open
      title={t("executors.taskTitle", { tool: tool.name })}
      description={t("executors.taskHelp")}
      onOpenChange={(open) => {
        if (!open && !send.isPending) onClose();
      }}
      closeLabel={t("common.close")}
    >
      <form onSubmit={submit}>
        <DialogBody>
          <Field label={t("executors.taskLabel")} id="executor-task">
            <Textarea
              id="executor-task"
              rows={5}
              maxLength={3000}
              value={task}
              disabled={send.isPending}
              onChange={(event) => setTask(event.target.value)}
            />
          </Field>
          {send.isError && (
            <Alert tone="danger">{errorText(t, send.error)}</Alert>
          )}
        </DialogBody>
        <DialogFooter>
          <Button type="button" disabled={send.isPending} onClick={onClose}>
            {t("common.cancel")}
          </Button>
          <Button
            type="submit"
            variant="primary"
            disabled={!task.trim() || send.isPending}
            loading={send.isPending}
          >
            {t("executors.sendToAssistant")}
          </Button>
        </DialogFooter>
      </form>
    </Dialog>
  );
}
