import { Button, Dialog, DialogBody, DialogFooter, Field, Input, SettingNote } from "@vortoone/ui";
import { useId } from "react";
import { useTranslation } from "react-i18next";
import { OpenPrefsButton, useLocalServerHere } from "@/components/ThisMac";

export function LocalInviteNotice({ id, withTitle = true }: { id?: string; withTitle?: boolean }) {
  const { t } = useTranslation();
  const here = useLocalServerHere();
  return (
    <div id={id}>
      <SettingNote
        icon="alert"
        live
        action={here && <OpenPrefsButton tab="servers">{t("machines.thisMac.openServers")}</OpenPrefsButton>}
      >
        {withTitle && (
          <>
            <strong>{t("invites.localLink.title")}</strong>{" "}
          </>
        )}
        {t(here ? "invites.localLink.desktop" : "invites.localLink.server")}
      </SettingNote>
    </div>
  );
}

export function InviteCopyDialog({
  url,
  local,
  copied,
  onCopy,
  onClose,
}: {
  url: string;
  local: boolean;
  copied: boolean;
  onCopy: () => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const inputId = useId();
  const copyLabel = local ? "invites.localLink.copy" : "members.copyLink";
  const copiedLabel = local ? "invites.localLink.copied" : "common.copied";
  return (
    <Dialog
      open
      onOpenChange={(next) => !next && onClose()}
      title={t(local ? "invites.localLink.title" : "members.link.title")}
      closeLabel={t("common.close")}
      width={480}
    >
      <DialogBody>
        {local ? <LocalInviteNotice withTitle={false} /> : <p>{t("members.invitations.copyManually")}</p>}
        <Field label={t("invites.link")} id={inputId}>
          <Input id={inputId} readOnly value={url} onFocus={(event) => event.currentTarget.select()} />
        </Field>
      </DialogBody>
      <DialogFooter>
        <Button onClick={onClose}>{t("common.close")}</Button>
        <Button icon={copied ? "check" : "copy"} onClick={onCopy}>
          {t(copied ? copiedLabel : copyLabel)}
        </Button>
      </DialogFooter>
    </Dialog>
  );
}
