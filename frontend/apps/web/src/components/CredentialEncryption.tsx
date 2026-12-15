import { useCredentialEncryption, useSetAsideCredentials } from "@vortoone/client";
import {
  lockedReason,
  type SecretsStatus,
  secretsStatus,
  secretsTone,
  unreadableNames,
} from "@vortoone/client/lib/credential-encryption";
import { errorText } from "@vortoone/client/lib/errors";
import { Button, Card, CardHeader, Chip, Dialog, DialogFooter, type IconName } from "@vortoone/ui";
import { useState } from "react";
import { Trans, useTranslation } from "react-i18next";
import { ErrorState, LoadingCards } from "@/components/Loading";
import { useOrg } from "@/components/org-context";
import { useComputerEdition } from "@/components/WorkspaceComputer";
import { useToast } from "@/lib/toast";

const ICON: Record<SecretsStatus, IconName> = { on: "check", locked: "alert", brokenKey: "alert" };

const Path = ({ text }: { text: string }) => <code style={{ fontSize: 12.5, overflowWrap: "anywhere" }}>{text}</code>;

/**
 * Settings → Storage: stored credential encryption (docs/CREDENTIAL_ENCRYPTION.md), for the owner on a server or this
 * computer. Hidden while it's off. On, where the master key is kept. When the saved credentials can't be read (the key
 * lost, wrong or the file damaged), which ones, and the way out when the key can't be found: set them aside (moved,
 * not deleted) and enter them again.
 */
export function CredentialEncryptionCard() {
  const { t } = useTranslation();
  const { org } = useOrg();
  const edition = useComputerEdition(org.id);
  const shown = org.role === "owner" && !!edition && edition !== "cloud";
  const secrets = useCredentialEncryption(org.id, shown);
  const [confirming, setConfirming] = useState(false);
  const c = secrets.data;
  const status = c ? secretsStatus(c) : null;
  if (!shown || (c && !status)) return null;
  return (
    <Card aria-label={t("storage.secrets.title")}>
      <CardHeader
        icon="key"
        title={t("storage.secrets.title")}
        action={
          status && (
            <Chip tone={secretsTone(status)} icon={ICON[status]}>
              {t(`storage.secrets.status.${status}`)}
            </Chip>
          )
        }
      />
      {secrets.isError ? (
        <ErrorState error={secrets.error} onRetry={() => void secrets.refetch()} />
      ) : !c ? (
        <LoadingCards count={1} />
      ) : (
        <div className="stack-4" style={{ gap: 6 }}>
          {status === "on" && <p className="small">{t("storage.secrets.onText")}</p>}
          {status === "locked" && <p className="small">{t(`storage.secrets.locked.${lockedReason(c)}`)}</p>}
          {status === "brokenKey" && <p className="small">{t("storage.secrets.brokenKey", { problem: c.problem })}</p>}
          {c.unreadable.length > 0 && (
            <p className="small">{t("storage.secrets.unreadable", { list: unreadableNames(t, c) })}</p>
          )}
          <p className="small muted">
            {c.keyFile ? (
              <Trans i18nKey="storage.secrets.keyFile" components={{ path: <Path text={c.keyFile} /> }} />
            ) : (
              t("storage.secrets.keyHost")
            )}
          </p>
          {status === "locked" && (
            <>
              <p className="small muted">{t("storage.secrets.recover")}</p>
              <div>
                <Button size="sm" variant="danger" onClick={() => setConfirming(true)}>
                  {t("storage.secrets.setAside")}
                </Button>
              </div>
            </>
          )}
        </div>
      )}
      <SetAsideDialog open={confirming} onClose={() => setConfirming(false)} />
    </Card>
  );
}

function SetAsideDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const toast = useToast();
  const setAside = useSetAsideCredentials(org.id);
  return (
    <Dialog
      open={open}
      onOpenChange={(o) => !o && onClose()}
      title={t("storage.secrets.confirmTitle")}
      description={t("storage.secrets.confirmText")}
      closeLabel={t("common.close")}
      width={460}
    >
      {setAside.isError && <p className="small">{errorText(t, setAside.error)}</p>}
      <DialogFooter>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
        <Button
          variant="danger"
          loading={setAside.isPending}
          disabled={setAside.isPending}
          onClick={() =>
            setAside.mutate(undefined, {
              onSuccess: () => {
                toast.show(t("storage.secrets.done"));
                onClose();
              },
            })
          }
        >
          {t("storage.secrets.setAside")}
        </Button>
      </DialogFooter>
    </Dialog>
  );
}
