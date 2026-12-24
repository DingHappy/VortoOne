import type {
  WorkbenchDesk,
  WorkbenchExternalIde,
  WorkbenchGitStatus,
  WorkbenchRepoBootstrap,
  WorkbenchSession,
  WorkbenchStagingBundle,
} from "@vortoone/client";
import { WorkbenchApiError } from "@vortoone/client";
import { Alert, Button, Checkbox, Chip, Field, Icon, Input, Textarea } from "@vortoone/ui";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useWorkbench } from "./WorkbenchProvider";

export interface WorkbenchShipPanelProps {
  desk: WorkbenchDesk;
  session: WorkbenchSession | null;
  latestBundle: WorkbenchStagingBundle | undefined;
  onShipped: () => void;
}

export function WorkbenchShipPanel({
  desk,
  session,
  latestBundle,
  onShipped,
}: WorkbenchShipPanelProps) {
  const { t } = useTranslation();
  const { client, diffRevision } = useWorkbench();

  const [ides, setIdes] = useState<WorkbenchExternalIde[]>([]);
  const [ideNotice, setIdeNotice] = useState<string | null>(null);
  const [ideErr, setIdeErr] = useState<string | null>(null);
  const [openingIde, setOpeningIde] = useState<string | null>(null);

  const [bootstrap, setBootstrap] = useState<WorkbenchRepoBootstrap | null>(null);
  const [trustBusy, setTrustBusy] = useState(false);
  const [runBusy, setRunBusy] = useState(false);
  const [bootstrapNotice, setBootstrapNotice] = useState<string | null>(null);
  const [bootstrapErr, setBootstrapErr] = useState<string | null>(null);
  const [bootstrapOutput, setBootstrapOutput] = useState<string>("");

  const [git, setGit] = useState<WorkbenchGitStatus | null>(null);
  const gitRequest = useRef(0);
  const [loadingGit, setLoadingGit] = useState(false);
  const [commitMsg, setCommitMsg] = useState("");
  const [stageAll, setStageAll] = useState(true);
  const [committing, setCommitting] = useState(false);
  const [confirmation, setConfirmation] = useState<{ action: "push" | "pr"; target: string } | null>(null);
  const [pushing, setPushing] = useState(false);

  const [prOpen, setPrOpen] = useState(false);
  const [prTitle, setPrTitle] = useState("");
  const [prBody, setPrBody] = useState("");
  const [prDraft, setPrDraft] = useState(false);
  const [creatingPr, setCreatingPr] = useState(false);
  const [publishedTarget, setPublishedTarget] = useState<string | null>(null);
  const [bundleWarning, setBundleWarning] = useState<string | null>(null);

  const [shipNotice, setShipNotice] = useState<string | null>(null);
  const [shipErr, setShipErr] = useState<string | null>(null);

  const sessionDiffRev = session ? (diffRevision[session.id] ?? 0) : 0;
  const busy = committing || pushing || creatingPr || runBusy || loadingGit;
  const preview = useMemo(() => {
    if (!git) return null;
    const excluded = new Set(git.excludedPaths ?? []);
    const complete = git.stagedFiles.length === git.stagedCount && (!stageAll || (
      git.unstagedFiles.length === git.unstagedCount && git.untrackedFiles.length === git.untrackedCount
    ));
    const files = stageAll ? [...git.stagedFiles, ...git.unstagedFiles, ...git.untrackedFiles] : git.stagedFiles;
    const paths = [...new Set(files)].filter((path) => !excluded.has(path)).sort();
    return { paths, complete, excluded: [...excluded] };
  }, [git, stageAll]);

  const expected = git?.branch && git.headCommit && git.remote && git.remoteUrl && !git.protectedBranch
    ? { expectedBranch: git.branch, expectedHead: git.headCommit, expectedRemoteUrl: git.remoteUrl }
    : null;
  const targetKey = expected ? JSON.stringify([session?.id, git?.remote, expected]) : "";
  const confirmPushOpen = confirmation?.action === "push" && confirmation.target === targetKey;
  const prConfirmed = confirmation?.action === "pr" && confirmation.target === targetKey;
  const matchingBundle = latestBundle && latestBundle.push_state === "draft" &&
    latestBundle.desk_id === desk.id && latestBundle.source_session_id === session?.id &&
    latestBundle.branch_name === git?.branch && latestBundle.head_commit === git?.headCommit
    ? latestBundle : undefined;

  useEffect(() => {
    // A refresh must never carry an earlier approval over to a new destination or revision.
    if (confirmation && confirmation.target !== targetKey) {
      setConfirmation(null);
      setShipErr(t("workbench.ship.reviewAgain"));
    }
  }, [confirmation, targetKey, t]);

  const refreshGit = useCallback(async () => {
    const id = ++gitRequest.current;
    if (!session?.worktree_path) {
      setGit(null);
      return;
    }
    setLoadingGit(true);
    try {
      const res = await client.getSessionGitStatus(session.id, { includePr: true });
      if (id === gitRequest.current) setGit(res.git);
    } catch {
      if (id === gitRequest.current) setGit(null);
    } finally {
      if (id === gitRequest.current) setLoadingGit(false);
    }
  }, [client, session?.id, session?.worktree_path]);

  const refreshMeta = useCallback(async () => {
    try {
      const [ideRes, bootRes] = await Promise.all([
        client.listExternalIdes().catch(() => ({ ides: [] })),
        client.getDeskBootstrap(desk.id).catch(() => null),
      ]);
      setIdes(ideRes.ides.filter((item) => item.available));
      if (bootRes) setBootstrap(bootRes.bootstrap);
    } catch {
      // Non-fatal metadata load.
    }
  }, [client, desk.id]);

  useEffect(() => {
    void refreshMeta();
  }, [refreshMeta]);

  useEffect(() => {
    void refreshGit();
  }, [refreshGit, sessionDiffRev]);

  const reportGitError = (err: unknown) => {
    const message = err instanceof Error ? err.message : String(err);
    if (err instanceof WorkbenchApiError && err.status === 409) {
      setConfirmation(null);
      setShipErr(`${message} ${t("workbench.ship.reviewAgain")}`);
      void refreshGit();
    } else {
      setShipErr(message);
    }
  };

  const handleOpenIde = async (ideId: string) => {
    if (!session) return;
    setOpeningIde(ideId);
    setIdeErr(null);
    setIdeNotice(null);
    try {
      const res = await client.openSessionInIde(session.id, ideId);
      setIdeNotice(t("workbench.ide.openedNotice", { name: res.name }));
    } catch (err) {
      setIdeErr(err instanceof Error ? err.message : String(err));
    } finally {
      setOpeningIde(null);
    }
  };

  const handleTrustBootstrap = async (trusted: boolean) => {
    if (!bootstrap) return;
    setTrustBusy(true);
    setBootstrapErr(null);
    setBootstrapNotice(null);
    try {
      const res = await client.trustDeskBootstrap(desk.id, {
        scriptHash: bootstrap.scriptHash,
        trusted,
      });
      setBootstrap(res.bootstrap);
    } catch (err) {
      setBootstrapErr(err instanceof Error ? err.message : String(err));
    } finally {
      setTrustBusy(false);
    }
  };

  const handleRunBootstrap = async () => {
    if (!session?.worktree_path || busy) return;
    setRunBusy(true);
    setBootstrapErr(null);
    setBootstrapNotice(null);
    setBootstrapOutput("");
    try {
      const res = await client.runSessionBootstrap(session.id);
      if (res.output) setBootstrapOutput(res.output);
      if (res.exitCode === 0) {
        setBootstrapNotice(t("workbench.bootstrap.runSucceeded", { ms: res.durationMs }));
      } else {
        setBootstrapErr(t("workbench.bootstrap.runFailed", { code: res.exitCode ?? -1 }));
      }
      void refreshGit();
    } catch (err) {
      setBootstrapErr(err instanceof Error ? err.message : String(err));
    } finally {
      setRunBusy(false);
    }
  };

  const handleCommit = async () => {
    if (!session?.worktree_path || !commitMsg.trim() || busy || !preview?.complete || !preview.paths.length) return;
    setCommitting(true);
    setShipErr(null);
    setShipNotice(null);
    try {
      const res = await client.commitSessionGit(session.id, {
        message: commitMsg.trim(),
        stageAll,
        expectedPaths: preview.paths,
      });
      setCommitMsg("");
      setConfirmation(null);
      setShipNotice(
        t("workbench.ship.committedNotice", {
          count: res.committedCount,
          sha: res.headCommit.slice(0, 8),
        }),
      );
      await refreshGit();
      onShipped();
    } catch (err) {
      reportGitError(err);
    } finally {
      setCommitting(false);
    }
  };

  const handleConfirmPush = async () => {
    if (!session || !git || !expected || !confirmPushOpen || busy) return;
    setPushing(true);
    setShipErr(null);
    setShipNotice(null);
    try {
      const res = await client.pushSessionGit(session.id, {
        remote: git.remote,
        confirmed: true,
        ...expected,
      });
      setConfirmation(null);
      setShipNotice(
        t("workbench.ship.pushedNotice", {
          branch: res.branch,
          remote: res.remote,
        }),
      );
      await refreshGit();
      onShipped();
    } catch (err) {
      reportGitError(err);
    } finally {
      setPushing(false);
    }
  };

  const handleOpenPrForm = () => {
    if (!prTitle.trim()) setPrTitle(desk.title);
    if (!prBody.trim() && matchingBundle?.summary) setPrBody(matchingBundle.summary);
    setConfirmation(null);
    setPrOpen((v) => !v);
  };

  const handleCreatePr = async () => {
    if (!session || !prTitle.trim() || !expected || !prConfirmed || busy || publishedTarget === targetKey) return;
    setCreatingPr(true);
    setShipErr(null);
    setShipNotice(null);
    try {
      const res = await client.createSessionPr(session.id, {
        title: prTitle.trim(),
        body: prBody.trim(),
        baseBranch: desk.base_branch || undefined,
        draft: prDraft,
        stagingBundleId: matchingBundle?.id,
        confirmed: true,
        ...expected,
      });
      setPrOpen(false);
      setConfirmation(null);
      setPublishedTarget(targetKey);
      setBundleWarning(res.bundleWarning || null);
      setShipNotice(res.url ? `${t("workbench.ship.prCreatedNotice")}: ${res.url}` : t("workbench.ship.prCreatedNotice"));
      await refreshGit();
      onShipped();
    } catch (err) {
      reportGitError(err);
    } finally {
      setCreatingPr(false);
    }
  };

  return (
    <>
      {/* External IDE quick launch */}
      {session && (
        <section className="wb-drawer__card">
          <h3 className="wb-drawer__title">
            <Icon name="external" size={16} />
            <span>{t("workbench.ide.title")}</span>
          </h3>
          {ides.length === 0 ? (
            <p className="wb-rail__card-hint">{t("workbench.ide.noIdes")}</p>
          ) : (
            <div className="wb-ide-bar">
              {ides.map((ide) => (
                <Button
                  key={ide.id}
                  variant="ghost"
                  size="sm"
                  icon="external"
                  disabled={openingIde === ide.id}
                  onClick={() => void handleOpenIde(ide.id)}
                >
                  {ide.name}
                </Button>
              ))}
            </div>
          )}
          {ideNotice && <Alert tone="neutral">{ideNotice}</Alert>}
          {ideErr && <Alert tone="danger">{ideErr}</Alert>}
        </section>
      )}

      {/* Worktree Bootstrap (vorto.yaml / orca.yaml + .worktreeinclude) */}
      {bootstrap && (
        <section className="wb-drawer__card">
          <h3 className="wb-drawer__title">
            <Icon name="bolt" size={16} />
            <span>{t("workbench.bootstrap.title")}</span>
          </h3>
          {!bootstrap.hasConfig ? (
            <p className="wb-rail__card-hint">{t("workbench.bootstrap.noConfig")}</p>
          ) : (
            <>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                {bootstrap.configFile && (
                  <Chip tone="info">{t("workbench.bootstrap.configChip", { file: bootstrap.configFile })}</Chip>
                )}
                {bootstrap.includedFiles.length > 0 && (
                  <Chip tone="done">
                    {t("workbench.bootstrap.includedCount", { count: bootstrap.includedFiles.length })}
                  </Chip>
                )}
                {bootstrap.sharedDirectories.length > 0 && (
                  <Chip tone="done">
                    {t("workbench.bootstrap.sharedCount", { count: bootstrap.sharedDirectories.length })}
                  </Chip>
                )}
                {bootstrap.hasSetupScript && (
                  <Chip tone={bootstrap.trusted ? "done" : "waiting"}>
                    {bootstrap.trusted ? t("workbench.bootstrap.trustedChip") : t("workbench.bootstrap.untrustedChip")}
                  </Chip>
                )}
              </div>

              {bootstrap.hasSetupScript && (
                <>
                  <div className="wb-kv">
                    <span className="wb-kv__k">{t("workbench.bootstrap.setupPreview")}</span>
                  </div>
                  <pre className="wb-staging__out">{bootstrap.setupScript}</pre>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                    {!bootstrap.trusted ? (
                      <Button
                        size="sm"
                        variant="primary"
                        icon="shield"
                        disabled={trustBusy}
                        onClick={() => void handleTrustBootstrap(true)}
                      >
                        {t("workbench.bootstrap.trustAction")}
                      </Button>
                    ) : (
                      <>
                        {session?.worktree_path ? (
                          <Button
                            size="sm"
                            variant="primary"
                            icon="play"
                            disabled={busy}
                            onClick={() => void handleRunBootstrap()}
                          >
                            {runBusy ? t("workbench.bootstrap.runningSetup") : t("workbench.bootstrap.runSetup")}
                          </Button>
                        ) : <span>{t("workbench.bootstrap.worktreeRequired")}</span>}
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={trustBusy}
                          onClick={() => void handleTrustBootstrap(false)}
                        >
                          {t("workbench.bootstrap.revokeTrust")}
                        </Button>
                      </>
                    )}
                  </div>
                </>
              )}
              {bootstrapNotice && <Alert tone="neutral">{bootstrapNotice}</Alert>}
              {bootstrapErr && <Alert tone="danger">{bootstrapErr}</Alert>}
              {bootstrapOutput && <pre className="wb-staging__out">{bootstrapOutput}</pre>}
            </>
          )}
        </section>
      )}

      {/* Ship GitOps (Commit -> Confirm Push -> Create PR) */}
      {session?.worktree_path && !git && !loadingGit && (
        <Button variant="ghost" size="sm" icon="refresh" onClick={() => void refreshGit()}>
          {t("workbench.ship.refresh")}
        </Button>
      )}
      {session?.worktree_path && git && preview && (
        <section className="wb-drawer__card">
          <div className="wb-kv">
            <h3 className="wb-drawer__title">
              <Icon name="pullRequest" size={16} />
              <span>{t("workbench.ship.title")}</span>
            </h3>
            <Button
              variant="ghost"
              size="sm"
              iconOnly
              icon="refresh"
              aria-label={t("workbench.ship.refresh")}
              disabled={loadingGit}
              onClick={() => void refreshGit()}
            />
          </div>

          <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
            <Chip tone={git.dirty ? "waiting" : "done"}>
              {git.dirty
                ? t("workbench.ship.dirtyCounts", {
                    staged: git.stagedCount,
                    unstaged: git.unstagedCount,
                    untracked: git.untrackedCount,
                  })
                : t("workbench.ship.cleanTree")}
            </Chip>
            {(git.ahead > 0 || git.behind > 0) && (
              <Chip tone="info">{t("workbench.ship.aheadBehind", { ahead: git.ahead, behind: git.behind })}</Chip>
            )}
          </div>

          {git.protectedBranch && (
            <Alert tone="danger">{t("workbench.ship.protectedWarning", { branch: git.branch || "HEAD" })}</Alert>
          )}

          {!git.protectedBranch && (
            <>
              <Field label={t("workbench.ship.commitLabel")}>
                <Input
                  value={commitMsg}
                  onChange={(e) => setCommitMsg(e.target.value)}
                  placeholder={t("workbench.ship.commitPlaceholder")}
                />
              </Field>
              <label className="wb-tool-picker__option" style={{ borderTop: "none", padding: 0 }} htmlFor="wb-ship-stage-all">
                <Checkbox id="wb-ship-stage-all" checked={stageAll} onCheckedChange={setStageAll} disabled={busy} />
                <span>{t("workbench.ship.stageAll")}</span>
              </label>
              <div>
                <span>{t("workbench.ship.commitFiles", { count: preview.paths.length })}</span>
                {preview.paths.length > 0 && (
                  <pre className="wb-staging__out">{preview.paths.join("\n")}</pre>
                )}
              </div>
              {!preview.complete && <Alert tone="danger">{t("workbench.ship.previewTruncated")}</Alert>}
              {preview.excluded.length > 0 && (
                <details>
                  <summary>{t("workbench.ship.excludedFiles", { count: preview.excluded.length })}</summary>
                  <pre className="wb-staging__out">{preview.excluded.join("\n")}</pre>
                </details>
              )}
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                <Button
                  size="sm"
                  variant="default"
                  icon="check"
                  disabled={busy || !commitMsg.trim() || !preview.complete || !preview.paths.length}
                  onClick={() => void handleCommit()}
                >
                  {committing ? t("workbench.ship.committing") : t("workbench.ship.commitAction")}
                </Button>
                {expected && (
                  <Button
                    size="sm"
                    variant="ghost"
                    icon="upload"
                    disabled={busy}
                    onClick={() => setConfirmation(confirmPushOpen ? null : { action: "push", target: targetKey })}
                  >
                    {t("workbench.ship.pushAction")}
                  </Button>
                )}
              </div>

              {!expected && <Alert tone="neutral">{t("workbench.ship.missingTarget")}</Alert>}
              {confirmPushOpen && expected && (
                <div className="wb-ship__confirm">
                  <span>
                    {t("workbench.ship.pushConfirmText", {
                      branch: git.branch,
                      remote: git.remote,
                    })}
                  </span>
                  <code style={{ overflowWrap: "anywhere" }}>{git.headCommit} → {git.remoteUrl}</code>
                  <div style={{ display: "flex", gap: 6 }}>
                    <Button
                      size="sm"
                      variant="primary"
                      icon="upload"
                      disabled={busy}
                      onClick={() => void handleConfirmPush()}
                    >
                      {pushing ? t("workbench.ship.pushing") : t("workbench.ship.confirmPush")}
                    </Button>
                    <Button size="sm" variant="ghost" disabled={busy} onClick={() => setConfirmation(null)}>
                      {t("workbench.ship.cancel")}
                    </Button>
                  </div>
                </div>
              )}

              {git.pullRequest ? (
                <div
                  style={{
                    borderTop: "1px solid var(--line)",
                    paddingTop: "var(--space-2)",
                    display: "flex",
                    flexDirection: "column",
                    gap: 6,
                  }}
                >
                  <div className="wb-kv">
                    <a
                      href={git.pullRequest.url}
                      target="_blank"
                      rel="noreferrer"
                      style={{ color: "var(--agent2)", fontWeight: 600, fontSize: "var(--text-xs)" }}
                    >
                      {t("workbench.ship.existingPr", { number: git.pullRequest.number ?? "" })}
                    </a>
                    <Chip tone={git.pullRequest.state === "MERGED" ? "done" : "info"}>
                      {git.pullRequest.isDraft ? "DRAFT" : git.pullRequest.state}
                    </Chip>
                  </div>
                  {git.pullRequest.checks.length > 0 && (
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                      {git.pullRequest.checks.slice(0, 6).map((chk) => (
                        <Chip
                          key={chk.name}
                          tone={
                            chk.status === "SUCCESS"
                              ? "done"
                              : chk.status === "FAILURE"
                                ? "waiting"
                                : "neutral"
                          }
                        >
                          {chk.name}
                        </Chip>
                      ))}
                    </div>
                  )}
                </div>
              ) : expected && publishedTarget !== targetKey && (
                <div style={{ borderTop: "1px solid var(--line)", paddingTop: "var(--space-2)" }}>
                  {!git.ghAvailable ? (
                    <p className="wb-rail__card-hint">{t("workbench.ship.ghMissing")}</p>
                  ) : (
                    <>
                      <Button
                        size="sm"
                        variant="ghost"
                        icon="pullRequest"
                        block
                        disabled={busy}
                        onClick={handleOpenPrForm}
                      >
                        {t("workbench.ship.openPrToggle")}
                      </Button>
                      {prOpen && (
                        <div style={{ display: "flex", flexDirection: "column", gap: "var(--space-2)", marginTop: "var(--space-2)" }}>
                          <Field label={t("workbench.ship.prTitleLabel")}>
                            <Input
                              value={prTitle}
                              onChange={(e) => setPrTitle(e.target.value)}
                              placeholder={t("workbench.ship.prTitlePlaceholder")}
                            />
                          </Field>
                          <Field label={t("workbench.ship.prBodyLabel")}>
                            <Textarea
                              rows={3}
                              value={prBody}
                              onChange={(e) => setPrBody(e.target.value)}
                              placeholder={t("workbench.ship.prBodyPlaceholder")}
                            />
                          </Field>
                          <label className="wb-tool-picker__option" style={{ borderTop: "none", padding: 0 }} htmlFor="wb-ship-pr-draft">
                            <Checkbox id="wb-ship-pr-draft" checked={prDraft} onCheckedChange={setPrDraft} />
                            <span>{t("workbench.ship.prDraft")}</span>
                          </label>
                          <code style={{ overflowWrap: "anywhere" }}>
                            {git.branch} @ {git.headCommit} → {git.remoteUrl}
                          </code>
                          <label className="wb-tool-picker__option" style={{ borderTop: "none", padding: 0 }} htmlFor="wb-ship-pr-confirm">
                            <Checkbox
                              id="wb-ship-pr-confirm"
                              checked={prConfirmed}
                              disabled={busy}
                              onCheckedChange={(checked) =>
                                setConfirmation(checked ? { action: "pr", target: targetKey } : null)
                              }
                            />
                            <span>{t("workbench.ship.prConfirmCheckbox")}</span>
                          </label>
                          <Button
                            size="sm"
                            variant="primary"
                            icon="pullRequest"
                            block
                            disabled={busy || !prTitle.trim() || !prConfirmed}
                            onClick={() => void handleCreatePr()}
                          >
                            {creatingPr ? t("workbench.ship.creatingPr") : t("workbench.ship.createPrAction")}
                          </Button>
                        </div>
                      )}
                    </>
                  )}
                </div>
              )}
            </>
          )}

        </section>
      )}
      {shipNotice && <Alert tone="neutral">{shipNotice}</Alert>}
      {bundleWarning && <Alert tone="danger">{bundleWarning}</Alert>}
      {shipErr && <Alert tone="danger">{shipErr}</Alert>}
    </>
  );
}
