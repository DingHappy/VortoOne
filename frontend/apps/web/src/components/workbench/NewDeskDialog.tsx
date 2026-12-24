import type { WorkbenchDeskKind } from "@vortoone/client";
import { Alert, Button, Dialog, DialogBody, DialogFooter, Field, Input, Segmented, Select } from "@vortoone/ui";
import { type FormEvent, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useWorkbench } from "./WorkbenchProvider";

export interface NewDeskDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreated: (deskId: string) => void;
}

export function NewDeskDialog({ open, onOpenChange, onCreated }: NewDeskDialogProps) {
  const { t } = useTranslation();
  const { client, tools, refreshDesks } = useWorkbench();

  const [title, setTitle] = useState("");
  const [kind, setKind] = useState<WorkbenchDeskKind>("code");
  const [workingDir, setWorkingDir] = useState("");
  const [baseBranch, setBaseBranch] = useState("");
  const [initialToolId, setInitialToolId] = useState<string>("terminal");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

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
    const preferred = tools.find((x) => x.policyAllowed && x.status === "ready" && x.tool_kind === "agent_cli");
    return preferred?.tool_id ?? tools.find((x) => x.policyAllowed)?.tool_id ?? "terminal";
  }, [tools]);

  const effectiveTool = tools.some((x) => x.tool_id === initialToolId && x.policyAllowed)
    ? initialToolId
    : defaultTool;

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
      const created = await client.createDesk({
        title: cleanTitle,
        kind,
        workingDir: workingDir.trim(),
        repoRoot: kind === "code" ? workingDir.trim() : "",
        baseBranch: baseBranch.trim(),
      });
      if (effectiveTool) {
        try {
          await client.createSession(created.desk.id, {
            toolId: effectiveTool,
            createWorktree: false,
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
      onOpenChange={onOpenChange}
      title={t("workbench.newDesk.title")}
      description={t("workbench.newDesk.description")}
      closeLabel={t("workbench.newDesk.cancel")}
      width={500}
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

          <Field label={t("workbench.newDesk.kindLabel")}>
            <Segmented<WorkbenchDeskKind>
              value={kind}
              onValueChange={setKind}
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

          {toolOptions.length > 0 && (
            <Field label={t("workbench.newDesk.initialToolLabel")}>
              <Select
                value={effectiveTool}
                onValueChange={setInitialToolId}
                options={toolOptions}
                aria-label={t("workbench.newDesk.initialToolLabel")}
              />
            </Field>
          )}
        </DialogBody>
        <DialogFooter>
          <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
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
