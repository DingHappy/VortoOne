import type { WorkbenchDesk, WorkbenchSession, WorkbenchStagingBundle } from "@vortoone/client";
import { Alert, Button, Chip, Field, Icon, Input, Select, Textarea } from "@vortoone/ui";
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useWorkbench } from "./WorkbenchProvider";

export interface WorkbenchContextDrawerProps {
  desk: WorkbenchDesk;
  session: WorkbenchSession | null;
  onHandoverCreated: (session: WorkbenchSession) => void;
}

export function WorkbenchContextDrawer({ desk, session, onHandoverCreated }: WorkbenchContextDrawerProps) {
  const { t } = useTranslation();
  const { client, tools, policy } = useWorkbench();

  const handoverOptions = useMemo(
    () =>
      tools
        .filter((x) => x.tool_kind === "agent_cli" && x.policyAllowed && x.tool_id !== session?.tool_id)
        .map((x) => ({
          value: x.tool_id,
          label: x.name,
          description: x.status,
        })),
    [tools, session?.tool_id],
  );

  const [targetTool, setTargetTool] = useState<string>("");
  const [handoverNote, setHandoverNote] = useState("");
  const [handingOver, setHandingOver] = useState(false);
  const [handoverMsg, setHandoverMsg] = useState<string | null>(null);
  const [handoverErr, setHandoverErr] = useState<string | null>(null);

  const [summary, setSummary] = useState("");
  const [verifyCmd, setVerifyCmd] = useState("");
  const [generating, setGenerating] = useState(false);
  const [bundle, setBundle] = useState<WorkbenchStagingBundle | null>(null);
  const [stagingErr, setStagingErr] = useState<string | null>(null);

  const chosenHandoverTool = handoverOptions.some((o) => o.value === targetTool)
    ? targetTool
    : (handoverOptions[0]?.value ?? "");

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

  const handleGenerateBundle = async () => {
    setGenerating(true);
    setStagingErr(null);
    try {
      const res = await client.createStagingBundle(desk.id, {
        sourceSessionId: session?.id,
        summary: summary.trim() || desk.title,
        verifyCommand: verifyCmd.trim() || undefined,
      });
      setBundle(res.bundle);
    } catch (err) {
      setStagingErr(err instanceof Error ? err.message : String(err));
    } finally {
      setGenerating(false);
    }
  };

  const modelModeLabel =
    policy?.models.mode === "enterprise_gateway"
      ? t("workbench.drawer.modeGateway")
      : policy?.models.mode === "enterprise_or_byos"
        ? t("workbench.drawer.modeByos")
        : t("workbench.drawer.modeLocal");

  return (
    <aside className="wb-drawer" aria-label={t("workbench.tabs.drawerToggle")}>
      {/* 1. Worktree & Multi-Engine Handover */}
      <section className="wb-drawer__card">
        <h3 className="wb-drawer__title">
          <Icon name="gitPull" size={16} />
          <span>{t("workbench.drawer.worktreeTitle")}</span>
        </h3>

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

      {/* 2. Enterprise Policy Envelope */}
      {policy && (
        <section className="wb-drawer__card">
          <h3 className="wb-drawer__title">
            <Icon name="shield" size={16} />
            <span>{t("workbench.drawer.policyTitle")}</span>
          </h3>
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
        </section>
      )}

      {/* 3. Staged Delivery Bundle (Personal -> Enterprise one-way bridge) */}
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
        <Field label={t("workbench.drawer.verifyCmdLabel")}>
          <Input
            value={verifyCmd}
            onChange={(e) => setVerifyCmd(e.target.value)}
            placeholder={t("workbench.drawer.verifyCmdPlaceholder")}
          />
        </Field>

        {stagingErr && <Alert tone="danger">{stagingErr}</Alert>}

        <Button variant="primary" size="sm" block disabled={generating} onClick={() => void handleGenerateBundle()}>
          {generating ? t("workbench.drawer.generatingBundle") : t("workbench.drawer.generateBundle")}
        </Button>

        {bundle && (
          <div style={{ display: "flex", flexDirection: "column", gap: "var(--space-2)", marginTop: "var(--space-1)" }}>
            <div className="wb-kv">
              <strong>{t("workbench.drawer.bundleReady")}</strong>
              {bundle.diff_stat && (
                <span>
                  <span className="wb-diff__add">+{bundle.diff_stat.additions}</span>{" "}
                  <span className="wb-diff__del">-{bundle.diff_stat.deletions}</span> ({bundle.diff_stat.files})
                </span>
              )}
            </div>
            {bundle.evidence.map((ev) => (
              <div key={ev.evidence_id} style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <Chip tone={ev.verdict === "passed" ? "done" : ev.verdict === "failed" ? "waiting" : "neutral"}>
                  {ev.verdict === "passed"
                    ? t("workbench.drawer.verifyPassed")
                    : t("workbench.drawer.verifyFailed", { code: ev.exit_code ?? -1 })}
                </Chip>
                {ev.summary && <pre className="wb-staging__out">{ev.summary}</pre>}
              </div>
            ))}
            <Button variant="ghost" size="sm" block disabled>
              {t("workbench.drawer.submitPhase2")}
            </Button>
          </div>
        )}
      </section>
    </aside>
  );
}
