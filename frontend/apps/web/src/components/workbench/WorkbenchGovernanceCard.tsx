import { createWorkbenchClient, type WorkbenchAdminOverview } from "@vortoone/client";
import { Alert, Button, Card, CardHeader, Chip, SettingNote } from "@vortoone/ui";
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

export interface WorkbenchGovernanceCardProps {
  orgId: string;
}

/**
 * Owner-only Personal Workbench Governance & Usage Dashboard (ADR-043 Phase 4).
 * Displays metadata-only adoption, local vs hosted desk mix, verified enterprise deliveries,
 * member activity, active policy revision, and local CLI quota probes.
 */
export function WorkbenchGovernanceCard({ orgId }: WorkbenchGovernanceCardProps) {
  const { t, i18n } = useTranslation();
  const [data, setData] = useState<WorkbenchAdminOverview | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const client = createWorkbenchClient({ enterpriseOrigin: "" });

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const overview = await createWorkbenchClient({ enterpriseOrigin: "" }).getAdminOverview({
        orgId,
        days: 30,
      });
      setData(overview);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [orgId]);

  useEffect(() => {
    void load();
  }, [load]);

  const policyModeLabel =
    data?.policy.modelMode === "enterprise_gateway"
      ? t("workbench.drawer.modeGateway")
      : data?.policy.modelMode === "enterprise_or_byos"
        ? t("workbench.drawer.modeByos")
        : t("workbench.drawer.modeLocal");

  const maxToolCount = Math.max(1, ...(data?.byTool.map((row) => row.sessionCount) ?? [1]));

  const formatTimestamp = (ts: number) => {
    if (!ts) return "—";
    try {
      return new Intl.DateTimeFormat(i18n.language, {
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      }).format(new Date(ts * 1000));
    } catch {
      return "—";
    }
  };

  return (
    <Card aria-labelledby="sec-wb-governance" style={{ marginTop: "var(--space-5)" }}>
      <CardHeader
        id="sec-wb-governance"
        icon="shield"
        title={t("workbench.governance.title")}
        subtitle={t("workbench.governance.subtitle", { days: data?.windowDays ?? 30 })}
        action={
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
            <Button variant="default" size="sm" disabled={loading} onClick={() => void load()}>
              {t("workbench.governance.refresh")}
            </Button>
          </div>
        }
      />

      <div style={{ display: "flex", flexDirection: "column", gap: "var(--space-4)", padding: "0 var(--space-4) var(--space-4)" }}>
        <SettingNote icon="shield">{t("workbench.governance.privacyNote")}</SettingNote>

        {error && <Alert tone="danger">{error}</Alert>}

        {data && (
          <>
            {/* 4 KPI summary cards */}
            <div
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))",
                gap: "var(--space-3)",
              }}
            >
              <div
                style={{
                  padding: "var(--space-3)",
                  borderRadius: "var(--radius-md)",
                  border: "1px solid var(--line)",
                  background: "var(--sunken)",
                }}
              >
                <div style={{ fontSize: "var(--text-xs)", color: "var(--muted)" }}>
                  {t("workbench.governance.kpiDesks")}
                </div>
                <div style={{ fontSize: "var(--text-xl)", fontWeight: 600, marginTop: 4 }}>
                  {data.totals.activeDesks} / {data.totals.desks}
                </div>
                <div style={{ fontSize: "var(--text-xs)", color: "var(--muted)", marginTop: 2 }}>
                  {t("workbench.governance.kpiDesksSub", {
                    local: data.totals.localDesks,
                    hosted: data.totals.hostedDesks,
                  })}
                </div>
              </div>

              <div
                style={{
                  padding: "var(--space-3)",
                  borderRadius: "var(--radius-md)",
                  border: "1px solid var(--line)",
                  background: "var(--sunken)",
                }}
              >
                <div style={{ fontSize: "var(--text-xs)", color: "var(--muted)" }}>
                  {t("workbench.governance.kpiSessions")}
                </div>
                <div style={{ fontSize: "var(--text-xl)", fontWeight: 600, marginTop: 4 }}>
                  {data.totals.sessions}
                </div>
                <div style={{ fontSize: "var(--text-xs)", color: "var(--muted)", marginTop: 2 }}>
                  {t("workbench.governance.kpiSessionsSub", { active: data.totals.activeSessions })}
                </div>
              </div>

              <div
                style={{
                  padding: "var(--space-3)",
                  borderRadius: "var(--radius-md)",
                  border: "1px solid var(--line)",
                  background: "var(--sunken)",
                }}
              >
                <div style={{ fontSize: "var(--text-xs)", color: "var(--muted)" }}>
                  {t("workbench.governance.kpiPushes")}
                </div>
                <div style={{ fontSize: "var(--text-xl)", fontWeight: 600, marginTop: 4 }}>
                  {data.totals.pushedBundles}
                </div>
                <div style={{ fontSize: "var(--text-xs)", color: "var(--muted)", marginTop: 2 }}>
                  {t("workbench.governance.kpiPushesSub", {
                    pulls: data.totals.pullCount,
                    pushes: data.totals.pushCount,
                  })}
                </div>
              </div>

              <div
                style={{
                  padding: "var(--space-3)",
                  borderRadius: "var(--radius-md)",
                  border: "1px solid var(--line)",
                  background: "var(--sunken)",
                }}
              >
                <div style={{ fontSize: "var(--text-xs)", color: "var(--muted)" }}>
                  {t("workbench.governance.kpiPolicy")}
                </div>
                <div style={{ fontSize: "var(--text-base)", fontWeight: 600, marginTop: 6 }}>
                  {policyModeLabel}
                </div>
                <div style={{ fontSize: "var(--text-xs)", color: "var(--muted)", marginTop: 4 }}>
                  {t("workbench.governance.kpiPolicySub", {
                    rev: data.policy.revision,
                    mode: data.policy.enforceTaintTracking
                      ? t("workbench.drawer.taintTracking")
                      : t("workbench.drawer.disabled"),
                  })}
                </div>
              </div>
            </div>

            {/* Tool adoption breakdown */}
            <div style={{ display: "flex", flexDirection: "column", gap: "var(--space-2)" }}>
              <strong style={{ fontSize: "var(--text-sm)" }}>{t("workbench.governance.toolsHeading")}</strong>
              {data.byTool.length === 0 ? (
                <span style={{ fontSize: "var(--text-xs)", color: "var(--muted)" }}>
                  {t("workbench.governance.toolsEmpty")}
                </span>
              ) : (
                data.byTool.map((row) => (
                  <div
                    key={`${row.toolId}-${row.toolKind}`}
                    style={{ display: "flex", alignItems: "center", gap: "var(--space-3)", fontSize: "var(--text-xs)" }}
                  >
                    <code style={{ width: 120, fontFamily: "var(--font-mono)", flexShrink: 0 }}>{row.toolId}</code>
                    <div
                      style={{
                        flex: 1,
                        height: 8,
                        borderRadius: "var(--radius-sm)",
                        background: "var(--sunken)",
                        overflow: "hidden",
                        border: "1px solid var(--line)",
                      }}
                    >
                      <div
                        style={{
                          width: `${Math.max(8, Math.round((row.sessionCount / maxToolCount) * 100))}%`,
                          height: "100%",
                          background: "var(--accent)",
                        }}
                      />
                    </div>
                    <span style={{ minWidth: 72, textAlign: "right", fontVariantNumeric: "tabular-nums" }}>
                      {row.sessionCount}
                      {row.activeCount > 0 ? ` (${row.activeCount})` : ""}
                    </span>
                  </div>
                ))
              )}
            </div>

            {/* Per-member workbench activity */}
            <div style={{ display: "flex", flexDirection: "column", gap: "var(--space-2)" }}>
              <strong style={{ fontSize: "var(--text-sm)" }}>{t("workbench.governance.membersHeading")}</strong>
              {data.bySubject.length === 0 ? (
                <span style={{ fontSize: "var(--text-xs)", color: "var(--muted)" }}>
                  {t("workbench.governance.membersEmpty")}
                </span>
              ) : (
                <div style={{ overflowX: "auto" }}>
                  <table
                    style={{
                      width: "100%",
                      borderCollapse: "collapse",
                      fontSize: "var(--text-xs)",
                    }}
                  >
                    <thead>
                      <tr style={{ borderBottom: "1px solid var(--line)", color: "var(--muted)", textAlign: "left" }}>
                        <th style={{ padding: "var(--space-2) var(--space-2) var(--space-2) 0" }}>
                          {t("workbench.governance.colMember")}
                        </th>
                        <th style={{ padding: "var(--space-2)" }}>{t("workbench.governance.colDesks")}</th>
                        <th style={{ padding: "var(--space-2)" }}>{t("workbench.governance.colSessions")}</th>
                        <th style={{ padding: "var(--space-2)" }}>{t("workbench.governance.colPushes")}</th>
                        <th style={{ padding: "var(--space-2)", textAlign: "right" }}>
                          {t("workbench.governance.colLastActive")}
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.bySubject.map((sub) => (
                        <tr key={sub.ownerSubject} style={{ borderBottom: "1px solid var(--line)" }}>
                          <td style={{ padding: "var(--space-2) var(--space-2) var(--space-2) 0" }}>
                            <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                              <strong>{sub.displayName}</strong>
                              {sub.isOwner && <Chip tone="info">{t("workbench.governance.ownerTag")}</Chip>}
                              {sub.email && <span style={{ color: "var(--muted)" }}>{sub.email}</span>}
                            </div>
                          </td>
                          <td style={{ padding: "var(--space-2)", fontVariantNumeric: "tabular-nums" }}>
                            {sub.localDeskCount} / {sub.hostedDeskCount}
                          </td>
                          <td style={{ padding: "var(--space-2)", fontVariantNumeric: "tabular-nums" }}>
                            {sub.sessionCount}
                          </td>
                          <td style={{ padding: "var(--space-2)", fontVariantNumeric: "tabular-nums" }}>
                            {sub.pushedCount}
                          </td>
                          <td style={{ padding: "var(--space-2)", textAlign: "right", color: "var(--muted)" }}>
                            {formatTimestamp(sub.lastActivityAt)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>

            {/* Local CLI quota alerts / probes */}
            <div style={{ display: "flex", flexDirection: "column", gap: "var(--space-2)" }}>
              <strong style={{ fontSize: "var(--text-sm)" }}>{t("workbench.governance.quotasHeading")}</strong>
              {data.quotas.alerts.length === 0 && data.quotas.items.length === 0 ? (
                <span style={{ fontSize: "var(--text-xs)", color: "var(--muted)" }}>
                  {t("workbench.governance.quotasEmpty")}
                </span>
              ) : (
                <div style={{ display: "flex", gap: "var(--space-2)", flexWrap: "wrap" }}>
                  {data.quotas.alerts.map((al, idx) => (
                    <Chip key={`alert-${idx}`} tone="waiting">
                      {String(al.message || al.provider || "Quota alert")}
                    </Chip>
                  ))}
                  {data.quotas.items.map((it, idx) => (
                    <Chip key={`item-${idx}`} tone="neutral">
                      {String(it.provider || it.name || `CLI #${idx + 1}`)}
                    </Chip>
                  ))}
                </div>
              )}
            </div>
          </>
        )}
      </div>
    </Card>
  );
}
