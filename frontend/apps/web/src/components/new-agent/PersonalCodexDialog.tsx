import { type Agent, keys, type PersonalCodexAgentInput, type PersonalCodexModelChoice, type PersonalCodexStatus } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { PERSONAL_CODEX_ATTACHMENT_LIMIT, PERSONAL_CODEX_ATTACHMENT_MB } from "@vortoone/client/lib/files";
import { formatFullDate, formatPercent } from "@vortoone/client/lib/format";
import { AGENT_HANDLE, freeHandle, handleForName } from "@vortoone/client/lib/new-agent";
import { isLoopback } from "@vortoone/client/lib/server";
import { BrainIcon, Button, Dialog, DialogBody, DialogFooter, Field, Icon, Input, Select, SettingNote } from "@vortoone/ui";
import { useMutation, useQuery, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { useEffect, useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { useApi } from "@/api/context";
import { useOrg } from "@/components/org-context";
import { desktopPlatform } from "@/lib/desktop";
import "./personal-codex.css";

export function usePersonalCodexStatus(enabled = true) {
  const { org, me } = useOrg();
  const api = useApi();
  return useQuery({
    queryKey: [...keys.org(org.id), "personal-codex-agent", me.user.id],
    queryFn: () => api.agents.personalCodexStatus(org.id),
    enabled: enabled && org.role === "owner",
    retry: false,
  });
}

function StatusNote({ preflight }: { preflight: UseQueryResult<PersonalCodexStatus> }) {
  const { t } = useTranslation();
  const status = preflight.data?.status;
  if (preflight.isError) {
    return <SettingNote icon="alert" live>{errorText(t, preflight.error)}</SettingNote>;
  }
  if (!status) return <SettingNote icon="waiting" live>{t("common.loading")}</SettingNote>;
  return (
    <SettingNote icon={status === "ready" ? "check" : "alert"} live>
      {t(`personalCodex.status.${status}`)}
    </SettingNote>
  );
}

export function PersonalCodexConnectionDialog({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const qc = useQueryClient();
  const preflight = usePersonalCodexStatus();
  const ready = preflight.isSuccess && preflight.data.status === "ready";
  useEffect(() => {
    if (ready) void qc.invalidateQueries({ queryKey: keys.aiStatus(org.id) });
  }, [ready, org.id, qc]);
  if (org.role !== "owner") return null;
  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={t("personalCodex.check")}
      description={t("personalCodex.description")}
      closeLabel={t("common.close")}
    >
      <DialogBody>
        <StatusNote preflight={preflight} />
      </DialogBody>
      <DialogFooter>
        <Button onClick={onClose}>{t("common.close")}</Button>
        {!ready && (
          <Button onClick={() => void preflight.refetch()} disabled={preflight.isFetching} loading={preflight.isFetching}>
            {t("common.retry")}
          </Button>
        )}
      </DialogFooter>
    </Dialog>
  );
}

function durationLabel(locale: string, minutes: number) {
  const unit = minutes % 1440 === 0 ? "day" : minutes % 60 === 0 ? "hour" : "minute";
  const divisor = { day: 1440, hour: 60, minute: 1 }[unit];
  return new Intl.NumberFormat(locale, { style: "unit", unit, unitDisplay: "long" }).format(minutes / divisor);
}

type QuotaPlacement = "dialog" | "home" | "sidebar";

export function PersonalCodexQuota({ agentId, placement }: { agentId: string; placement: QuotaPlacement }) {
  const { org } = useOrg();
  if (org.role !== "owner" || desktopPlatform() !== "mac" || !isLoopback(window.location.origin)) return null;
  return <PersonalCodexUsageSection agentId={agentId} placement={placement} />;
}

function PersonalCodexUsageSection({ agentId, placement }: { agentId: string; placement: QuotaPlacement }) {
  const { t, i18n } = useTranslation();
  const { org, me } = useOrg();
  const api = useApi();
  const titleId = useId();
  const usage = useQuery({
    queryKey: [...keys.org(org.id), "personal-codex-agent", me.user.id, agentId, "usage"],
    queryFn: () => api.agents.personalCodexUsage(org.id, agentId),
    staleTime: 30_000,
    gcTime: 120_000,
    retry: false,
    refetchOnWindowFocus: placement !== "dialog",
  });
  const windows = usage.isSuccess ? usage.data.windows ?? [] : [];
  const refresh = t("personalCodex.usage.refresh");
  const Heading = placement === "home" ? "h2" : "h3";
  return (
    <section className={`personal-codex-usage personal-codex-usage--${placement}`} aria-labelledby={titleId}>
      <div className="personal-codex-usage__heading">
        <Heading className="personal-codex-usage__title" id={titleId}>{t("personalCodex.usage.title")}</Heading>
        <Button
          size="sm"
          variant="ghost"
          iconOnly
          icon="refresh"
          aria-label={refresh}
          title={refresh}
          loading={usage.isFetching}
          onClick={() => void usage.refetch()}
        />
      </div>
      {usage.isPending ? (
        <p className="small muted" role="status">{t("common.loading")}</p>
      ) : usage.isError || windows.length === 0 ? (
        <p className="small muted" role="status">{t("personalCodex.usage.unavailable")}</p>
      ) : (
        <ul className="personal-codex-usage__windows" role="list">
          {windows.map(({ durationMinutes, remainingPercent, resetsAt }, index) => {
            const date = resetsAt === null ? null : new Date(resetsAt * 1000);
            const reset = date && Number.isFinite(date.getTime()) ? date.toISOString() : null;
            return (
              <li className="personal-codex-usage__window" key={`${durationMinutes}:${index}`}>
                <span>{durationMinutes === null ? t("personalCodex.usage.window") :
                  t("personalCodex.usage.duration", { duration: durationLabel(i18n.language, durationMinutes) })}</span>
                <strong>{t("personalCodex.usage.remaining", { percent: formatPercent(i18n.language, remainingPercent) })}</strong>
                {reset && (
                  <time className="small muted" dateTime={reset}>
                    {t("personalCodex.usage.reset", { when: formatFullDate(i18n.language, reset) })}
                  </time>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

/** Personal Codex takes its model options from the local Codex account. */
export function PersonalCodexModelDialog({ agentId, onClose }: { agentId: string; onClose: () => void }) {
  const { t, i18n } = useTranslation();
  const { org, me } = useOrg();
  const api = useApi();
  const qc = useQueryClient();
  const localOwner = org.role === "owner" && desktopPlatform() === "mac" && isLoopback(window.location.origin);
  const preflight = usePersonalCodexStatus(localOwner);
  const ready = preflight.isSuccess && preflight.data.status === "ready";
  const queryKey = [...keys.org(org.id), "personal-codex-agent", me.user.id, agentId, "model"] as const;
  const catalog = useQuery({
    queryKey,
    queryFn: () => api.agents.personalCodexModel(org.id, agentId),
    enabled: localOwner && ready,
    gcTime: 0,
    retry: false,
  });
  const [picked, setPicked] = useState<PersonalCodexModelChoice>();
  const savedModel = catalog.data?.model ?? "";
  const savedEffort = catalog.data?.effort ?? "";
  const model = picked?.model ?? savedModel;
  const models = catalog.data?.models ?? [];
  const selectedModel = models.find(({ id }) => id === model);
  const efforts = model ? selectedModel?.efforts ?? [] : [];
  const pickedEffort = picked?.effort ?? savedEffort;
  const effort = efforts.includes(pickedEffort) ? pickedEffort : "";
  const modelOptions = [
    { value: "", label: t("personalCodex.model.default") },
    ...models.map(({ id, label }) => ({ value: id, label })),
  ];
  if (savedModel && !models.some(({ id }) => id === savedModel)) {
    modelOptions.push({ value: savedModel, label: t("personalCodex.model.unlisted", { model: savedModel }) });
  }
  const effortLabel = (level: string) => t(`personalCodex.effort.level.${level}`, { defaultValue: level });
  const effortOptions = [
    { value: "", label: t("personalCodex.effort.default") },
    ...efforts.map((level) => ({ value: level, label: effortLabel(level) })),
  ];
  const changeModel = (nextModel: string) => {
    const nextEfforts = models.find(({ id }) => id === nextModel)?.efforts;
    setPicked({ model: nextModel, effort: nextModel && nextEfforts?.includes(effort) ? effort : "" });
  };
  const defaultEffort = selectedModel?.defaultEffort;
  const effortHint = !model ? t("personalCodex.effort.selectModel") :
    defaultEffort && efforts.includes(defaultEffort)
      ? t("personalCodex.effort.modelDefault", { effort: effortLabel(defaultEffort) })
      : undefined;
  const save = useMutation({
    mutationFn: (choice: PersonalCodexModelChoice) => api.agents.setPersonalCodexModel(org.id, agentId, choice),
    meta: { silent: true },
    retry: false,
    onSuccess: (updated) => {
      qc.setQueryData(queryKey, updated);
      for (const queryKey of [keys.agents(org.id), keys.agentBrain(org.id, agentId)]) {
        void qc.invalidateQueries({ queryKey });
      }
      onClose();
    },
  });
  const canSave = localOwner && ready && catalog.isSuccess && (model !== savedModel || effort !== savedEffort) &&
    (model === "" || Boolean(selectedModel)) && !save.isPending;
  const close = () => { if (!save.isPending) onClose(); };

  if (!localOwner) return <PersonalCodexConnectionDialog onClose={onClose} />;
  return (
    <Dialog
      open
      onOpenChange={(open) => { if (!open) close(); }}
      title={t("personalCodex.model.title")}
      closeLabel={t("common.close")}
      unsaved={save.isPending || canSave}
      width={450}
    >
      <DialogBody>
        <StatusNote preflight={preflight} />
        {ready && catalog.isPending && <p role="status">{t("common.loading")}</p>}
        {ready && catalog.isError && (
          <SettingNote icon="alert" live>{errorText(t, catalog.error, i18n.language)}</SettingNote>
        )}
        {ready && catalog.isSuccess && (
          <>
            <Field label={t("personalCodex.model.label")} example={t("personalCodex.model.nextTurn")}>
              <Select value={model} options={modelOptions} onValueChange={changeModel} disabled={save.isPending} />
            </Field>
            <Field label={t("personalCodex.effort.label")} example={effortHint}>
              <Select
                value={effort}
                options={effortOptions}
                onValueChange={(effort) => setPicked({ model, effort })}
                disabled={save.isPending || efforts.length === 0}
              />
            </Field>
          </>
        )}
        {ready && (
          <>
            <SettingNote icon="info" quiet>
              {t("personalCodex.attachments.scope", {
                count: PERSONAL_CODEX_ATTACHMENT_LIMIT,
                max: PERSONAL_CODEX_ATTACHMENT_MB,
              })}
            </SettingNote>
            <PersonalCodexQuota agentId={agentId} placement="dialog" />
          </>
        )}
        {save.isError && <p role="alert" className="ac-field__error">{errorText(t, save.error, i18n.language)}</p>}
      </DialogBody>
      <DialogFooter>
        <Button onClick={close} disabled={save.isPending}>{t("common.close")}</Button>
        {preflight.isError || (preflight.isSuccess && !ready) ? (
          <Button loading={preflight.isFetching} onClick={() => void preflight.refetch()}>{t("common.retry")}</Button>
        ) : catalog.isError ? (
          <Button loading={catalog.isFetching} onClick={() => void catalog.refetch()}>{t("common.retry")}</Button>
        ) : ready && catalog.isSuccess ? (
          <Button variant="primary" disabled={!canSave} loading={save.isPending} onClick={() => save.mutate({ model, effort })}>
            {t("common.save")}
          </Button>
        ) : null}
      </DialogFooter>
    </Dialog>
  );
}

export function PersonalCodexModelButton({ agent }: { agent: Agent }) {
  const { org } = useOrg();
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const title = t("personalCodex.model.title");
  if (org.role !== "owner" || desktopPlatform() !== "mac" || !isLoopback(window.location.origin)) return null;
  return (
    <>
      <button
        type="button"
        className="mp-trigger channel__brain personal-codex-model-trigger"
        data-size="sm"
        aria-label={title}
        aria-haspopup="dialog"
        aria-expanded={open}
        title={title}
        onClick={() => setOpen(true)}
      >
        <BrainIcon kind="codex" size={14} />
        <span className="mp-label__text">{agent.brain?.model || title}</span>
        <Icon name="chevronDown" size={14} className="mp-trigger__chevron" />
      </button>
      {open && <PersonalCodexModelDialog agentId={agent.id} onClose={() => setOpen(false)} />}
    </>
  );
}

export function PersonalCodexDialog({
  orgId,
  handles,
  preflight,
  onClose,
  onCreated,
}: {
  orgId: string;
  handles: Set<string>;
  preflight: UseQueryResult<PersonalCodexStatus>;
  onClose: () => void;
  onCreated: (agentId: string) => void;
}) {
  const { t } = useTranslation();
  const api = useApi();
  const qc = useQueryClient();
  const id = useId();
  const [name, setName] = useState("Codex");
  const [project, setProject] = useState("");
  const proposed = handleForName(name);
  const base = AGENT_HANDLE.test(proposed) ? proposed : "codex";
  const handle = handles.has(base) ? freeHandle(base, handles) : base;
  const create = useMutation({
    meta: { silent: true },
    mutationFn: (input: PersonalCodexAgentInput) => api.agents.createPersonalCodex(orgId, input),
    onSuccess: (agent) => {
      qc.setQueryData<Agent[]>(keys.agents(orgId), (current) =>
        current && !current.some((row) => row.id === agent.id) ? [...current, agent] : current,
      );
      for (const queryKey of [keys.agents(orgId), keys.aiStatus(orgId), keys.overview(orgId), keys.team(orgId)]) {
        void qc.invalidateQueries({ queryKey });
      }
      onCreated(agent.id);
    },
  });
  const status = preflight.data?.status;
  const projects = preflight.data?.projects ?? [];
  const ready = preflight.isSuccess && status === "ready";
  const validProject = !project || projects.includes(project);
  const canSubmit = ready && !!name.trim() && validProject && !preflight.isFetching && !create.isPending;

  return (
    <Dialog
      open
      onOpenChange={(open) => !open && !create.isPending && onClose()}
      title={t("personalCodex.title")}
      description={t("personalCodex.description")}
      closeLabel={t("common.close")}
    >
      <form
        style={{ display: "contents" }}
        onSubmit={(event) => {
          event.preventDefault();
          if (canSubmit) create.mutate({ name: name.trim(), handle, ...(project ? { project } : {}) });
        }}
      >
        <DialogBody>
          <StatusNote preflight={preflight} />
          {ready && (
            <>
              <Field id={`${id}-name`} label={t("newAgentCard.name")} example={t("newAgentCard.handle", { handle })}>
                <Input
                  value={name}
                  maxLength={80}
                  disabled={create.isPending}
                  onChange={(event) => setName(event.target.value)}
                  autoFocus
                />
              </Field>
              <Field
                id={`${id}-project`}
                label={t("personalCodex.project")}
                error={validProject ? undefined : t("personalCodex.projectUnavailable")}
              >
                <Select
                  value={validProject ? project : undefined}
                  onValueChange={setProject}
                  disabled={create.isPending || (projects.length === 0 && validProject)}
                  options={[
                    { value: "", label: t("personalCodex.chatOnly") },
                    ...projects.map((value) => ({ value, label: value })),
                  ]}
                />
              </Field>
            </>
          )}
          {create.isError && <p role="alert" className="ac-field__error">{errorText(t, create.error)}</p>}
        </DialogBody>
        <DialogFooter>
          <Button onClick={onClose} disabled={create.isPending}>{t("common.cancel")}</Button>
          {ready ? (
            <Button type="submit" variant="primary" disabled={!canSubmit} loading={create.isPending}>
              {t("personalCodex.create")}
            </Button>
          ) : (
            <Button onClick={() => void preflight.refetch()} disabled={preflight.isFetching} loading={preflight.isFetching}>
              {t("common.retry")}
            </Button>
          )}
        </DialogFooter>
      </form>
    </Dialog>
  );
}
