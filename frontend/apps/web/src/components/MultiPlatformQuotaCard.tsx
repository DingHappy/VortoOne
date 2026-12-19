import {
  type Credential,
  type HarnessQuotaItem,
  useCredentials,
  useHarnessQuotas,
  useRefreshHarnessQuotas,
  useUsageReport,
} from "@vortoone/client";
import { can } from "@vortoone/client/lib/permissions";
import { Button, Chip, Icon, Popover } from "@vortoone/ui";
import { useNavigate } from "@tanstack/react-router";
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useOrg } from "@/components/org-context";
import { useToast } from "@/lib/toast";
import "./multi-platform-quota.css";

type Tone = "ok" | "warning" | "danger" | "neutral";

function formatUsd(n: number): string {
  if (n <= 0) return "$0.00";
  return n < 0.01 ? "<$0.01" : `$${n.toFixed(2)}`;
}

function formatResetShort(resetsAt: number | null, zh: boolean): string {
  if (!resetsAt) return "";
  const diffSec = Math.round(resetsAt - Date.now() / 1000);
  if (diffSec <= 0) return zh ? "即将刷新" : "Resetting";
  const mins = Math.ceil(diffSec / 60);
  if (mins < 60) return zh ? `${mins}分后刷新` : `in ${mins}m`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return zh ? `${hours}小时后刷新` : `in ${hours}h`;
  const days = Math.floor(hours / 24);
  return zh ? `${days}天后刷新` : `in ${days}d`;
}

function isLocalEndpoint(c: Credential): boolean {
  if (c.revokedAt || c.provider !== "custom" || !c.endpoint) return false;
  const hay = `${c.label} ${c.endpoint.baseURL}`.toLowerCase();
  return (
    hay.includes("ollama") ||
    hay.includes("localhost") ||
    hay.includes("127.0.0.1") ||
    hay.includes(":11434") ||
    hay.includes("lmstudio") ||
    hay.includes("vllm") ||
    hay.includes("local")
  );
}

function primaryWindow(item: HarnessQuotaItem) {
  const withPct = item.windows.filter((w) => typeof w.remainingPercent === "number");
  if (withPct.length === 0) return null;
  return withPct.reduce((lowest, w) =>
    (w.remainingPercent ?? 100) < (lowest.remainingPercent ?? 100) ? w : lowest,
  );
}

function barToneForRemaining(pct: number, status: string): "ok" | "warning" | "danger" {
  if (status === "rate_limited" || pct <= 10) return "danger";
  if (status === "warning" || pct <= 25) return "warning";
  return "ok";
}

function barToneForUsed(pct: number): "info" | "warning" | "danger" {
  if (pct >= 95) return "danger";
  if (pct >= 75) return "warning";
  return "info";
}

/**
 * Calm bottom-left Multi-Platform Quota Card (UI 2.0).
 * Combines:
 * 1) Subscription CLI harnesses (Codex / Claude Code / OpenCode windows & balances)
 * 2) Workspace API monthly spend & budget
 * 3) Local Ollama / custom local model endpoints
 */
