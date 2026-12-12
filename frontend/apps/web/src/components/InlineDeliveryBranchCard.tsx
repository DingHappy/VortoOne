import {
  useCrossReviewBranch,
  useHarnesses,
  useMergeProjectBranch,
  useProjectDiff,
  useWikiAction,
  type CrossReviewResult,
  type MergeBranchResult,
} from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import { Alert, Button, Chip, Select } from "@vortoone/ui";
import { Link } from "@tanstack/react-router";
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";
import { DeliveryAction } from "@/components/DeliveryAction";
import { DeliveryResultNote } from "@/components/DeliveryResultNote";

const DELIVERY_BRANCH_RE = /\bvorto\/team-[a-zA-Z0-9._-]+\b/;

export function extractDeliveryBranch(body: string): string | null {
  const m = body.match(DELIVERY_BRANCH_RE);
  return m ? m[0] : null;
}

/**
 * 频道消息内嵌「交付分支卡片」（仅 Owner 可见）：
 * 当专员在 `#channel` 交回 `vorto/team-*` 本地交付分支时，消息下方直接展示紧凑交互卡，
 * 支持就地展开 Diff、指定另一台外部 Harness 做交叉 Review，以及核实目标后推送开 PR 或合入本地分支。
 */
export function InlineDeliveryBranchCard({ body }: { body: string }) {
  const branch = useMemo(() => extractDeliveryBranch(body), [body]);
  const { org } = useOrg();
  const isOwner = !org.deletion && org.role === "owner";
  if (!branch || !isOwner) return null;
  return <InlineDeliveryBranchCardInner orgId={org.id} branch={branch} body={body} />;
}

