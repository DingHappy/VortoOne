import { useRegisterProject } from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { Alert, Button, Dialog, DialogBody, DialogFooter, Field, Input } from "@vortoone/ui";
import { useId, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";

export function RegisterProjectDialog({
  orgId,
  onClose,
  onRegistered,
}: {
  orgId: string;
  onClose: () => void;
  onRegistered: (projectName: string) => void;
}) {
  const { t, i18n } = useTranslation();
  const { me } = useOrg();
  const id = useId();
  const [name, setName] = useState("");
  const [repoRoot, setRepoRoot] = useState("");
  const [port, setPort] = useState("");
  const register = useRegisterProject(orgId, me.user.id);
  const canSubmit = !!name.trim() && !!repoRoot.trim() && !register.isPending;

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (!canSubmit) return;
    register.mutate(
      { name: name.trim(), repoRoot: repoRoot.trim(), port: port ? Number(port) : 8080 },
      { onSuccess: ({ project }) => onRegistered(project.name) },
    );
  };

  return (
    <Dialog
      open
      title={t("personalCodex.registration.title")}
      description={t("personalCodex.registration.description")}
      onOpenChange={(open) => {
        if (!open && !register.isPending) onClose();
      }}
      closeLabel={t("common.close")}
    >
      <form style={{ display: "contents" }} onSubmit={onSubmit}>
        <DialogBody>
          <Field label={t("personalCodex.registration.name")} id={`${id}-name`}>
            <Input
              autoFocus
              placeholder="VortoCode"
              value={name}
              maxLength={100}
              disabled={register.isPending}
              onChange={(event) => setName(event.target.value)}
            />
          </Field>
          <Field label={t("personalCodex.registration.root")} id={`${id}-root`}>
            <Input
              placeholder="/Users/you/projects/my-repo"
              value={repoRoot}
              maxLength={1024}
              spellCheck={false}
              autoCapitalize="none"
              disabled={register.isPending}
              onChange={(event) => setRepoRoot(event.target.value)}
            />
          </Field>
          <details>
            <summary className="small muted" style={{ cursor: "pointer" }}>
              {t("personalCodex.registration.advanced")}
            </summary>
            <Field label={t("personalCodex.registration.port")} id={`${id}-port`} style={{ marginTop: "var(--field-gap)" }}>
              <Input
                type="number"
                min={1024}
                max={65535}
                placeholder="8080"
                value={port}
                disabled={register.isPending}
                onChange={(event) => setPort(event.target.value)}
                onInvalid={(event) => {
                  const advanced = event.currentTarget.closest("details");
                  if (advanced) advanced.open = true;
                }}
              />
            </Field>
          </details>
          {register.isError && <Alert tone="danger">{errorText(t, register.error, i18n.language)}</Alert>}
        </DialogBody>
        <DialogFooter>
          <Button type="button" disabled={register.isPending} onClick={onClose}>
            {t("common.cancel")}
          </Button>
          <Button type="submit" variant="primary" disabled={!canSubmit} loading={register.isPending}>
            {t("personalCodex.registration.submit")}
          </Button>
        </DialogFooter>
      </form>
    </Dialog>
  );
}
