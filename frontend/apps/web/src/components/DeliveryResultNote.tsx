import type { DeliveryVerification, MergeBranchResult } from "@vortoone/client";

/** 交付按钮的文字：有远端时推送并开 PR，合并留给代码托管平台和 CI。 */
export function deliverLabel(zh: boolean): string {
  return zh ? "推送并开 PR" : "Push & open PR";
}

function ExternalLink({ href, children }: { href: string; children: string }) {
  return (
    <a href={href} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  );
}

/** 交付结果：开了 PR 给链接；只推送了分支给比较页；没有远端时说明已在本地合入。 */
export function DeliveryResultNote({ result, zh }: { result: MergeBranchResult; zh: boolean }) {
  if (result.mode === "pull_request") {
    if (result.prUrl) {
      return (
        <span>
          {zh ? `已推送 ${result.mergedBranch} 并开了 PR（基线 ${result.intoBranch}）：` : `Pushed ${result.mergedBranch} and opened a PR against ${result.intoBranch}: `}
          <ExternalLink href={result.prUrl}>{result.prUrl}</ExternalLink>
          {zh ? "。合并前请看 CI。" : ". Check CI before merging."}
        </span>
      );
    }
    return (
      <span>
        {result.message || (zh ? "已推送分支，请在网页上开 PR。" : "Branch pushed. Open the PR on the web.")}
        {result.compareUrl && (
          <>
            {" "}
            <ExternalLink href={result.compareUrl}>{zh ? "去开 PR" : "Open PR"}</ExternalLink>
          </>
        )}
      </span>
    );
  }
  return (
    <span>
      {zh
        ? `仓库没有远端，已将 ${result.mergedBranch} 合入 ${result.intoBranch}（提交 ${result.commitSha}）。`
        : `No remote: merged ${result.mergedBranch} into ${result.intoBranch} locally (${result.commitSha}).`}
    </span>
  );
}

/** 项目校验结果一行：通过 / 没通过 / 没跑，以及命令和轮数。 */
export function verificationText(info: DeliveryVerification, zh: boolean): string | null {
  if (info.verified === undefined) return null;
  const status =
    info.verified === true ? (zh ? "通过" : "passed") : info.verified === false ? (zh ? "没通过" : "failed") : zh ? "没跑（项目没有匹配的校验配置）" : "not run (no matching check)";
  const cmd = info.verifyCmd ? (zh ? `（${info.verifyCmd}）` : ` (${info.verifyCmd})`) : "";
  const rounds = info.attempts && info.attempts > 1 ? (zh ? `，编码共 ${info.attempts} 轮` : `, ${info.attempts} build rounds`) : "";
  const extra = info.preexistingFailures
    ? zh
      ? `；${info.preexistingFailures} 个测试改动前就失败，不计入`
      : `; ${info.preexistingFailures} tests already failed before the change`
    : "";
  return (zh ? "项目校验：" : "Project check: ") + status + cmd + rounds + extra;
}
