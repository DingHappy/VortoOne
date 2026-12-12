import { useMutation } from "@tanstack/react-query";
import { errorText } from "@vortoone/client/lib/errors";
import { Button, Dialog, DialogBody, DialogFooter, Field, Input } from "@vortoone/ui";
import { type ReactNode, useId, useState } from "react";
import { useTranslation } from "react-i18next";

export function SessionTitleDialog<Row>({ currentTitle, extra, save, onClose, onSave }: {
  currentTitle?: string | null;
  extra?: ReactNode;
  save: (title: string) => Promise<Row>;
  onClose: () => void;
  onSave: (row: Row) => Promise<void> | void;
}) {
  const { t } = useTranslation();
  const id = useId();
  const [title, setTitle] = useState(currentTitle ?? "");
  const rename = currentTitle !== undefined;
  const mutation = useMutation({ mutationFn: save, meta: { silent: true }, onSuccess: onSave });
  const value = title.trim();
  const ready = Boolean(value) && value !== currentTitle && !mutation.isPending;
  return (
    <Dialog open title={t(rename ? "personalCodex.sessions.rename" : "personalCodex.sessions.new")}
      closeLabel={t("common.close")} onOpenChange={(open) => { if (!open && !mutation.isPending) onClose(); }}>
      <form onSubmit={(event) => { event.preventDefault(); if (ready) mutation.mutate(value); }}>
        <DialogBody>
          <Field id={id} label={t("personalCodex.sessions.name")}>
            <Input id={id} autoFocus maxLength={80} value={title} onChange={(event) => setTitle(event.target.value)}
              disabled={mutation.isPending} />
          </Field>
          {extra}
          {mutation.isError && <p role="alert" className="ac-field__error">{errorText(t, mutation.error)}</p>}
        </DialogBody>
        <DialogFooter>
          <Button disabled={mutation.isPending} onClick={onClose}>{t("common.cancel")}</Button>
          <Button variant="primary" type="submit" disabled={!ready} loading={mutation.isPending}>
            {t(rename ? "common.save" : "personalCodex.sessions.create")}
          </Button>
        </DialogFooter>
      </form>
    </Dialog>
  );
}
