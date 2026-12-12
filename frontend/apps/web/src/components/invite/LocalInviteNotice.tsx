import { inviteLinkDestination } from "@vortoone/client/lib/invite-start";
import { Button, Dialog, DialogBody, DialogFooter, Field, Input, SettingNote } from "@vortoone/ui";
import { useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { OpenPrefsButton, useLocalServerHere } from "@/components/ThisMac";

export function LocalInviteNotice({ id, withTitle = true }: { id?: string; withTitle?: boolean }) {
  const { t, i18n } = useTranslation();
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
        {here
          ? (i18n.language.startsWith("zh")
            ? "请先在「团队 → 邀请成员」填写对方能访问的直连地址，再回来生成链接。也可以另发官方中继邀请，但不会保留原有的定向限制。"
            : "Set a reachable direct address in Team → Invite members, then return here. A separate relay invitation will not preserve existing restrictions.")
          : t("invites.localLink.server")}
      </SettingNote>
    </div>
  );
}

/** A local address preserves the original invitation's scope, but cannot be sent to another device. */
export function UnavailableInviteDialog({ local, onClose }: { local: boolean; onClose: () => void }) {
  const { t } = useTranslation();
  return (
    <Dialog
      open
      onOpenChange={(next) => !next && onClose()}
      title={t(local ? "invites.localLink.title" : "members.link.title")}
      closeLabel={t("common.close")}
      width={480}
    >
      <DialogBody>
        {local ? <LocalInviteNotice withTitle={false} /> : <p>{t("common.loadFailed")}</p>}
      </DialogBody>
      <DialogFooter>
        <Button onClick={onClose}>{t("common.close")}</Button>
      </DialogFooter>
    </Dialog>
  );
}

export function LocalInviteAction() {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button variant="ghost" size="sm" icon="alert" onClick={() => setOpen(true)}>
        {t("invites.localLink.title")}
      </Button>
      {open && <UnavailableInviteDialog local onClose={() => setOpen(false)} />}
    </>
  );
}

export function InviteCopyDialog({
  url,
  copied,
  onCopy,
  onClose,
}: {
  url: string;
  copied: boolean;
  onCopy: (url: string) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const inputId = useId();
  const destination = inviteLinkDestination(url, window.location.origin);
  if (!destination || destination.local) {
    return <UnavailableInviteDialog local={!!destination?.local} onClose={onClose} />;
  }
  return (
    <Dialog
      open
      onOpenChange={(next) => !next && onClose()}
      title={t("members.link.title")}
      closeLabel={t("common.close")}
      width={480}
    >
      <DialogBody>
        <p>{t("members.invitations.copyManually")}</p>
        <Field label={t("invites.link")} id={inputId}>
          <Input id={inputId} readOnly value={destination.url} onFocus={(event) => event.currentTarget.select()} />
        </Field>
      </DialogBody>
      <DialogFooter>
        <Button onClick={onClose}>{t("common.close")}</Button>
        <Button icon={copied ? "check" : "copy"} onClick={() => onCopy(destination.url)}>
          {t(copied ? "common.copied" : "members.copyLink")}
        </Button>
      </DialogFooter>
    </Dialog>
  );
}
