import { useOffsiteBackup } from "@vortoone/client";
import { offsiteLines, type OffsiteStatus, offsiteStatus, offsiteTone } from "@vortoone/client/lib/offsite-backup";
import { Card, CardHeader, Chip, type IconName } from "@vortoone/ui";
import { Trans, useTranslation } from "react-i18next";
import { ErrorState, LoadingCards } from "@/components/Loading";
import { useOrg } from "@/components/org-context";
import { useComputerEdition } from "@/components/WorkspaceComputer";

const ICON: Record<OffsiteStatus, IconName> = {
  off: "dash",
  paused: "stop",
  incomplete: "alert",
  failing: "alert",
  waiting: "clock",
  working: "check",
};

const KEYGEN = "vortoone-runtime offsite-keygen --private <file>";
const FULL_DRILL = "vortoone-runtime offsite-drill --private <file>";
const PAUSE = "VORTOONE_BACKUP_OFFSITE=off";

const Cmd = ({ text }: { text: string }) => <code style={{ fontSize: 12.5, overflowWrap: "anywhere" }}>{text}</code>;

/**
 * Settings → Storage, under where the files stay: the server's encrypted off-site backup (docs/OFFSITE_BACKUP.md),
 * for the owner on a server people run. Read only: it is turned on, paused and keyed in the server's environment
 * file, and the private key never comes near the server. Off until then, which the card says, with how to turn it on.
 */
export function OffsiteBackupCard() {
  const { t, i18n } = useTranslation();
  const { org } = useOrg();
  const edition = useComputerEdition(org.id);
  const shown = org.role === "owner" && !!edition && edition !== "cloud";
  const backup = useOffsiteBackup(org.id, shown);
  if (!shown) return null;
  const b = backup.data;
  const status = b ? offsiteStatus(b) : null;
  return (
    <Card aria-label={t("storage.offsite.title")}>
      <CardHeader
        icon="lock"
        title={t("storage.offsite.title")}
        subtitle={t("storage.offsite.readOnly")}
        action={
          status && (
            <Chip tone={offsiteTone(status)} icon={ICON[status]}>
              {t(`storage.offsite.status.${status}`)}
            </Chip>
          )
        }
      />
      {backup.isError ? (
        <ErrorState error={backup.error} onRetry={() => void backup.refetch()} />
      ) : !b ? (
        <LoadingCards count={1} />
      ) : (
        <div className="stack-4" style={{ gap: 6 }}>
          {b.state === "off" && !b.paused && (
            <>
              <p className="small muted">{t("storage.offsite.offText")}</p>
              <p className="small muted">
                <Trans i18nKey="storage.offsite.howTo" components={{ cmd: <Cmd text={KEYGEN} /> }} />
              </p>
            </>
          )}
          {b.paused && (
            <p className="small muted">
              <Trans i18nKey="storage.offsite.pausedText" components={{ switch: <Cmd text={PAUSE} /> }} />
            </p>
          )}
          {b.state === "incomplete" && (
            <p className="small">{t("storage.offsite.incompleteText", { problem: b.problem })}</p>
          )}
          {offsiteLines(t, i18n.language, b).map((line) => (
            <p key={line} className="small">
              {line}
            </p>
          ))}
          {b.state === "on" && (
            <p className="small muted">
              <Trans i18nKey="storage.offsite.fullDrill" components={{ cmd: <Cmd text={FULL_DRILL} /> }} />
            </p>
          )}
        </div>
      )}
    </Card>
  );
}
