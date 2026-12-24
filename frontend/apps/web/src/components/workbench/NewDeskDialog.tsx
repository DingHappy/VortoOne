import type { WorkbenchDesk, WorkbenchDeskKind, WorkbenchExecutionHost, WorkbenchToolInfo } from "@vortoone/client";
import { Alert, Button, Checkbox, Dialog, DialogBody, DialogFooter, Field, Input, Segmented, Select } from "@vortoone/ui";
import { type FormEvent, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { shortPath, toolStatusKey } from "./tool-meta";
import { useWorkbench } from "./WorkbenchProvider";

export interface NewDeskDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreated: (deskId: string) => void;
  defaultHost?: WorkbenchExecutionHost;
  defaultKind?: WorkbenchDeskKind;
}

type DeskMode = WorkbenchDeskKind | "hosted";

function recentFolders(desks: WorkbenchDesk[], kind: WorkbenchDeskKind) {
  const paths = new Set<string>();
  // Desks arrive newest first. Never suggest session worktrees or auto-created scratch directories.
  for (const desk of desks) {
    if (desk.execution_host !== "local_sidecar" || desk.kind !== kind) continue;
    const path = kind === "code" ? desk.repo_root : desk.working_dir;
    if (!path || /[\\/]desks[\\/]scratch_[\da-f]{12}$/i.test(path)) continue;
    paths.add(path);
    if (paths.size === 3) break;
  }
  return [...paths];
}

function available(tool: WorkbenchToolInfo) {
  return tool.policyAllowed && tool.status === "ready";
}

function codingAgent(tool: WorkbenchToolInfo) {
  return tool.tool_kind === "agent_cli" && tool.tool_id !== "builtin";
}

export function NewDeskDialog(props: NewDeskDialogProps) {
  const { client } = useWorkbench();
  if (!props.open) return null;
  const host = props.defaultHost ?? client.defaultHost;
  const initialMode = !client.localAvailable || host === "server_hosted" ? "hosted" : props.defaultKind ?? "code";
  return <NewDeskForm key={client.localAvailable ? initialMode : "remote"} {...props} initialMode={initialMode} />;
}

