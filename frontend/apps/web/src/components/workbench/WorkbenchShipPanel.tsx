import type {
  WorkbenchDesk,
  WorkbenchExternalIde,
  WorkbenchGitStatus,
  WorkbenchRepoBootstrap,
  WorkbenchSession,
  WorkbenchStagingBundle,
} from "@vortoone/client";
import { Alert, Button, Checkbox, Chip, Field, Icon, Input, Textarea } from "@vortoone/ui";
import { useCallback, useEffect, useState } from "react";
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
  const [loadingGit, setLoadingGit] = useState(false);
  const [commitMsg, setCommitMsg] = useState("");
  const [stageAll, setStageAll] = useState(true);
  const [committing, setCommitting] = useState(false);
  const [confirmPushOpen, setConfirmPushOpen] = useState(false);
  const [pushing, setPushing] = useState(false);

  const [prOpen, setPrOpen] = useState(false);
  const [prTitle, setPrTitle] = useState("");
  const [prBody, setPrBody] = useState("");
  const [prDraft, setPrDraft] = useState(false);
  const [prConfirmed, setPrConfirmed] = useState(false);
  const [creatingPr, setCreatingPr] = useState(false);

  const [shipNotice, setShipNotice] = useState<string | null>(null);
  const [shipErr, setShipErr] = useState<string | null>(null);

  const sessionDiffRev = session ? (diffRevision[session.id] ?? 0) : 0;

  const refreshGit = useCallback(async () => {
    if (!session?.worktree_path) {
      setGit(null);
      return;
    }
    setLoadingGit(true);
    try {
      const res = await client.getSessionGitStatus(session.id, { includePr: true });
      setGit(res.git);
    } catch {
      setGit(null);
    } finally {
      setLoadingGit(false);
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
    if (!session) return;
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
    if (!session || !commitMsg.trim()) return;
    setCommitting(true);
    setShipErr(null);
    setShipNotice(null);
    try {
      const res = await client.commitSessionGit(session.id, {
        message: commitMsg.trim(),
        stageAll,
      });
      setCommitMsg("");
      setShipNotice(
        t("workbench.ship.committedNotice", {
          count: res.committedCount,
          sha: res.headCommit.slice(0, 8),
        }),
      );
      await refreshGit();
      onShipped();
    } catch (err) {
      setShipErr(err instanceof Error ? err.message : String(err));
    } finally {
      setCommitting(false);
    }
  };

  const handleConfirmPush = async () => {
    if (!session || !git) return;
    setPushing(true);
    setShipErr(null);
    setShipNotice(null);
    try {
      const res = await client.pushSessionGit(session.id, {
        remote: git.remote || "origin",
        confirmed: true,
      });
      setConfirmPushOpen(false);
      setShipNotice(
        t("workbench.ship.pushedNotice", {
          branch: res.branch,
          remote: res.remote,
        }),
      );
      await refreshGit();
      onShipped();
    } catch (err) {
      setShipErr(err instanceof Error ? err.message : String(err));
    } finally {
      setPushing(false);
    }
  };

  const handleOpenPrForm = () => {
    if (!prTitle.trim()) setPrTitle(desk.title);
    if (!prBody.trim() && latestBundle?.summary) setPrBody(latestBundle.summary);
    setPrConfirmed(false);
    setPrOpen((v) => !v);
  };

  const handleCreatePr = async () => {
    if (!session || !prTitle.trim() || !prConfirmed) return;
    setCreatingPr(true);
    setShipErr(null);
    setShipNotice(null);
    try {
      const res = await client.createSessionPr(session.id, {
        title: prTitle.trim(),
        body: prBody.trim(),
        baseBranch: desk.base_branch || undefined,
        draft: prDraft,
        stagingBundleId: latestBundle?.id,
        confirmed: true,
      });
      setPrOpen(false);
      setPrConfirmed(false);
      setShipNotice(res.url ? `${t("workbench.ship.prCreatedNotice")}: ${res.url}` : t("workbench.ship.prCreatedNotice"));
      await refreshGit();
      onShipped();
    } catch (err) {
      setShipErr(err instanceof Error ? err.message : String(err));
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
                        {session && (
                          <Button
                            size="sm"
                            variant="primary"
                            icon="play"
                            disabled={runBusy}
                            onClick={() => void handleRunBootstrap()}
                          >
                            {runBusy ? t("workbench.bootstrap.runningSetup") : t("workbench.bootstrap.runSetup")}
                          </Button>
                        )}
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
      {session?.worktree_path && git && (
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
                <Checkbox id="wb-ship-stage-all" checked={stageAll} onCheckedChange={setStageAll} />
                <span>{t("workbench.ship.stageAll")}</span>
              </label>
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                <Button
                  size="sm"
                  variant="default"
                  icon="check"
                  disabled={committing || !commitMsg.trim() || !git.dirty}
                  onClick={() => void handleCommit()}
                >
                  {committing ? t("workbench.ship.committing") : t("workbench.ship.commitAction")}
                </Button>
                {git.remote && (
                  <Button
                    size="sm"
                    variant="ghost"
                    icon="upload"
                    disabled={pushing}
                    onClick={() => setConfirmPushOpen((v) => !v)}
                  >
                    {t("workbench.ship.pushAction")}
                  </Button>
                )}
              </div>

              {confirmPushOpen && git.remote && (
                <div className="wb-ship__confirm">
                  <span>
                    {t("workbench.ship.pushConfirmText", {
                      branch: git.branch,
                      remote: git.remote,
                    })}
                  </span>
                  <div style={{ display: "flex", gap: 6 }}>
                    <Button
                      size="sm"
                      variant="primary"
                      icon="upload"
                      disabled={pushing}
                      onClick={() => void handleConfirmPush()}
                    >
                      {pushing ? t("workbench.ship.pushing") : t("workbench.ship.confirmPush")}
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => setConfirmPushOpen(false)}>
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
              ) : (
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
                          <label className="wb-tool-picker__option" style={{ borderTop: "none", padding: 0 }} htmlFor="wb-ship-pr-confirm">
                            <Checkbox id="wb-ship-pr-confirm" checked={prConfirmed} onCheckedChange={setPrConfirmed} />
                            <span>{t("workbench.ship.prConfirmCheckbox")}</span>
                          </label>
                          <Button
                            size="sm"
                            variant="primary"
                            icon="pullRequest"
                            block
                            disabled={creatingPr || !prTitle.trim() || !prConfirmed}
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

          {shipNotice && <Alert tone="neutral">{shipNotice}</Alert>}
          {shipErr && <Alert tone="danger">{shipErr}</Alert>}
        </section>
      )}
    </>
  );
}
