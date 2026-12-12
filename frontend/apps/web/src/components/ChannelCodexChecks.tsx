import type { ChannelCodexReceipt } from "@vortoone/client";
import { useTranslation } from "react-i18next";

// Only report findings visible in the delivered Git snapshot. A partial preview
// can prove a deletion or a binary change but cannot give reliable line totals.
function summarizePatch(patch: string) {
  let additions = 0, deletions = 0;
  let hunk = false, binary = false, fileRemoved = false, modeChanged = false;
  for (const line of patch.split("\n")) {
    if (line.startsWith("diff --git ")) hunk = false;
    else if (line.startsWith("@@ ")) hunk = true;
    else if (hunk) {
      if (line.startsWith("+")) additions++;
      if (line.startsWith("-")) deletions++;
    } else if (line.startsWith("deleted file mode ")) fileRemoved = true;
    else if (line.startsWith("old mode ")) modeChanged = true;
    else if (line.startsWith("Binary files ") || line === "GIT binary patch") binary = true;
  }
  return { additions, deletions, binary, fileRemoved, modeChanged };
}

export function ChannelCodexChecks({ receipt, inline }: { receipt: ChannelCodexReceipt; inline?: boolean }) {
  const { t } = useTranslation();
  const { files = [], verified, verifyCommand, verifyOutput, patch, truncated } = receipt;
  const stats = summarizePatch(patch);
  const status = verified === true ? "passedChecks" : verified === false ? "failedChecks" : "noChecks";
  const warnings = [
    stats.fileRemoved && t("channelMessageTask.fileRemoved"),
    stats.binary && t("channelMessageTask.binaryChange"),
    stats.modeChanged && t("channelMessageTask.modeChanged"),
    truncated && t("channelMessageTask.truncatedPatch"),
  ].filter(Boolean);
  return (
    <div className="issue-codex-checks small">
      <div className="issue-codex-checks__row">
        {!inline && <strong data-check={status} role="status">{t(`channelMessageTask.${status}`)}</strong>}
        {!inline && files.length > 0 && <span>{t("channelMessageTask.filesChanged", { count: files.length })}</span>}
        {!truncated && (stats.additions > 0 || stats.deletions > 0) &&
          <code dir="ltr">+{stats.additions} −{stats.deletions}</code>}
      </div>
      {files.length === 1 && <code dir="ltr">{files[0]}</code>}
      {files.length > 1 && <details>
        <summary>{t("channelMessageTask.reviewFiles")}</summary>
        <ul dir="ltr">{files.map(file => <li key={file}><code>{file}</code></li>)}</ul>
      </details>}
      {!inline && verifyCommand && <details>
        <summary>{t("channelMessageTask.checkScope")}</summary>
        <code dir="ltr">{verifyCommand}</code>
      </details>}
      {verifyOutput && <p className="issue-codex-checks__report muted" dir="auto">{verifyOutput}</p>}
      {warnings.length > 0 && <p className="issue-codex-checks__warning">
        <strong>{t("channelMessageTask.reviewRisks")}</strong> {warnings.join(" ")}
      </p>}
    </div>
  );
}
