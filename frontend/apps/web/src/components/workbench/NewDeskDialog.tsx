import type { WorkbenchDeskKind, WorkbenchExecutionHost } from "@vortoone/client";
import { Alert, Button, Checkbox, Dialog, DialogBody, DialogFooter, Field, Input, Segmented, Select } from "@vortoone/ui";
import { type FormEvent, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useWorkbench } from "./WorkbenchProvider";

export interface NewDeskDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreated: (deskId: string) => void;
  defaultHost?: WorkbenchExecutionHost;
}

export function NewDeskDialog({
  open,
  onOpenChange,
  onCreated,
  defaultHost,
}: NewDeskDialogProps) {
  const { t } = useTranslation();
  const { client, toolsByHost, refreshDesks } = useWorkbench();

  const [title, setTitle] = useState("");
  const [selectedHost, setSelectedHost] = useState<WorkbenchExecutionHost>(defaultHost ?? client.defaultHost);
  const executionHost = client.localAvailable ? selectedHost : "server_hosted";
  const tools = toolsByHost[executionHost];
  const [kind, setKind] = useState<WorkbenchDeskKind>("code");
  const [workingDir, setWorkingDir] = useState("");
  const [baseBranch, setBaseBranch] = useState("");
  const [initialToolId, setInitialToolId] = useState<string>("terminal");
  const [coordinator, setCoordinator] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const isHosted = executionHost === "server_hosted";

  const toolOptions = useMemo(
    () =>
      tools.map((tool) => ({
        value: tool.tool_id,
        label: tool.name,
        disabled: !tool.policyAllowed,
        description: !tool.policyAllowed ? tool.policyReason : tool.status,
      })),
    [tools],
  );

  const defaultTool = useMemo(() => {
    if (isHosted) return "builtin";
    const preferred = tools.find((x) => x.policyAllowed && x.status === "ready" && x.tool_kind === "agent_cli");
    return preferred?.tool_id ?? tools.find((x) => x.policyAllowed)?.tool_id ?? "terminal";
  }, [tools, isHosted]);

  const effectiveTool = toolOptions.some((x) => x.value === initialToolId && !x.disabled)
    ? initialToolId
    : defaultTool;
  const canCoordinate = client.localAvailable && !isHosted && kind === "code" && effectiveTool !== "builtin" &&
    tools.some((tool) => tool.tool_id === effectiveTool && tool.tool_kind === "agent_cli" && tool.policyAllowed);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    const cleanTitle = title.trim();
    if (!cleanTitle) {
      setError(t("workbench.newDesk.nameRequired"));
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const effectiveKind: WorkbenchDeskKind = isHosted ? "general" : kind;
      const created = await client.createDesk({
        title: cleanTitle,
        kind: effectiveKind,
        executionHost,
        workingDir: isHosted ? undefined : workingDir.trim(),
        repoRoot: !isHosted && effectiveKind === "code" ? workingDir.trim() : undefined,
        baseBranch: !isHosted && effectiveKind === "code" ? baseBranch.trim() : undefined,
      });
      if (effectiveTool) {
        try {
          await client.createSession(created.desk.id, {
            toolId: effectiveTool,
            createWorktree: canCoordinate && coordinator,
            coordinator: canCoordinate && coordinator,
            startPty: false,
          });
        } catch {
          // Desk still opens even if initial tool launch fails.
        }
      }
      await refreshDesks();
      setTitle("");
      setWorkingDir("");
      setBaseBranch("");
      setCoordinator(false);
      onOpenChange(false);
      onCreated(created.desk.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => { setCoordinator(false); onOpenChange(next); }}
      title={t("workbench.newDesk.title")}
      description={client.localAvailable ? t("workbench.newDesk.description") : t("workbench.host.hostedOnly")}
      closeLabel={t("workbench.newDesk.cancel")}
      width={520}
    >
      <form onSubmit={handleSubmit}>
        <DialogBody>
          {error && <Alert tone="danger">{error}</Alert>}

          <Field label={t("workbench.newDesk.nameLabel")}>
            <Input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder={t("workbench.newDesk.namePlaceholder")}
              autoFocus
            />
          </Field>

          {client.localAvailable && (
            <Field label={t("workbench.newDesk.hostLabel")}>
              <Segmented<WorkbenchExecutionHost>
                value={executionHost}
                onValueChange={(value) => { setCoordinator(false); setSelectedHost(value); }}
                label={t("workbench.newDesk.hostLabel")}
                size="sm"
                block
                options={[
                  { value: "local_sidecar", label: t("workbench.newDesk.hostLocal") },
                  { value: "server_hosted", label: t("workbench.newDesk.hostHosted") },
                ]}
              />
            </Field>
          )}

          {isHosted ? (
            <Alert tone="neutral">{t("workbench.newDesk.hostHostedHint")}</Alert>
          ) : (
            <>
              <Field label={t("workbench.newDesk.kindLabel")}>
                <Segmented<WorkbenchDeskKind>
                  value={kind}
                  onValueChange={(value) => { setCoordinator(false); setKind(value); }}
                  label={t("workbench.newDesk.kindLabel")}
                  size="sm"
                  block
                  options={[
                    { value: "code", label: t("workbench.newDesk.kindCode") },
                    { value: "general", label: t("workbench.newDesk.kindGeneral") },
                  ]}
                />
              </Field>

              <Field label={t("workbench.newDesk.dirLabel")}>
                <Input
                  value={workingDir}
                  onChange={(e) => setWorkingDir(e.target.value)}
                  placeholder={t("workbench.newDesk.dirPlaceholder")}
                />
              </Field>

              {kind === "code" && (
                <Field label={t("workbench.newDesk.baseBranchLabel")}>
                  <Input
                    value={baseBranch}
                    onChange={(e) => setBaseBranch(e.target.value)}
                    placeholder={t("workbench.newDesk.baseBranchPlaceholder")}
                  />
                </Field>
              )}
            </>
          )}

          {toolOptions.length > 0 && (
            <Field label={t("workbench.newDesk.initialToolLabel")}>
              <Select
                value={effectiveTool}
                onValueChange={(value) => { setCoordinator(false); setInitialToolId(value); }}
                options={toolOptions}
                aria-label={t("workbench.newDesk.initialToolLabel")}
              />
            </Field>
          )}
          {canCoordinate && (
            <label className="wb-tool-picker__option" htmlFor="wb-initial-coordinator">
              <Checkbox id="wb-initial-coordinator" checked={coordinator} onCheckedChange={setCoordinator} />
              <span>{t("workbench.fanout.coordinatorGrant")}</span>
            </label>
          )}
        </DialogBody>
        <DialogFooter>
          <Button type="button" variant="ghost" onClick={() => { setCoordinator(false); onOpenChange(false); }}>
            {t("workbench.newDesk.cancel")}
          </Button>
          <Button type="submit" disabled={submitting}>
            {submitting ? t("workbench.newDesk.creating") : t("workbench.newDesk.create")}
          </Button>
        </DialogFooter>
      </form>
    </Dialog>
  );
}
