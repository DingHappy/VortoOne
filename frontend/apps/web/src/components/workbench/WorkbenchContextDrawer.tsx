import type {
  WorkbenchAuditEntry,
  WorkbenchDesk,
  WorkbenchEnterpriseLink,
  WorkbenchManagedWorktree,
  WorkbenchModelPolicyMode,
  WorkbenchSession,
  WorkbenchStagingBundle,
} from "@vortoone/client";
import { useMe } from "@vortoone/client";
import { Alert, Button, Checkbox, Chip, Field, Icon, Input, Select, Textarea } from "@vortoone/ui";
import { useNavigate } from "@tanstack/react-router";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { rememberSpace, resolveEnterpriseOrgId } from "@/lib/space-mode";
import { STORAGE_KEYS, storage } from "@/lib/storage";
import { useWorkbench } from "./WorkbenchProvider";
import { WorkbenchShipPanel } from "./WorkbenchShipPanel";

export interface WorkbenchContextDrawerProps {
  desk: WorkbenchDesk;
  session: WorkbenchSession | null;
  onHandoverCreated: (session: WorkbenchSession) => void;
}

export function WorkbenchContextDrawer({ desk, session, onHandoverCreated }: WorkbenchContextDrawerProps) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const me = useMe().data;
  const { client, toolsByHost, policy, canEditPolicy, enterpriseWork, savePolicy, refreshEnterpriseWork } = useWorkbench();
  const tools = toolsByHost[desk.execution_host];

  const resolvedOrgId = resolveEnterpriseOrgId(me, storage.get(STORAGE_KEYS.lastOrg));
  const navOrgId = (desk.org_id && desk.org_id !== "local" ? desk.org_id : null) ?? resolvedOrgId;
  const orgId = navOrgId ?? "local";

  const handoverOptions = useMemo(
    () =>
      tools
        .filter((x) => x.tool_kind === "agent_cli" && x.policyAllowed && x.status === "ready" && x.tool_id !== session?.tool_id)
        .map((x) => ({
          value: x.tool_id,
          label: x.name,
          description: t("workbench.tabs.toolReady"),
        })),
    [tools, session?.tool_id, t],
  );

  // Handover state
  const [targetTool, setTargetTool] = useState<string>("");
  const [handoverNote, setHandoverNote] = useState("");
  const [handingOver, setHandingOver] = useState(false);
  const [handoverMsg, setHandoverMsg] = useState<string | null>(null);
  const [handoverErr, setHandoverErr] = useState<string | null>(null);

  // Linked enterprise context, managed worktrees & staging bundles
  const [links, setLinks] = useState<WorkbenchEnterpriseLink[]>([]);
  const [worktrees, setWorktrees] = useState<WorkbenchManagedWorktree[]>([]);
  const [pruningWorktrees, setPruningWorktrees] = useState(false);
  const [pruneMsg, setPruneMsg] = useState<string | null>(null);
  const [bundles, setBundles] = useState<WorkbenchStagingBundle[]>([]);
  const [summary, setSummary] = useState("");
  const [verifyCmd, setVerifyCmd] = useState("");
  const [generating, setGenerating] = useState(false);
  const [stagingErr, setStagingErr] = useState<string | null>(null);

  // Push to Enterprise state
  const [targetWorkId, setTargetWorkId] = useState<string>(desk.linked_work_id ?? "");
  const [moveToReview, setMoveToReview] = useState(true);
  const [pushingBundleId, setPushingBundleId] = useState<string | null>(null);
  const [pushNotice, setPushNotice] = useState<string | null>(null);

  // Inline Policy Admin editor & Audit preview state
  const [editingPolicy, setEditingPolicy] = useState(false);
  const [auditEntries, setAuditEntries] = useState<WorkbenchAuditEntry[]>([]);
  const [showAudit, setShowAudit] = useState(false);
  const [draftMode, setDraftMode] = useState<WorkbenchModelPolicyMode>(policy?.models.mode ?? "local_default");
  const [draftProvider, setDraftProvider] = useState(policy?.models.allowedProviders[0] ?? "company-gateway");
  const [draftTaint, setDraftTaint] = useState(policy?.security.enforceTaintTracking ?? true);
  const [draftSandbox, setDraftSandbox] = useState(policy?.security.sandboxRequired ?? false);
  const [savingPolicy, setSavingPolicy] = useState(false);
  const [policyFeedback, setPolicyFeedback] = useState<string | null>(null);
  const [policyErr, setPolicyErr] = useState<string | null>(null);

  const loadDeskArtifacts = useCallback(async () => {
    try {
      const [linksRes, bundlesRes, worktreesRes, auditRes] = await Promise.all([
        client.listDeskLinks(desk.id),
        client.listStagingBundles(desk.id),
        desk.kind === "code" && desk.execution_host === "local_sidecar"
          ? client.listDeskWorktrees(desk.id).catch(() => ({ worktrees: [] }))
          : Promise.resolve({ worktrees: [] }),
        canEditPolicy ? client.listAudit({ orgId, limit: 6 }).catch(() => null) : Promise.resolve(null),
      ]);
      setLinks(linksRes.links);
      setBundles(bundlesRes.bundles);
      setWorktrees(worktreesRes.worktrees);
      if (auditRes) setAuditEntries(auditRes.items);
    } catch {
      // Non-fatal on transient errors.
    }
  }, [client, desk.id, desk.kind, desk.execution_host, canEditPolicy, orgId]);

  const handlePruneOrphans = async () => {
    setPruningWorktrees(true);
    setPruneMsg(null);
    try {
      const res = await client.pruneDeskWorktrees(desk.id, { deleteBranches: false, force: false });
      setPruneMsg(
        t("workbench.drawer.prunedResult", {
          removed: res.removed.length,
          skipped: res.skippedDirty.length,
        }),
      );
      await loadDeskArtifacts();
    } catch (err) {
      setHandoverErr(err instanceof Error ? err.message : String(err));
    } finally {
      setPruningWorktrees(false);
    }
  };

  useEffect(() => {
    setTargetWorkId(desk.linked_work_id ?? "");
    setPushNotice(null);
    void loadDeskArtifacts();
  }, [desk.id, desk.linked_work_id, loadDeskArtifacts]);

  useEffect(() => {
    if (!policy) return;
    setDraftMode(policy.models.mode);
    if (policy.models.allowedProviders[0]) setDraftProvider(policy.models.allowedProviders[0]);
    setDraftTaint(policy.security.enforceTaintTracking);
    setDraftSandbox(policy.security.sandboxRequired);
  }, [policy]);

  const chosenHandoverTool = handoverOptions.some((o) => o.value === targetTool)
    ? targetTool
    : (handoverOptions[0]?.value ?? "");

  const workSelectOptions = useMemo(
    () =>
      enterpriseWork.filter(w => w.orgId === orgId && w.status !== "done" && w.status !== "canceled").map((w) => ({
        value: w.id,
        label: `#${w.number} ${w.title}`,
        description: w.status,
      })),
    [enterpriseWork, orgId],
  );

  const effectiveTargetWorkId = workSelectOptions.find(o => o.value === targetWorkId)?.value ?? "";

  const handleHandover = async () => {
    if (!session || !chosenHandoverTool) return;
    setHandingOver(true);
    setHandoverErr(null);
    setHandoverMsg(null);
    try {
      const res = await client.handoverSession(session.id, {
        targetToolId: chosenHandoverTool,
        note: handoverNote.trim(),
      });
      setHandoverNote("");
      const label = handoverOptions.find((o) => o.value === chosenHandoverTool)?.label ?? chosenHandoverTool;
      setHandoverMsg(t("workbench.drawer.handoverDone", { tool: label }));
      onHandoverCreated(res.session);
    } catch (err) {
      setHandoverErr(err instanceof Error ? err.message : String(err));
    } finally {
      setHandingOver(false);
    }
  };

  const handleSavePolicy = async () => {
    if (!policy) return;
    setSavingPolicy(true);
    setPolicyErr(null);
    setPolicyFeedback(null);
    try {
      const providers =
        draftMode === "enterprise_gateway"
          ? [draftProvider.trim() || "company-gateway"]
          : draftMode === "enterprise_or_byos" && draftProvider.trim()
            ? [draftProvider.trim()]
            : [];
      const updated = await savePolicy(
        {
          ...policy,
          models: {
            ...policy.models,
            mode: draftMode,
            allowedProviders: providers,
          },
          security: {
            ...policy.security,
            enforceTaintTracking: draftTaint,
            sandboxRequired: draftSandbox,
          },
        },
        orgId,
      );
      setPolicyFeedback(t("workbench.drawer.policySaved", { rev: updated.revision }));
      setEditingPolicy(false);
      void loadDeskArtifacts();
    } catch (err) {
      setPolicyErr(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingPolicy(false);
    }
  };

  const handleGenerateBundle = async () => {
    setGenerating(true);
    setStagingErr(null);
    setPushNotice(null);
    try {
      const res = await client.createStagingBundle(desk.id, {
        sourceSessionId: session?.id,
        summary: summary.trim() || desk.title,
        verifyCommand: desk.execution_host === "server_hosted" ? undefined : verifyCmd.trim() || undefined,
      });
      setBundles((prev) => [res.bundle, ...prev.filter((b) => b.id !== res.bundle.id)]);
    } catch (err) {
      setStagingErr(err instanceof Error ? err.message : String(err));
    } finally {
      setGenerating(false);
    }
  };

  const handlePushBundle = async (bundleId: string) => {
    if (!effectiveTargetWorkId) return;
    setPushingBundleId(bundleId);
    setStagingErr(null);
    setPushNotice(null);
    try {
      const pushed = await client.pushStagingBundle(desk.id, bundleId, {
        targetWorkId: effectiveTargetWorkId,
        moveToReview,
      });
      setBundles((prev) => prev.map((b) => (b.id === bundleId ? pushed.bundle : b)));
      setPushNotice(t("workbench.drawer.pushedRef", { ref: pushed.pushedRef }));
      await Promise.all([refreshEnterpriseWork(), loadDeskArtifacts()]);
    } catch (err) {
      setStagingErr(err instanceof Error ? err.message : String(err));
    } finally {
      setPushingBundleId(null);
    }
  };

  const modelModeLabel =
    policy?.models.mode === "enterprise_gateway"
      ? t("workbench.drawer.modeGateway")
      : policy?.models.mode === "enterprise_or_byos"
        ? t("workbench.drawer.modeByos")
        : t("workbench.drawer.modeLocal");

  const currentTool = tools.find((tool) => tool.tool_id === session?.tool_id)?.name ?? session?.tool_id;
  const localCode = desk.kind === "code" && desk.execution_host === "local_sidecar" && client.localAvailable;
  const latestBundle = bundles.find((bundle) => bundle.source_session_id === (session?.id ?? null));

  return (
    <aside className="wb-drawer" aria-label={t("workbench.tabs.drawerToggle")}>
      {/* 0. Pulled Enterprise Context */}
      {links.length > 0 && (
        <section className="wb-drawer__card">
          <h3 className="wb-drawer__title">
            <Icon name="issues" size={16} />
            <span>{t("workbench.drawer.linkedWorkTitle")}</span>
          </h3>
          {links.map((lnk) => {
            const snapNum = typeof lnk.snapshot.number === "number" ? lnk.snapshot.number : null;
            return (
              <div key={lnk.id} className="wb-kv">
                <span className="wb-kv__v" style={{ textAlign: "left" }} title={lnk.title}>
                  {lnk.title}
                </span>
                {snapNum !== null && navOrgId && (
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => {
                      rememberSpace("enterprise");
                      void navigate({
                        to: "/org/$orgId/issues/$number",
                        params: { orgId: navOrgId, number: String(snapNum) },
                      });
                    }}
                  >
                    {t("workbench.drawer.openInEnterprise")}
                  </Button>
                )}
              </div>
            );
          })}
          {desk.execution_host === "local_sidecar" && (
            <p className="wb-rail__card-hint" style={{ marginTop: "var(--space-1)" }}>
              {t("workbench.drawer.bridgeIsolatedHint")}
            </p>
          )}
        </section>
      )}

      {(session || localCode) && (
      <section className="wb-drawer__card">
        <h3 className="wb-drawer__title">
          <Icon name={localCode ? "gitPull" : "message"} size={16} />
          <span>{t(localCode ? "workbench.drawer.worktreeTitle" : "workbench.drawer.currentSession")}</span>
        </h3>
        {session && (
          <div className="wb-drawer__session" title={session.title}>
            {session.title}{currentTool !== session.title && " · " + currentTool}
          </div>
        )}

        {localCode && <>
        <div className="wb-kv">
          <span className="wb-kv__k">{t("workbench.drawer.branch")}</span>
          <span className="wb-kv__v">{session?.worktree_branch || desk.base_branch || "—"}</span>
        </div>
        <div className="wb-kv">
          <span className="wb-kv__k">{t("workbench.drawer.worktreePath")}</span>
          <span className="wb-kv__v" title={session?.worktree_path || desk.working_dir}>
            {session?.worktree_path || desk.working_dir || "—"}
          </span>
        </div>
        <div className="wb-kv">
          <span className="wb-kv__k">{t("workbench.drawer.baseCommit")}</span>
          <span className="wb-kv__v">{session?.base_commit ? session.base_commit.slice(0, 10) : "—"}</span>
        </div>

        {worktrees.length > 0 && (
          <div
            style={{
              borderTop: "1px solid var(--line)",
              paddingTop: "var(--space-2)",
              display: "flex",
              flexDirection: "column",
              gap: "var(--space-2)",
            }}
          >
            <div className="wb-kv">
              <span className="wb-kv__k">{t("workbench.drawer.worktreesHeading")}</span>
              <span className="wb-kv__v">{worktrees.length}</span>
            </div>
            {worktrees.map((wt) => {
              const changed = (wt.staged ?? 0) + (wt.unstaged ?? 0) + (wt.untracked ?? 0);
              return (
                <div key={wt.worktree_id} className="wb-kv" style={{ gap: 6, flexWrap: "wrap" }}>
                  <code
                    style={{
                      fontSize: "var(--text-xs)",
                      fontFamily: "var(--font-mono)",
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                    }}
                    title={wt.worktree_path}
                  >
                    {wt.branch || wt.worktree_id}
                  </code>
                  <div style={{ display: "flex", gap: 4 }}>
                    <Chip tone={wt.dirty ? "waiting" : "done"}>
                      {wt.dirty
                        ? t("workbench.drawer.worktreeDirty", { count: Math.max(1, changed) })
                        : t("workbench.drawer.worktreeClean")}
                    </Chip>
                    {wt.orphaned && <Chip tone="neutral">{t("workbench.drawer.worktreeOrphan")}</Chip>}
                  </div>
                </div>
              );
            })}
            {pruneMsg && <Alert tone="neutral">{pruneMsg}</Alert>}
            {worktrees.some((wt) => wt.orphaned) && (
              <Button
                variant="ghost"
                size="sm"
                icon="trash"
                block
                disabled={pruningWorktrees}
                onClick={() => void handlePruneOrphans()}
              >
                {pruningWorktrees
                  ? t("workbench.drawer.pruningOrphans")
                  : t("workbench.drawer.pruneOrphans", {
                      count: worktrees.filter((wt) => wt.orphaned).length,
                    })}
              </Button>
            )}
          </div>
        )}

        </>}

        {session && handoverOptions.length > 0 && (
          <>
            <div style={{ borderTop: "1px solid var(--line)", paddingTop: "var(--space-2)" }}>
              <Field label={t("workbench.drawer.handoverTarget")}>
                <Select
                  value={chosenHandoverTool}
                  onValueChange={setTargetTool}
                  options={handoverOptions}
                  size="sm"
                  aria-label={t("workbench.drawer.handoverTarget")}
                />
              </Field>
            </div>
            <Field label={t("workbench.drawer.handoverNote")}>
              <Input
                value={handoverNote}
                onChange={(e) => setHandoverNote(e.target.value)}
                placeholder={t("workbench.drawer.handoverNotePlaceholder")}
              />
            </Field>
            {handoverErr && <Alert tone="danger">{handoverErr}</Alert>}
            {handoverMsg && <Alert tone="neutral">{handoverMsg}</Alert>}
            <Button
              size="sm"
              icon="swap"
              block
              disabled={handingOver || !chosenHandoverTool}
              onClick={() => void handleHandover()}
            >
              {t("workbench.drawer.handoverAction")}
            </Button>
          </>
        )}
      </section>
      )}

      {/* 1.5 Phase 8: External IDE, Worktree Bootstrap (vorto.yaml/orca.yaml) & GitOps Ship */}
      {localCode && (
        <WorkbenchShipPanel
          desk={desk}
          session={session}
          latestBundle={latestBundle}
          onShipped={() => void loadDeskArtifacts()}
        />
      )}

      {/* 2. Enterprise Policy Envelope (live read + admin config) */}
      {policy && (
        <details className="wb-policy">
          <summary className="wb-drawer__title">
            <Icon name="shield" size={16} />
            <span>{t("workbench.drawer.policyTitle")}</span>
            <Chip tone="neutral">{t("workbench.drawer.policyRevision", { rev: policy.revision })}</Chip>
            <Icon name="chevronDown" size={14} />
          </summary>
          <div className="wb-policy__body">
          <div className="wb-kv">
            <span className="wb-kv__k">{t("workbench.drawer.modelMode")}</span>
            <span className="wb-kv__v">{modelModeLabel}</span>
          </div>
          <div className="wb-kv">
            <span className="wb-kv__k">{t("workbench.drawer.taintTracking")}</span>
            <Chip tone={policy.security.enforceTaintTracking ? "done" : "neutral"}>
              {policy.security.enforceTaintTracking
                ? t("workbench.drawer.enabled")
                : t("workbench.drawer.disabled")}
            </Chip>
          </div>
          <div className="wb-kv">
            <span className="wb-kv__k">{t("workbench.drawer.sandbox")}</span>
            <Chip tone={policy.security.sandboxRequired ? "done" : "neutral"}>
              {policy.security.sandboxRequired ? t("workbench.drawer.enabled") : t("workbench.drawer.disabled")}
            </Chip>
          </div>
          <div className="wb-kv">
            <span className="wb-kv__k">{t("workbench.drawer.auditDlp")}</span>
            <span className="wb-kv__v">
              {policy.audit.reportMetadataOnly ? t("workbench.drawer.auditMetadataOnly") : "Full"}
            </span>
          </div>

          {policyFeedback && <Alert tone="neutral">{policyFeedback}</Alert>}
          {policyErr && <Alert tone="danger">{policyErr}</Alert>}

          {canEditPolicy && !editingPolicy && (
            <>
              <Button variant="ghost" size="sm" icon="cog" block onClick={() => setEditingPolicy(true)}>
                {t("workbench.drawer.policyEditTitle")}
              </Button>
              <div style={{ display: "flex", gap: "var(--space-2)", flexWrap: "wrap" }}>
                <Button variant="ghost" size="sm" icon="download" asChild>
                  <a href={client.exportAuditUrl("jsonl", orgId)} download="workbench-audit.jsonl">
                    {t("workbench.drawer.exportAuditJsonl")}
                  </a>
                </Button>
                <Button variant="ghost" size="sm" icon="download" asChild>
                  <a href={client.exportAuditUrl("csv", orgId)} download="workbench-audit.csv">
                    {t("workbench.drawer.exportAuditCsv")}
                  </a>
                </Button>
                <Button variant="ghost" size="sm" icon="list" onClick={() => setShowAudit((v) => !v)}>
                  {t("workbench.drawer.recentAudit")} ({auditEntries.length})
                </Button>
              </div>
              {showAudit && (
                <div className="wb-audit-list">
                  {auditEntries.length === 0 ? (
                    <span className="wb-rail__card-hint">{t("workbench.drawer.noAudit")}</span>
                  ) : (
                    auditEntries.map((entry) => (
                      <div key={entry.id} className="wb-audit-row">
                        <code>{entry.action}</code>
                        <span>{entry.resource_ref || entry.desk_id || "—"}</span>
                      </div>
                    ))
                  )}
                </div>
              )}
            </>
          )}

          {canEditPolicy && editingPolicy && (
            <div style={{ display: "flex", flexDirection: "column", gap: "var(--space-2)", borderTop: "1px solid var(--line)", paddingTop: "var(--space-2)" }}>
              <Field label={t("workbench.drawer.modelMode")}>
                <Select<WorkbenchModelPolicyMode>
                  value={draftMode}
                  onValueChange={setDraftMode}
                  size="sm"
                  aria-label={t("workbench.drawer.modelMode")}
                  options={[
                    { value: "local_default", label: t("workbench.drawer.modeLocal") },
                    { value: "enterprise_or_byos", label: t("workbench.drawer.modeByos") },
                    { value: "enterprise_gateway", label: t("workbench.drawer.modeGateway") },
                  ]}
                />
              </Field>
              {draftMode !== "local_default" && (
                <Field label={t("workbench.drawer.policyGatewayProvider")}>
                  <Input value={draftProvider} onChange={(e) => setDraftProvider(e.target.value)} />
                </Field>
              )}
              <label className="wb-tool-picker__option" style={{ borderTop: "none", padding: 0 }} htmlFor="wb-pol-taint">
                <Checkbox id="wb-pol-taint" checked={draftTaint} onCheckedChange={setDraftTaint} />
                <span>{t("workbench.drawer.taintTracking")}</span>
              </label>
              <label className="wb-tool-picker__option" style={{ borderTop: "none", padding: 0 }} htmlFor="wb-pol-sbx">
                <Checkbox id="wb-pol-sbx" checked={draftSandbox} onCheckedChange={setDraftSandbox} />
                <span>{t("workbench.drawer.sandbox")}</span>
              </label>
              <div style={{ display: "flex", gap: "var(--space-2)" }}>
                <Button variant="ghost" size="sm" onClick={() => setEditingPolicy(false)}>
                  {t("workbench.diff.cancel")}
                </Button>
                <Button variant="primary" size="sm" disabled={savingPolicy} onClick={() => void handleSavePolicy()}>
                  {savingPolicy ? t("workbench.drawer.policySaving") : t("workbench.drawer.policySave")}
                </Button>
              </div>
            </div>
          )}
          </div>
        </details>
      )}

      {/* 3. Staged Delivery Bundle + One-Way Push to Enterprise Work */}
      <section className="wb-drawer__card">
        <h3 className="wb-drawer__title">
          <Icon name="upload" size={16} />
          <span>{t("workbench.drawer.stagingTitle")}</span>
        </h3>
        <p className="wb-rail__card-hint">{t("workbench.drawer.stagingHint")}</p>

        <Field label={t("workbench.drawer.summaryLabel")}>
          <Textarea
            value={summary}
            onChange={(e) => setSummary(e.target.value)}
            placeholder={t("workbench.drawer.summaryPlaceholder")}
            rows={2}
          />
        </Field>
        {desk.execution_host !== "server_hosted" && (
          <Field label={t("workbench.drawer.verifyCmdLabel")}>
            <Input
              value={verifyCmd}
              onChange={(e) => setVerifyCmd(e.target.value)}
              placeholder={t("workbench.drawer.verifyCmdPlaceholder")}
            />
          </Field>
        )}

        {stagingErr && <Alert tone="danger">{stagingErr}</Alert>}
        {pushNotice && <Alert tone="neutral">{pushNotice}</Alert>}

        <Button variant="default" size="sm" block disabled={generating} onClick={() => void handleGenerateBundle()}>
          {generating ? t("workbench.drawer.generatingBundle") : t("workbench.drawer.generateBundle")}
        </Button>

        {latestBundle && (
          <div style={{ display: "flex", flexDirection: "column", gap: "var(--space-2)", borderTop: "1px solid var(--line)", paddingTop: "var(--space-2)" }}>
            <div className="wb-kv">
              <strong>
                {latestBundle.push_state === "pushed_enterprise"
                  ? t("workbench.drawer.pushedBadge")
                  : t("workbench.drawer.bundleReady")}
              </strong>
              {latestBundle.diff_stat && (
                <span>
                  <span className="wb-diff__add">+{latestBundle.diff_stat.additions}</span>{" "}
                  <span className="wb-diff__del">-{latestBundle.diff_stat.deletions}</span> ({latestBundle.diff_stat.files})
                </span>
              )}
            </div>
            {latestBundle.evidence.length === 0 && <Chip tone="neutral">{t("workbench.drawer.noVerification")}</Chip>}
            {latestBundle.evidence.map((ev) => (
              <div key={ev.evidence_id} style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <Chip tone={ev.verdict === "passed" ? "done" : ev.verdict === "failed" ? "waiting" : "neutral"}>
                  {ev.verdict === "passed"
                    ? t("workbench.drawer.verifyPassed")
                    : t("workbench.drawer.verifyFailed", { code: ev.exit_code ?? -1 })}
                </Chip>
                {ev.summary && <pre className="wb-staging__out">{ev.summary}</pre>}
              </div>
            ))}

            {workSelectOptions.length > 0 && (
              <Field label={t("workbench.drawer.pushTargetLabel")}>
                <Select
                  value={effectiveTargetWorkId}
                  onValueChange={setTargetWorkId}
                  options={workSelectOptions}
                  size="sm"
                  aria-label={t("workbench.drawer.pushTargetLabel")}
                />
              </Field>
            )}
            <label className="wb-tool-picker__option" style={{ borderTop: "none", padding: 0 }} htmlFor="wb-push-review">
              <Checkbox id="wb-push-review" checked={moveToReview} onCheckedChange={setMoveToReview} />
              <span>{t("workbench.drawer.pushMoveReview")}</span>
            </label>
            <Button
              variant="primary"
              size="sm"
              icon="upload"
              block
              disabled={!effectiveTargetWorkId || pushingBundleId === latestBundle.id}
              onClick={() => void handlePushBundle(latestBundle.id)}
            >
              {pushingBundleId === latestBundle.id
                ? t("workbench.drawer.pushing")
                : t("workbench.drawer.pushAction")}
            </Button>
          </div>
        )}
      </section>
    </aside>
  );
}