function NewDeskForm({ onOpenChange, onCreated, initialMode }: NewDeskDialogProps & { initialMode: DeskMode }) {
  const { t } = useTranslation();
  const { client, desks, toolsByHost, refreshDesks, refreshTools } = useWorkbench();
  const firstInput = useRef<HTMLInputElement>(null);
  const grantId = useId();
  const [mode, setMode] = useState<DeskMode>(initialMode);
  const [title, setTitle] = useState<string | null>(null);
  const [workingDir, setWorkingDir] = useState("");
  const [baseBranch, setBaseBranch] = useState("");
  const [toolId, setToolId] = useState<string | null>(null);
  const [coordinatorId, setCoordinatorId] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [createdId, setCreatedId] = useState<string | null>(null);

  const hosted = mode === "hosted" || !client.localAvailable;
  const code = !hosted && mode === "code";
  const executionHost = hosted ? "server_hosted" : "local_sidecar";
  const path = hosted ? "" : workingDir.trim();
  const inferredName = shortPath(path).slice(0, 120);
  const recent = hosted ? [] : recentFolders(desks, code ? "code" : "general");
  const tools = toolsByHost[executionHost].filter((tool) =>
    hosted ? tool.tool_id === "builtin" : tool.tool_kind === "agent_cli" || tool.tool_kind === "terminal",
  );
  const ready = tools.filter(available);
  const agent = ready.find(codingAgent);
  const builtin = ready.find((tool) => tool.tool_id === "builtin");
  const preferred = hosted ? builtin : agent ?? (code ? undefined : builtin);
  const selected = toolId === null ? preferred : ready.find((tool) => tool.tool_id === toolId);
  const canCoordinate = code && selected && codingAgent(selected);
  const options = [
    { value: "", label: t("workbench.newDesk.noTool") },
    ...[...ready, ...tools.filter((tool) => !available(tool))].map((tool) => ({
      value: tool.tool_id,
      label: tool.tool_id === "builtin" ? t("workbench.newDesk.chatOnly") : tool.name,
      disabled: !available(tool),
      description: available(tool) ? undefined : t(toolStatusKey(tool)),
    })),
  ];

  const toolHint = () => {
    if (hosted && !builtin) {
      const assistant = tools.find((tool) => tool.tool_id === "builtin");
      if (assistant && !assistant.policyAllowed) return t(toolStatusKey(assistant));
      if (assistant) return t("workbench.newDesk.noModel");
    }
    if (!hosted && !selected && !agent) {
      if (tools.some((tool) => tool.status === "shell_disabled")) return t("workbench.newDesk.shellDisabled");
      return t("workbench.newDesk.noAgent");
    }
    if (code && selected && selected.tool_id !== "builtin") return t("workbench.newDesk.isolated");
  };

  const updatePath = (next: string) => {
    setWorkingDir(next);
    setCoordinatorId(null);
    setError(null);
  };
  const switchMode = (next: DeskMode) => {
    if (mode === next) return;
    // A local folder name can itself be private. Do not carry it into a hosted request.
    if (hosted || next === "hosted") setTitle(null);
    setMode(next);
    setToolId(null);
    setCoordinatorId(null);
    setError(null);
  };
  const openDesk = (id: string) => {
    onOpenChange(false);
    onCreated(id);
  };
  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (submitting || createdId) return;
    if (code && !path) {
      setError(t("workbench.newDesk.pathRequired"));
      firstInput.current?.focus();
      return;
    }
    setSubmitting(true);
    setError(null);
    let id: string | undefined;
    try {
      const created = await client.createDesk({
        title: title?.trim() || inferredName || t("workbench.newDesk.namePlaceholder"),
        kind: code ? "code" : "general",
        executionHost,
        ...(!hosted && path ? { workingDir: path } : {}),
        ...(code ? { repoRoot: path, baseBranch: baseBranch.trim() || undefined } : {}),
      });
      id = created.desk.id;
      if (selected) {
        await client.createSession(id, {
          toolId: selected.tool_id,
          createWorktree: code && selected.tool_id !== "builtin",
          coordinator: Boolean(canCoordinate && coordinatorId === selected.tool_id),
          startPty: selected.tool_kind === "terminal",
        });
      }
      await refreshDesks();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      if (id) {
        // The server may have saved the session before the launch failed. Inspect it before trying again.
        setCreatedId(id);
        await refreshDesks();
      }
      return;
    } finally {
      setSubmitting(false);
    }
    openDesk(id);
  };

  return (
    <Dialog
      open
      className="wb-new-desk"
      onOpenChange={(next) => { if (!submitting) onOpenChange(next); }}
      title={t(createdId ? "workbench.newDesk.created" : "workbench.newDesk.title")}
      closeLabel={t("workbench.newDesk.cancel")}
      initialFocus={firstInput}
      width={500}
    >
      {createdId ? (
        <>
          <DialogBody>
            <Alert tone="danger">{error}</Alert>
            <p>{t("workbench.newDesk.sessionFailed")}</p>
          </DialogBody>
          <DialogFooter>
            <Button variant="primary" disabled={submitting} onClick={() => openDesk(createdId)}>
              {t("workbench.newDesk.openDesk")}
            </Button>
          </DialogFooter>
        </>
      ) : (
        <form onSubmit={handleSubmit}>
          <DialogBody>
            {client.localAvailable && (
              <Segmented<DeskMode>
                value={mode}
                onValueChange={switchMode}
                label={t("workbench.newDesk.kindLabel")}
                disabled={submitting}
                block
                options={[
                  { value: "code", label: t("workbench.newDesk.kindCode") },
                  { value: "general", label: t("workbench.newDesk.kindGeneral") },
                  { value: "hosted", label: t("workbench.newDesk.hostHosted") },
                ]}
              />
            )}
            {hosted ? (
              <p>{t("workbench.newDesk.hostHostedHint")}</p>
            ) : (
              <Field
                label={t(code ? "workbench.newDesk.repoLabel" : "workbench.newDesk.dirLabel")}
                example={t(code ? "workbench.newDesk.repoHint" : "workbench.newDesk.dirHint")}
              >
                <Input
                  ref={firstInput}
                  value={workingDir}
                  autoComplete="off"
                  spellCheck={false}
                  disabled={submitting}
                  maxLength={1024}
                  onChange={(e) => updatePath(e.target.value)}
                  placeholder={t("workbench.newDesk.dirPlaceholder")}
                />
                {recent.length > 0 && (
                  <div className="wb-new-desk__recent">
                    <span>{t("workbench.newDesk.recent")}</span>
                    {recent.map((dir) => (
                      <Button
                        key={dir}
                        size="sm"
                        variant="ghost"
                        title={dir}
                        aria-label={dir}
                        disabled={submitting}
                        onClick={() => updatePath(dir)}
                      >
                        <span>{shortPath(dir) || dir}</span>
                      </Button>
                    ))}
                  </div>
                )}
              </Field>
            )}
            <Field label={t("workbench.newDesk.nameLabel")}>
              <Input
                ref={hosted ? firstInput : undefined}
                value={title ?? inferredName}
                maxLength={120}
                disabled={submitting}
                onChange={(e) => setTitle(e.target.value)}
                placeholder={inferredName || t("workbench.newDesk.namePlaceholder")}
              />
            </Field>
            <Field
              label={t("workbench.newDesk.initialToolLabel")}
              labelAside={!(hosted ? builtin : agent) && (
                <Button
                  variant="link"
                  loading={checking}
                  disabled={submitting}
                  onClick={async () => {
                    setChecking(true);
                    try { await refreshTools(); } finally { setChecking(false); }
                  }}
                >
                  {t("workbench.newDesk.refresh")}
                </Button>
              )}
              example={toolHint()}
            >
              <Select
                value={selected?.tool_id ?? ""}
                disabled={submitting}
                onValueChange={(value) => { setToolId(value); setCoordinatorId(null); }}
                options={options}
                aria-label={t("workbench.newDesk.initialToolLabel")}
              />
            </Field>
            {code && (
              <details className="wb-new-desk__more">
                <summary>{t("workbench.newDesk.advanced")}</summary>
                <Field label={t("workbench.newDesk.baseBranchLabel")}>
                  <Input
                    value={baseBranch}
                    disabled={submitting}
                    maxLength={128}
                    onChange={(e) => setBaseBranch(e.target.value)}
                    placeholder={t("workbench.newDesk.baseBranchPlaceholder")}
                  />
                </Field>
                {canCoordinate && (
                  <label htmlFor={grantId}>
                    <Checkbox
                      id={grantId}
                      disabled={submitting}
                      checked={coordinatorId === selected.tool_id}
                      onCheckedChange={(checked) => setCoordinatorId(checked ? selected.tool_id : null)}
                    />
                    <span>{t("workbench.fanout.coordinatorGrant")}</span>
                  </label>
                )}
              </details>
            )}
            {error && <Alert tone="danger">{error}</Alert>}
          </DialogBody>
          <DialogFooter>
            <Button variant="ghost" disabled={submitting} onClick={() => onOpenChange(false)}>
              {t("workbench.newDesk.cancel")}
            </Button>
            <Button type="submit" variant="primary" loading={submitting} disabled={checking}>
              {t("workbench.newDesk.create")}
            </Button>
          </DialogFooter>
        </form>
      )}
    </Dialog>
  );
}
