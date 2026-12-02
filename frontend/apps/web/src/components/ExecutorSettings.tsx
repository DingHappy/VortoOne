import { createRequester, keys, newClientId } from "@vortoone/client";
import { isMainChannelAgent } from "@vortoone/client/lib/channel-access";
import { errorText } from "@vortoone/client/lib/errors";
import { isLoopback } from "@vortoone/client/lib/server";
import {
  Alert,
  Button,
  Card,
  CardHeader,
  Dialog,
  DialogBody,
  DialogFooter,
  Field,
  Textarea,
} from "@vortoone/ui";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { useState, type FormEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import {
  PersonalCodexDialog,
  usePersonalCodexStatus,
} from "@/components/new-agent/PersonalCodexDialog";
import { useOrg } from "@/components/org-context";
import { useDirectory } from "@/hooks/useDirectory";
import { desktopPlatform } from "@/lib/desktop";
import { NATIVE_MODEL_SETTINGS_PATH } from "@/lib/desktop-metadata";

const request = createRequester();
const TOOLS = [
  { id: "antigravity", name: "Antigravity" },
  { id: "deepseek-harness", name: "DeepSeek Harness" },
] as const;
type Tool = (typeof TOOLS)[number];
type Status =
  | "ready"
  | "cli_missing"
  | "cli_untrusted"
  | "login_required"
  | "key_missing"
  | "busy"
  | "unavailable";

export function ExecutorSettings() {
  const { org, me } = useOrg();
  const { t } = useTranslation();
  const navigate = useNavigate();
  const local =
    org.role === "owner" &&
    !org.deletion &&
    desktopPlatform() === "mac" &&
    isLoopback(window.location.origin);
  const dir = useDirectory(org.id);
  const main = dir.agents.find(isMainChannelAgent);
  const codexAgents = local
    ? dir.agents.filter((agent) => agent.personalCodex)
    : [];
  const [creating, setCreating] = useState(false);
  const [task, setTask] = useState<Tool | null>(null);
  const codex = usePersonalCodexStatus(false);
  const base = `/api/app/organizations/${encodeURIComponent(org.id)}`;
  const antigravity = useQuery({
    queryKey: [...keys.org(org.id), "executor", me.user.id, "antigravity"],
    queryFn: () => request<{ status: Status }>(`${base}/antigravity/status`),
    enabled: false,
    retry: false,
  });
  const deepseek = useQuery({
    queryKey: [...keys.org(org.id), "executor", me.user.id, "deepseek-harness"],
    queryFn: () =>
      request<{ status: Status }>(`${base}/deepseek-harness/status`),
    enabled: false,
    retry: false,
  });
  const connect = useMutation({
    meta: { silent: true },
    retry: false,
    mutationFn: () =>
      request<{ connected: true }>(`${base}/antigravity/connect`, {
        method: "POST",
        json: {},
      }),
    onSuccess: () => antigravity.refetch(),
  });
  const detect = () =>
    void Promise.all([
      codex.refetch(),
      antigravity.refetch(),
      deepseek.refetch(),
    ]);
  const checking =
    codex.isFetching || antigravity.isFetching || deepseek.isFetching;
  const status = (value: ReactNode, fetching: boolean, failed: boolean) =>
    fetching
      ? t("common.loading")
      : failed
        ? t("executors.status.unavailable")
        : (value ?? t("executors.unknown"));
  const codexStatus = codex.data?.status;
  const actions = (
    <Button
      icon="refresh"
      variant="primary"
      loading={checking}
      disabled={checking || connect.isPending}
      onClick={detect}
    >
      {t(
        codex.isFetched || antigravity.isFetched || deepseek.isFetched
          ? "executors.detectAgain"
          : "executors.detect",
      )}
    </Button>
  );
  return (
    <>
      <Card aria-labelledby="executors-title">
        <CardHeader
          id="executors-title"
          icon="computer"
          title={t("executors.title")}
          subtitle={t(local ? "executors.lead" : "executors.desktopRequired")}
          action={local ? actions : undefined}
        />
        <div className="settings-row ac-actrow">
          <div className="settings-row__text ac-actrow__text">
            <strong>Codex</strong>
            {local && (
              <p className="small muted" role="status">
                {status(
                  codexStatus && t(`personalCodex.status.${codexStatus}`),
                  codex.isFetching,
                  codex.isError,
                )}
              </p>
            )}
            {local && (
              <p className="small">
                {t("executors.localMac")} ·{" "}
                {codexAgents.length === 0
                  ? t("executors.noCodexAgents")
                  : codexAgents.map((agent, index) => (
                      <span key={agent.id}>
                        {index > 0 ? ", " : ""}
                        <Link
                          to="/org/$orgId/agents/$agentId"
                          params={{ orgId: org.id, agentId: agent.id }}
                        >
                          {agent.name}
                        </Link>
                      </span>
                    ))}
              </p>
            )}
          </div>
          {local && codex.isSuccess && codexStatus === "ready" && (
            <Button size="sm" icon="plus" onClick={() => setCreating(true)}>
              {t("personalCodex.title")}
            </Button>
          )}
        </div>
        {TOOLS.map((tool) => {
          const anti = tool.id === "antigravity";
          const query = anti ? antigravity : deepseek;
          const current = query.data?.status;
          return (
            <div key={tool.id} className="settings-row ac-actrow">
              <div className="settings-row__text ac-actrow__text">
                <strong>{tool.name}</strong>
                {local && (
                  <p className="small muted" role="status">
                    {status(
                      current && t(`executors.status.${current}`),
                      query.isFetching,
                      query.isError,
                    )}
                  </p>
                )}
                {local && (
                  <p className="small">
                    {t("executors.localMac")} ·{" "}
                    {t("executors.once", { name: main?.name ?? "VortoOne" })}
                  </p>
                )}
              </div>
              {local && (
                <div className="row">
                  {anti &&
                    (current === "login_required" || !query.isFetched) && (
                      <Button
                        size="sm"
                        loading={connect.isPending}
                        disabled={checking || connect.isPending}
                        onClick={() => connect.mutate()}
                      >
                        {t("executors.connectAntigravity")}
                      </Button>
                    )}
                  {!anti && current === "key_missing" && (
                    <Button
                      size="sm"
                      onClick={() =>
                        window.location.assign(NATIVE_MODEL_SETTINGS_PATH)
                      }
                    >
                      {t("onboarding.desktopSetup.manageModels")}
                    </Button>
                  )}
                  {main &&
                    query.isSuccess &&
                    current === "ready" &&
                    !query.isFetching && (
                      <Button size="sm" onClick={() => setTask(tool)}>
                        {t("executors.prepareTask")}
                      </Button>
                    )}
                </div>
              )}
            </div>
          );
        })}
        {local && connect.isError && (
          <Alert tone="danger">{errorText(t, connect.error)}</Alert>
        )}
      </Card>
      {local && creating && (
        <PersonalCodexDialog
          orgId={org.id}
          handles={new Set(dir.agents.map((agent) => agent.handle))}
          preflight={codex}
          onClose={() => setCreating(false)}
          onCreated={(agentId) => {
            setCreating(false);
            void navigate({
              to: "/org/$orgId/agents/$agentId",
              params: { orgId: org.id, agentId },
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
  const [clientId] = useState(newClientId);
  const send = useMutation({
    meta: { silent: true },
    retry: false,
    mutationFn: async (text: string) => {
      const dm = await api.dms.open(org.id, { agentId });
      return api.chat.post(org.id, dm.channelId, {
        body: `/${tool.id} ${text}`,
        clientId,
      });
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
    if (task.trim() && !send.isPending) send.mutate(task.trim());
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