function InlineDeliveryBranchCardInner({
  orgId,
  branch,
  body,
}: {
  orgId: string;
  branch: string;
  body: string;
}) {
  const { t, i18n } = useTranslation();
  const zh = i18n.language.toLowerCase().startsWith("zh");
  const harnessesQuery = useHarnesses(orgId, true);
  const projects = harnessesQuery.data?.projects ?? [];
  const readyHarnesses = (harnessesQuery.data?.harnesses ?? []).filter((h) => h.ready);

  const defaultProject = useMemo(() => {
    const mentioned = projects.find((p) => body.includes(p.name));
    return mentioned?.name ?? projects[0]?.name ?? "";
  }, [body, projects]);

  const [selectedProject, setSelectedProject] = useState("");
  const projectName = selectedProject || defaultProject;
  const [showDiff, setShowDiff] = useState(false);
  const [reviewerId, setReviewerId] = useState("");
  const effectiveReviewer = reviewerId || readyHarnesses[0]?.id || "";
  const [reviewResult, setReviewResult] = useState<CrossReviewResult | null>(null);
  const [mergeResult, setMergeResult] = useState<MergeBranchResult | null>(null);

  const diffQuery = useProjectDiff(orgId, projectName, branch, "", showDiff && Boolean(projectName));
  const crossReview = useCrossReviewBranch(orgId, projectName);
  const mergeBranch = useMergeProjectBranch(orgId, projectName);
  const wikiAction = useWikiAction(orgId);
  const [archivedSlug, setArchivedSlug] = useState<string | null>(null);

  if (!projectName) return null;

  const busy = crossReview.isPending || mergeBranch.isPending || wikiAction.isPending;

  const archiveToWiki = () => {
    const lines = [
      `# ${projectName} · ${branch}`,
      "",
      `- **Git 项目**: \`${projectName}\``,
      `- **交付分支**: \`${branch}\``,
      mergeResult?.ok
        ? mergeResult.mode === "pull_request"
          ? `- **交付状态**: 已推送${mergeResult.prUrl ? `并开 PR（${mergeResult.prUrl}）` : ""}`
          : `- **交付状态**: 已在本地合入（\`${mergeResult.commitSha}\`）`
        : `- **交付状态**: 待交付`,
      "",
      "## 频道交付说明",
      "",
      body,
    ];
    if (diffQuery.data) {
      lines.push("", "## 改动概览", "", `- 改动文件数：${diffQuery.data.filesCount}`, "", "```", diffQuery.data.stat || "", "```");
    }
    if (reviewResult) {
      lines.push(
        "",
        "## 交叉 Review 结论",
        "",
        `- **引擎**: ${reviewResult.reviewerName || reviewResult.reviewerHarnessId}`,
        "",
        reviewResult.review,
      );
    }
    wikiAction.mutate(
      {
        type: "create",
        input: {
          title: `交付记录 · ${projectName} · ${branch}`,
          folder: `Deliveries/${projectName}`,
          tags: [projectName, "delivery"],
          body: lines.join("\n"),
        },
      },
      {
        onSuccess: (created) => {
          if (created && typeof created === "object" && "slug" in created && typeof created.slug === "string") {
            setArchivedSlug(created.slug);
          }
        },
      },
    );
  };

  return (
    <div
      style={{
        marginTop: 8,
        padding: "10px 12px",
        borderRadius: 12,
        border: "1px solid var(--border-subtle, rgba(128,128,128,0.22))",
        background: "var(--surface-2, rgba(128,128,128,0.06))",
        display: "grid",
        gap: 8,
      }}
    >
      <div className="row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center", justifyContent: "space-between" }}>
        <div className="row small" style={{ gap: 6, flexWrap: "wrap", alignItems: "center" }}>
          <strong>{zh ? "交付分支" : "Delivery branch"}</strong>
          <Chip tone="done">{branch}</Chip>
          {projects.length > 1 ? (
            <Select
              size="sm"
              aria-label={zh ? "所属 Git 项目" : "Git project"}
              value={projectName}
              disabled={busy}
              onValueChange={(next) => {
                setSelectedProject(next);
                setReviewResult(null);
                setMergeResult(null);
                setArchivedSlug(null);
                mergeBranch.reset();
                crossReview.reset();
              }}
              options={projects.map((p) => ({ value: p.name, label: p.name }))}
            />
          ) : (
            <Chip tone="neutral">{projectName}</Chip>
          )}
        </div>

        <div className="row" style={{ gap: 6, flexWrap: "wrap", alignItems: "center" }}>
          <Button size="sm" onClick={() => setShowDiff((v) => !v)}>
            {showDiff ? (zh ? "收起 Diff" : "Hide diff") : zh ? "查看 Diff" : "View diff"}
          </Button>
          {readyHarnesses.length > 0 && (
            <>
              <Select
                size="sm"
                aria-label={zh ? "审查引擎" : "Reviewer harness"}
                value={effectiveReviewer}
                disabled={busy}
                onValueChange={setReviewerId}
                options={readyHarnesses.map((h) => ({ value: h.id, label: h.name }))}
              />
              <Button
                size="sm"
                loading={crossReview.isPending}
                disabled={!effectiveReviewer || busy}
                onClick={() => {
                  setReviewResult(null);
                  crossReview.mutate(
                    { branch, reviewerHarnessId: effectiveReviewer },
                    { onSuccess: (data) => setReviewResult(data) },
                  );
                }}
              >
                {zh ? "交叉 Review" : "Cross-review"}
              </Button>
            </>
          )}
          {mergeResult?.ok ? (
            <Chip tone="done">{zh ? "已交付" : "Delivered"}</Chip>
          ) : (
            <DeliveryAction
              orgId={orgId}
              project={projectName}
              branch={branch}
              size="sm"
              variant="primary"
              loading={mergeBranch.isPending}
              disabled={busy}
              onConfirm={(confirmation) => mergeBranch.mutate({ branch, confirmation }, { onSuccess: setMergeResult })}
            />
          )}
          {archivedSlug ? (
            <Link
              to="/org/$orgId/wiki/$slug"
              params={{ orgId, slug: archivedSlug }}
              className="small"
              style={{ textDecoration: "underline" }}
            >
              {zh ? "查看 Wiki 记录" : "Open Wiki note"}
            </Link>
          ) : (
            <Button size="sm" loading={wikiAction.isPending} disabled={busy} onClick={archiveToWiki}>
              {zh ? "沉淀到 Wiki" : "Save to Wiki"}
            </Button>
          )}
        </div>
      </div>

      {showDiff && (
        <div>
          {diffQuery.isLoading && <p className="small muted">{zh ? "正在加载分支 Diff…" : "Loading diff…"}</p>}
          {diffQuery.isError && <Alert tone="danger">{errorText(t, diffQuery.error, i18n.language)}</Alert>}
          {diffQuery.data && (
            <div style={{ display: "grid", gap: 6 }}>
              <div className="row small muted" style={{ gap: 8 }}>
                <span>{zh ? `${diffQuery.data.filesCount} 个文件改动` : `${diffQuery.data.filesCount} files changed`}</span>
                <span>{zh ? "对比基线" : "Base"} {diffQuery.data.base}</span>
                {diffQuery.data.stat && <span>{diffQuery.data.stat}</span>}
              </div>
              <pre
                style={{
                  margin: 0,
                  padding: 10,
                  maxHeight: 220,
                  overflow: "auto",
                  fontSize: 12,
                  borderRadius: 8,
                  background: "var(--surface-1, rgba(0,0,0,0.04))",
                  whiteSpace: "pre-wrap",
                  wordBreak: "break-word",
                }}
              >
                {diffQuery.data.diff || (zh ? "（与当前主分支无差异）" : "(No diff against base branch)")}
              </pre>
            </div>
          )}
        </div>
      )}

      {crossReview.isError && <Alert tone="danger">{errorText(t, crossReview.error, i18n.language)}</Alert>}

      {reviewResult && (
        <Alert tone={reviewResult.ok ? "neutral" : "danger"}>
          <div style={{ display: "grid", gap: 4 }}>
            <strong>{zh ? `${reviewResult.reviewerName} 交叉审查报告` : `${reviewResult.reviewerName} Cross-Review`}</strong>
            <pre style={{ margin: 0, whiteSpace: "pre-wrap", wordBreak: "break-word", fontFamily: "inherit" }}>
              {reviewResult.review || reviewResult.error || (zh ? "（无审查输出）" : "(No output)")}
            </pre>
          </div>
        </Alert>
      )}

      {mergeBranch.isError && <Alert tone="danger">{errorText(t, mergeBranch.error, i18n.language)}</Alert>}

      {mergeResult?.ok && (
        <Alert tone="neutral">
          <DeliveryResultNote result={mergeResult} zh={zh} />
        </Alert>
      )}
    </div>
  );
}
