import type { StoragePlatform } from "@vortoone/client";
import { useStorage, useWorkspaceLimits } from "@vortoone/client";
import { can } from "@vortoone/client/lib/permissions";
import { storageUsageLine } from "@vortoone/client/lib/storage";
import { Button, Card } from "@vortoone/ui";
import { Trans, useTranslation } from "react-i18next";
import { CredentialEncryptionCard } from "@/components/CredentialEncryption";
import { StorageMeter } from "@/components/Limits";
import { ErrorState, LoadingCards } from "@/components/Loading";
import { OffsiteBackupCard } from "@/components/OffsiteBackup";
import { useOrg } from "@/components/org-context";
import { useRevealsFiles } from "@/components/ThisMac";
import { useComputerEdition } from "@/components/WorkspaceComputer";
import { thisMac } from "@/lib/desktop";
import { softBreaks } from "@/lib/soft-breaks";

/** Where this server keeps files, as its admins read it: the folder by its path when the server says it. */
function PlatformLine({ platform }: { platform: StoragePlatform }) {
  const { t } = useTranslation();
  if (platform.kind !== "disk" || !platform.folder) return <>{t(`storage.serverText.${platform.kind}`)}</>;
  return <Trans i18nKey="storage.serverText.folder" components={{ folder: <PathCode path={platform.folder} /> }} />;
}

/** A path in code style that wraps after its separators, never inside a folder's name unless it must. */
function PathCode({ path }: { path: string }) {
  return <code style={{ fontSize: 12.5, overflowWrap: "anywhere" }}>{softBreaks(path)}</code>;
}

/**
 * Settings → Armazenamento (admins only): where the workspace's files stay. On the Cloud that is our storage; on a
 * server people run, the server's own disk, said by where it keeps them. There is no storage of the workspace's own.
 */
export function StorageSection() {
  const { t, i18n } = useTranslation();
  const { org } = useOrg();
  const admin = can(org, "configure");
  const storage = useStorage(org.id, admin);
  const limits = useWorkspaceLimits(org.id, admin);
  // Under a storage limit the meter above says what the files here take, against the limit: the line doesn't say it
  // again (nor before the limits answer, so the line never shows and goes).
  const metered = limits.data ? limits.data.storage.limitBytes !== null : limits.isPending;
  const edition = useComputerEdition(org.id);
  const reveals = useRevealsFiles();
  if (!admin) return null;
  const config = edition ? storage.data : undefined;
  const cloud = edition === "cloud";
  const usage = config && !metered ? storageUsageLine(t, i18n.language, config) : null;
  return (
    <>
      {/* The page's title names the card: a title of its own would say it twice. */}
      <Card aria-label={t("storage.title")}>
        <StorageMeter />
        {storage.isError ? (
          <ErrorState error={storage.error} onRetry={() => void storage.refetch()} />
        ) : (
          (storage.isLoading || (storage.data && !config)) && <LoadingCards count={1} />
        )}
        {config && (
          <div className="stack-4" style={{ gap: 4 }}>
            <strong>{t(cloud ? "storage.vortoone" : "storage.server")}</strong>
            <p className="small muted">
              {cloud ? t("storage.vortooneText") : <PlatformLine platform={config.platform} />}
            </p>
            {usage && <p className="small muted">{usage}</p>}
            {!cloud && reveals && config.platform.folder && (
              <div className="row">
                <Button size="sm" variant="ghost" onClick={() => void thisMac.revealFiles().catch(() => {})}>
                  {t("storage.showFolder")}
                </Button>
              </div>
            )}
          </div>
        )}
      </Card>
      <OffsiteBackupCard />
      <CredentialEncryptionCard />
    </>
  );
}