export function MultiPlatformQuotaCard() {
  const { org } = useOrg();
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const toast = useToast();
  const [open, setOpen] = useState(false);

  const zh = i18n.language.toLowerCase().startsWith("zh");
  const isOwner = !org.deletion && org.role === "owner";
  const canViewUsage = isOwner && can(org, "view_usage");
  const canReadCreds = isOwner && can(org, "manage_credentials");

  const quotas = useHarnessQuotas(org.id, isOwner, isOwner ? 60_000 : false);
  const refreshQuotas = useRefreshHarnessQuotas(org.id);
  const usage = useUsageReport(org.id, canViewUsage);
  const credentials = useCredentials(org.id, canReadCreds);

  const alerts = quotas.data?.alerts ?? [];
  const recovered = quotas.data?.recovered ?? [];

  useEffect(() => {
    if (!isOwner || recovered.length === 0) return;
    for (const ev of recovered) {
      const key = `vorto.quota.recovered:${org.id}:${ev.harnessId}:${ev.recoveredAt}`;
      try {
        if (window.sessionStorage.getItem(key)) continue;
        window.sessionStorage.setItem(key, "1");
      } catch {
        // ignore storage errors
      }
      toast.show(zh ? ev.messageZh : ev.messageEn);
    }
  }, [isOwner, org.id, recovered, toast, zh]);

  const activeHarnesses = useMemo(() => {
    const items = quotas.data?.items ?? [];
    return items.filter((item) => item.ready || item.status === "rate_limited" || item.status === "warning");
  }, [quotas.data?.items]);

  const localEndpoints = useMemo(() => {
    const list = credentials.data ?? [];
    const local = list.filter(isLocalEndpoint);
    if (local.length > 0) return local;
    return list.filter((c) => !c.revokedAt && c.provider === "custom" && Boolean(c.endpoint));
  }, [credentials.data]);

  const apiSummary = useMemo(() => {
    const report = usage.data;
    if (!report) return null;
    const totalBudget = report.agents.reduce((sum, a) => sum + (a.monthlyBudgetUsd || 0), 0);
    const effectiveBudget = totalBudget > 0 ? totalBudget : report.defaultAgentBudgetUsd;
    const usedPct = effectiveBudget > 0 ? Math.min(100, Math.round((report.totalUsd / effectiveBudget) * 100)) : 0;
    const topAgents = [...report.agents]
      .filter((a) => a.costUsd > 0 || a.budgetUsedPercent > 0)
      .sort((a, b) => b.costUsd - a.costUsd)
      .slice(0, 2);
    return { totalUsd: report.totalUsd, effectiveBudget, usedPct, topAgents };
  }, [usage.data]);

  if (!isOwner) return null;

  const platformCount = activeHarnesses.length + (apiSummary ? 1 : 0) + localEndpoints.length;
  if (platformCount === 0 && alerts.length === 0 && !quotas.isLoading) return null;

  const hasRateLimit = alerts.some((a) => a.severity === "rate_limited");
  const hasWarn =
    alerts.length > 0 || (apiSummary !== null && apiSummary.effectiveBudget > 0 && apiSummary.usedPct >= 80);
  const tone: Tone = hasRateLimit ? "danger" : hasWarn ? "warning" : platformCount > 0 ? "ok" : "neutral";

  const firstAlert = alerts[0];
  const lowestHarnessPct = activeHarnesses.reduce<number | null>((acc, h) => {
    const win = primaryWindow(h);
    if (!win || win.remainingPercent === null) return acc;
    return acc === null ? win.remainingPercent : Math.min(acc, win.remainingPercent);
  }, null);

  const triggerLabel = firstAlert
    ? hasRateLimit
      ? t("quotaCard.rateLimited", { name: firstAlert.name })
      : t("quotaCard.lowQuota", { name: firstAlert.name })
    : t("quotaCard.title");

  const triggerMetric =
    alerts.length > 1
      ? `${alerts.length}`
      : lowestHarnessPct !== null
        ? `${Math.round(lowestHarnessPct)}%`
        : apiSummary && apiSummary.totalUsd > 0
          ? formatUsd(apiSummary.totalUsd)
          : platformCount > 0
            ? t("quotaCard.platforms", { count: platformCount })
            : "";

  const openUsageSettings = () => {
    setOpen(false);
    void navigate({
      to: "/org/$orgId/settings/$section",
      params: { orgId: org.id, section: "usage" },
      search: { executors: 1 },
    });
  };

  return (
    <div className="mpq-wrap">
      <Popover
        open={open}
        onOpenChange={setOpen}
        side="top"
        align="start"
        label={t("quotaCard.title")}
        className="mpq-pop"
        trigger={
          <button type="button" className="mpq-trigger" data-tone={tone} title={triggerLabel}>
            <span className="mpq-trigger__left">
              <span className="mpq-dot" data-tone={tone} aria-hidden="true" />
              <span className="mpq-trigger__label">{triggerLabel}</span>
            </span>
            <span className="mpq-trigger__right">
              {triggerMetric && <span>{triggerMetric}</span>}
              <Icon name="chevronUp" size={14} />
            </span>
          </button>
        }
      >
        <div className="mpq-pop__head">
          <span className="mpq-pop__title">{t("quotaCard.title")}</span>
          <Button
            size="sm"
            variant="ghost"
            iconOnly
            icon="refresh"
            aria-label={t("quotaCard.refresh")}
            title={t("quotaCard.refresh")}
            disabled={refreshQuotas.isPending}
            onClick={() => refreshQuotas.mutate()}
          />
        </div>

        {/* 1. Subscription Harnesses (Codex / Claude Code / OpenCode) */}
        <div className="mpq-section">
          <span className="mpq-section__label">{t("quotaCard.subscriptions")}</span>
          {activeHarnesses.length === 0 ? (
            <span className="mpq-empty">{t("quotaCard.noSubscriptions")}</span>
          ) : (
            activeHarnesses.map((item) => {
              const win = primaryWindow(item);
              const bal = item.balance?.isAvailable ? item.balance.entries[0] : undefined;
              const remaining = win?.remainingPercent ?? null;
              return (
                <div key={item.harnessId} className="mpq-row">
                  <div className="mpq-row__head">
                    <span className="mpq-row__name">{item.name}</span>
                    <span className="mpq-row__val">
                      {remaining !== null
                        ? `${Math.round(remaining)}%`
                        : bal
                          ? `${bal.totalBalance} ${bal.currency}`
                          : t("quotaCard.turnsToday", { count: item.turnsToday })}
                    </span>
                  </div>
                  {remaining !== null && (
                    <progress
                      className="mpq-bar"
                      max={100}
                      value={Math.max(0, Math.min(100, remaining))}
                      data-tone={barToneForRemaining(remaining, item.status)}
                    />
                  )}
                  {(win?.resetsAt || item.status !== "ok") && (
                    <span className="mpq-row__sub">
                      {[
                        item.status === "rate_limited"
                          ? t("quotaCard.statusLimited")
                          : item.status === "warning"
                            ? t("quotaCard.statusLow")
                            : "",
                        formatResetShort(win?.resetsAt ?? null, zh),
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </span>
                  )}
                </div>
              );
            })
          )}
        </div>

        {/* 2. API Monthly Budget */}
        {canViewUsage && (
          <div className="mpq-section">
            <span className="mpq-section__label">{t("quotaCard.apiBudget")}</span>
            {apiSummary ? (
              <div className="mpq-row">
                <div className="mpq-row__head">
                  <span className="mpq-row__name">{t("quotaCard.apiThisMonth")}</span>
                  <span className="mpq-row__val">
                    {apiSummary.effectiveBudget > 0
                      ? `${formatUsd(apiSummary.totalUsd)} / ${formatUsd(apiSummary.effectiveBudget)}`
                      : formatUsd(apiSummary.totalUsd)}
                  </span>
                </div>
                {apiSummary.effectiveBudget > 0 && (
                  <progress
                    className="mpq-bar"
                    max={100}
                    value={apiSummary.usedPct}
                    data-tone={barToneForUsed(apiSummary.usedPct)}
                  />
                )}
                {apiSummary.topAgents.length > 0 && (
                  <span className="mpq-row__sub">
                    {apiSummary.topAgents.map((a) => `${a.name} ${formatUsd(a.costUsd)}`).join(" · ")}
                  </span>
                )}
              </div>
            ) : (
              <span className="mpq-empty">{t("quotaCard.apiEmpty")}</span>
            )}
          </div>
        )}

        {/* 3. Local Ollama / Custom Endpoints */}
        {canReadCreds && (
          <div className="mpq-section">
            <span className="mpq-section__label">{t("quotaCard.localModels")}</span>
            {localEndpoints.length === 0 ? (
              <span className="mpq-empty">{t("quotaCard.localEmpty")}</span>
            ) : (
              localEndpoints.map((ep) => (
                <div key={ep.id} className="mpq-row">
                  <div className="mpq-row__head">
                    <span className="mpq-row__name">{ep.label}</span>
                    <Chip tone="done">
                      {t("quotaCard.localReady", { count: ep.endpoint?.models.length ?? 0 })}
                    </Chip>
                  </div>
                </div>
              ))
            )}
          </div>
        )}

        <div className="mpq-pop__foot">
          <Button size="sm" variant="ghost" icon="settings" onClick={openUsageSettings}>
            {t("quotaCard.manage")}
          </Button>
        </div>
      </Popover>
    </div>
  );
}
