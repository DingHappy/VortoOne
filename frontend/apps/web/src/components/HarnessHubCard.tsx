import {
  useCreateHarnessAgent,
  useCrossReviewBranch,
  useDeleteProject,
  useHarnesses,
  useHarnessQuotas,
  useMergeProjectBranch,
  useProjectBranches,
  useProjectDiff,
  useCancelDualPipeline,
  useProjectDualPipelines,
  useRefreshHarnessQuotas,
  useResumeDualPipeline,
  useRegisterProject,
  useResetMainHarnessSession,
  useRunDualPipeline,
  useRunHarness,
  useSetMainHarness,
  useUpdateHarnessRouting,
  type CrossReviewResult,
  type DualPipelineResult,
  type DualPipelineRunRecord,
  type HarnessInfo,
  type HarnessRoutingPolicy,
  type HarnessRunResult,
  type MergeBranchResult,
  type RegisteredProject,
  ApiError,
} from "@vortoone/client";
import { errorText } from "@vortoone/client/lib/errors";
import {
  Alert,
  Button,
  Card,
  CardHeader,
  Chip,
  Dialog,
  DialogBody,
  DialogFooter,
  Field,
  Input,
  Segmented,
  Select,
  Textarea,
} from "@vortoone/ui";
import { Link, useNavigate } from "@tanstack/react-router";
import { useEffect, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { CommandBlock } from "@/components/machine-bits";
import { DeliveryResultNote, deliverLabel, verificationText } from "@/components/DeliveryResultNote";
import { useOrg } from "@/components/org-context";
import { useToast } from "@/lib/toast";

type FilterKind = "all" | "ready" | "needs_setup" | "missing";

function formatResetCountdown(resetsAt: number | null, zh: boolean): string {
  if (!resetsAt) return "";
  const diffSec = Math.round(resetsAt - Date.now() / 1000);
  if (diffSec <= 0) return zh ? "即将刷新 / 已重置" : "Resetting now";
  const mins = Math.ceil(diffSec / 60);
  if (mins < 60) return zh ? `约 ${mins} 分钟后刷新` : `Resets in ~${mins}m`;
  const hours = Math.floor(mins / 60);
  const remMins = mins % 60;
  if (hours < 24) {
    return zh
      ? `约 ${hours} 小时${remMins > 0 ? ` ${remMins} 分` : ""}后刷新`
      : `Resets in ~${hours}h${remMins > 0 ? ` ${remMins}m` : ""}`;
  }
  const days = Math.floor(hours / 24);
  const remHours = hours % 24;
  return zh
    ? `约 ${days} 天${remHours > 0 ? ` ${remHours} 小时` : ""}后刷新`
    : `Resets in ~${days}d${remHours > 0 ? ` ${remHours}h` : ""}`;
}

function quotaStatusTone(status: string): "done" | "waiting" | "neutral" {
  if (status === "ok") return "done";
  if (status === "warning" || status === "rate_limited") return "waiting";
  return "neutral";
}

function quotaStatusLabel(status: string, zh: boolean): string {
  if (status === "rate_limited") return zh ? "已触发限流" : "Rate limited";
  if (status === "warning") return zh ? "接近上限" : "Low quota";
  return zh ? "额度正常" : "Healthy";
}

function statusTone(status: string): "done" | "waiting" | "neutral" {
  if (status === "ready") return "done";
  if (status === "cli_missing" || status === "unsupported" || status === "unavailable") return "neutral";
  return "waiting";
}

function statusLabel(status: string, zh: boolean): string {
  switch (status) {
    case "ready":
      return zh ? "已就绪" : "Ready";
    case "cli_missing":
      return zh ? "未安装" : "Not installed";
    case "login_required":
      return zh ? "待登录" : "Sign in required";
    case "setup_required":
      return zh ? "待配置" : "Setup required";
    case "key_missing":
      return zh ? "缺少密钥" : "Key missing";
    case "key_choice_required":
      return zh ? "待选密钥" : "Select key";
    case "check_required":
      return zh ? "待验证" : "Verify login";
    case "cli_untrusted":
      return zh ? "路径不受信任" : "Untrusted path";
    case "unsupported":
      return zh ? "当前平台不支持" : "Unsupported";
    default:
      return zh ? "暂不可用" : "Unavailable";
  }
}

function matchesFilter(harness: HarnessInfo, filter: FilterKind): boolean {
  if (filter === "all") return true;
  if (filter === "ready") return harness.ready;
  if (filter === "missing") return !harness.installed;
  return harness.installed && !harness.ready;
}

function slugify(raw: string): string {
  return raw
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-+|-+$/g, "");
}

function suggestedHandle(harness: HarnessInfo, project = ""): string {
  const base = slugify(harness.id).slice(0, 16) || "harness";
  if (project) {
    const projSlug = slugify(project).slice(0, 14);
    if (projSlug) return `${base}-${projSlug}`.slice(0, 32);
  }
  const count = (harness.boundAgents?.length ?? 0) + 1;
  return count > 1 ? `${base}-${count}` : `${base}-agent`;
}

export function MainHarnessPicker() {
  const { org } = useOrg();
  const { i18n } = useTranslation();
  const zh = i18n.language.toLowerCase().startsWith("zh");
  const isOwner = !org.deletion && org.role === "owner";
  const query = useHarnesses(org.id, isOwner);
  const setMain = useSetMainHarness(org.id);

  if (!isOwner || !query.data) return null;

  const readyHarnesses = query.data.harnesses.filter((h) => h.ready);
  const current = query.data.mainHarness || "vortocode";
  if (readyHarnesses.length === 0 && current === "vortocode") return null;

  const options = [
    { value: "vortocode", label: zh ? "VortoOne 原生" : "VortoOne Native" },
    ...readyHarnesses.map((h) => ({ value: h.id, label: h.name })),
  ];
  if (current !== "vortocode" && !options.some((o) => o.value === current)) {
    options.push({ value: current, label: current });
  }

  return (
    <Select
      size="sm"
      aria-label={zh ? "主助理运行引擎" : "Main assistant harness"}
      value={current}
      disabled={setMain.isPending}
      onValueChange={(next) => {
        if (next !== current) setMain.mutate(next);
      }}
      options={options}
    />
  );
}

export function HarnessQuotaIndicator() {
  const { org } = useOrg();
  const { i18n } = useTranslation();
  const navigate = useNavigate();
  const toast = useToast();
  const zh = i18n.language.toLowerCase().startsWith("zh");
  const isOwner = !org.deletion && org.role === "owner";

  const q = useHarnessQuotas(org.id, isOwner, isOwner ? 60_000 : false);
  const alerts = q.data?.alerts ?? [];
  const recovered = q.data?.recovered ?? [];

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

  const first = alerts[0];
  if (!isOwner || !first) return null;

  const hasRateLimit = alerts.some((a) => a.severity === "rate_limited");
  return (
    <div style={{ padding: "4px 10px 6px" }}>
      <button
        type="button"
        onClick={() =>
          void navigate({ to: "/org/$orgId/settings/$section", params: { orgId: org.id, section: "executors" } })
        }
        title={alerts.map((a) => (zh ? a.messageZh : a.messageEn)).join("\n")}
        style={{
          width: "100%",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 6,
          padding: "6px 10px",
          borderRadius: 10,
          border: `1px solid ${hasRateLimit ? "rgba(220,38,38,0.35)" : "rgba(217,119,6,0.35)"}`,
          background: hasRateLimit ? "rgba(220,38,38,0.10)" : "rgba(217,119,6,0.10)",
          color: "inherit",
          fontSize: 12,
          cursor: "pointer",
          textAlign: "left",
        }}
      >
        <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", fontWeight: 600 }}>
          {hasRateLimit
            ? zh
              ? `限流等待恢复 · ${first.name}`
              : `Rate limited · ${first.name}`
            : zh
              ? `额度/余额偏低 · ${first.name}`
              : `Low quota · ${first.name}`}
        </span>
        {alerts.length > 1 && <Chip tone="waiting">{alerts.length}</Chip>}
      </button>
    </div>
  );
}

export function HarnessHubCard() {
  const { org } = useOrg();
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const zh = i18n.language.toLowerCase().startsWith("zh");
  const isOwner = !org.deletion && org.role === "owner";

  const query = useHarnesses(org.id, isOwner);
  const quotasQuery = useHarnessQuotas(org.id, isOwner);
  const refreshQuotas = useRefreshHarnessQuotas(org.id);
  const removeProject = useDeleteProject(org.id);
  const setMainHarness = useSetMainHarness(org.id);
  const resetSession = useResetMainHarnessSession(org.id);
  const updateRouting = useUpdateHarnessRouting(org.id);
  const [filter, setFilter] = useState<FilterKind>("all");
  const [testing, setTesting] = useState<HarnessInfo | null>(null);
  const [binding, setBinding] = useState<HarnessInfo | null>(null);
  const [addingProject, setAddingProject] = useState(false);
  const [reviewingProject, setReviewingProject] = useState<RegisteredProject | null>(null);
  const [pipelineProject, setPipelineProject] = useState<RegisteredProject | null>(null);

  if (!isOwner) return null;

  const harnesses = query.data?.harnesses ?? [];
  const projects = query.data?.projects ?? [];
  const mainHarness = query.data?.mainHarness || "vortocode";
  const activeSession = mainHarness !== "vortocode" ? query.data?.mainHarnessSessions?.[mainHarness] : undefined;
  const routing = query.data?.routing;
  const readyHarnesses = harnesses.filter((h) => h.ready);
  const readyBuilders = readyHarnesses.filter((h) => h.supportsProjectBinding);
  const quotaItems = quotasQuery.data?.items ?? [];
  const quotaAlerts = quotasQuery.data?.alerts ?? [];
  const summary = query.data?.summary ?? { total: 0, installed: 0, ready: 0 };
  const needsSetupCount = harnesses.filter((h) => h.installed && !h.ready).length;
  const missingCount = harnesses.filter((h) => !h.installed).length;
  const visible = harnesses.filter((h) => matchesFilter(h, filter));

  const projectAgentCounts = new Map<string, number>();
  for (const h of harnesses) {
    for (const a of h.boundAgents ?? []) {
      if (a.project) {
        projectAgentCounts.set(a.project, (projectAgentCounts.get(a.project) ?? 0) + 1);
      }
    }
  }

  return (
    <>
      <Card aria-labelledby="harness-hub-title">
        <CardHeader
          id="harness-hub-title"
          icon="computer"
          title={zh ? "AI Harness 枢纽" : "AI Harness Hub"}
          subtitle={
            query.data
              ? zh
                ? `统一接入 8 大外部引擎，支持同一引擎绑定多个不同职责/不同 Git 项目的团队专员 · 已就绪 ${summary.ready} / ${summary.total}`
                : `Unified hub for 8 external harnesses — bind multiple specialists & local Git projects per harness · ${summary.ready} / ${summary.total} ready`
              : zh
                ? "正在扫描本机已安装的外部 AI 引擎与登录状态…"
                : "Scanning locally installed external AI harnesses…"
          }
          action={
            <Button
              size="sm"
              icon="refresh"
              loading={query.isFetching}
              disabled={query.isFetching}
              onClick={() => void query.refetch()}
            >
              {zh ? "重新扫描" : "Refresh"}
            </Button>
          }
        />

        {query.isError && (
          <Alert tone="danger">{errorText(t, query.error, i18n.language)}</Alert>
        )}

        {setMainHarness.isError && (
          <Alert tone="danger">{errorText(t, setMainHarness.error, i18n.language)}</Alert>
        )}

        {resetSession.isError && (
          <Alert tone="danger">{errorText(t, resetSession.error, i18n.language)}</Alert>
        )}

        {query.data && (
          <div className="settings-row ac-actrow">
            <div className="settings-row__text ac-actrow__text">
              <div className="row" style={{ gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                <strong>{zh ? "主助理当前引擎" : "Main Assistant Engine"}</strong>
                <Chip tone={mainHarness === "vortocode" ? "neutral" : "done"}>
                  {mainHarness === "vortocode"
                    ? zh
                      ? "VortoOne 原生"
                      : "VortoOne Native"
                    : harnesses.find((h) => h.id === mainHarness)?.name ?? mainHarness}
                </Chip>
                {activeSession?.active && (
                  <Chip tone="info">
                    {zh ? `持久会话 · ${activeSession.turns} 轮` : `Session · ${activeSession.turns} turns`}
                  </Chip>
                )}
              </div>
              <p className="small muted">
                {zh
                  ? "可随时将主助理切换到任意已就绪的外部 Harness（Claude Code / Codex 自动复用原生持久会话），也可随时重置会话或切回 VortoOne 原生引擎。"
                  : "Switch your Main Assistant to any ready external harness (Claude Code & Codex reuse native persistent sessions), reset session state, or return to VortoOne Native."}
              </p>
            </div>
            <div className="row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center" }}>
              <MainHarnessPicker />
              {activeSession?.active && (
                <Button
                  size="sm"
                  loading={resetSession.isPending}
                  disabled={resetSession.isPending}
                  onClick={() => resetSession.mutate(mainHarness)}
                >
                  {zh ? "重置会话" : "Reset session"}
                </Button>
              )}
            </div>
          </div>
        )}

        {routing && readyHarnesses.length > 0 && (
          <div className="settings-row ac-actrow">
            <div className="settings-row__text ac-actrow__text">
              <div className="row" style={{ gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                <strong>{zh ? "多模型智能自动路由" : "Smart Harness Routing"}</strong>
                <Chip tone={routing.enabled ? "done" : "neutral"}>
                  {routing.enabled ? (zh ? "已开启" : "Enabled") : zh ? "已关闭" : "Disabled"}
                </Chip>
              </div>
              <p className="small muted">
                {zh
                  ? "按任务类型自动分配默认编码与交叉审查引擎；双引擎协作流会自动沿用以下偏好，也可在启动时临时覆盖。"
                  : "Automatically assigns default builder and cross-reviewer harnesses by task type; dual pipelines pre-fill these preferences."}
              </p>
            </div>
            <div className="row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center" }}>
              {readyBuilders.length > 0 && (
                <Select
                  size="sm"
                  aria-label={zh ? "默认编码引擎" : "Default builder harness"}
                  value={routing.buildHarness}
                  disabled={updateRouting.isPending}
                  onValueChange={(next) => updateRouting.mutate({ buildHarness: next })}
                  options={readyBuilders.map((h) => ({
                    value: h.id,
                    label: zh ? `编码：${h.name}` : `Build: ${h.name}`,
                  }))}
                />
              )}
              <Select
                size="sm"
                aria-label={zh ? "默认审查引擎" : "Default reviewer harness"}
                value={routing.reviewHarness}
                disabled={updateRouting.isPending}
                onValueChange={(next) => updateRouting.mutate({ reviewHarness: next })}
                options={readyHarnesses.map((h) => ({
                  value: h.id,
                  label: zh ? `审查：${h.name}` : `Review: ${h.name}`,
                }))}
              />
              <Button
                size="sm"
                loading={updateRouting.isPending}
                disabled={updateRouting.isPending}
                onClick={() => updateRouting.mutate({ enabled: !routing.enabled })}
              >
                {routing.enabled ? (zh ? "暂停自动路由" : "Disable") : zh ? "开启自动路由" : "Enable"}
              </Button>
            </div>
          </div>
        )}

        {harnesses.length > 0 && (
          <div style={{ padding: "0 0 12px" }}>
            <Segmented<FilterKind>
              value={filter}
              onValueChange={setFilter}
              label={zh ? "筛选 Harness 状态" : "Filter harness status"}
              options={[
                { value: "all", label: zh ? `全部 (${summary.total})` : `All (${summary.total})` },
                { value: "ready", label: zh ? `已就绪 (${summary.ready})` : `Ready (${summary.ready})` },
                {
                  value: "needs_setup",
                  label: zh ? `待登录 (${needsSetupCount})` : `Needs setup (${needsSetupCount})`,
                },
                { value: "missing", label: zh ? `未安装 (${missingCount})` : `Missing (${missingCount})` },
              ]}
            />
          </div>
        )}

        {visible.map((harness) => {
          const boundCount = harness.boundAgents?.length ?? 0;
          const isMainActive = mainHarness === harness.id;
          return (
            <div key={harness.id} className="settings-row ac-actrow">
              <div className="settings-row__text ac-actrow__text">
                <div className="row" style={{ gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                  <strong>{harness.name}</strong>
                  <Chip tone={statusTone(harness.status)}>{statusLabel(harness.status, zh)}</Chip>
                  {isMainActive && <Chip tone="done">{zh ? "当前主助理" : "Active Main"}</Chip>}
                  <Chip tone="neutral">{harness.vendor}</Chip>
                  <Chip tone="info">{harness.protocol.toUpperCase()}</Chip>
                  {harness.supportsProjectBinding && (
                    <Chip tone="done">{zh ? "支持项目副本写代码" : "Git worktree coding"}</Chip>
                  )}
                  {harness.model && <Chip tone="neutral">{harness.model}</Chip>}
                </div>
                <p className="small muted">{zh ? harness.summaryZh : harness.summaryEn}</p>
                {boundCount > 0 && (
                  <div className="row small" style={{ gap: 8, flexWrap: "wrap", marginTop: 4 }}>
                    <span className="muted">
                      {zh ? `已绑定专员 (${boundCount})：` : `Bound specialists (${boundCount}):`}
                    </span>
                    {harness.boundAgents?.map((agent) => (
                      <Link
                        key={agent.id}
                        to="/org/$orgId/agents/$agentId"
                        params={{ orgId: org.id, agentId: agent.id }}
                        className="ac-link"
                      >
                        @{agent.handle} ({agent.name}
                        {agent.project ? ` · ${agent.project}` : ""})
                      </Link>
                    ))}
                  </div>
                )}
              </div>

              <div className="row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                {harness.ready && (
                  <>
                    {!isMainActive && (
                      <Button
                        size="sm"
                        disabled={setMainHarness.isPending}
                        onClick={() => setMainHarness.mutate(harness.id)}
                      >
                        {zh ? "设为主助理" : "Use as Main"}
                      </Button>
                    )}
                    <Button size="sm" icon="plus" variant="primary" onClick={() => setBinding(harness)}>
                      {boundCount > 0
                        ? zh
                          ? "新增专员"
                          : "Add specialist"
                        : zh
                          ? "绑定为专员"
                          : "Bind specialist"}
                    </Button>
                    <Button size="sm" onClick={() => setTesting(harness)}>
                      {zh ? "快速试跑" : "Quick test"}
                    </Button>
                  </>
                )}
                {!harness.ready && harness.installed && harness.authCommand && (
                  <CommandBlock command={harness.authCommand} labelled />
                )}
                {!harness.ready && (
                  <a
                    href={harness.installUrl}
                    target="_blank"
                    rel="noreferrer"
                    className="ac-btn ac-btn--ghost ac-btn--sm"
                  >
                    {zh ? "安装 / 文档" : "Docs"}
                  </a>
                )}
              </div>
            </div>
          );
        })}

        {query.isSuccess && visible.length === 0 && (
          <p className="small muted" style={{ padding: "8px 0" }}>
            {zh ? "当前筛选条件下没有外部 Harness。" : "No harnesses match this filter."}
          </p>
        )}
      </Card>

      <Card aria-labelledby="harness-quotas-title">
        <CardHeader
          id="harness-quotas-title"
          icon="clock"
          title={zh ? "我的订阅额度与刷新状态" : "My Subscription Quotas & Resets"}
          subtitle={
            zh
              ? "仅对你本人（空间所有者）可见，聚合展示你名下已关联各平台订阅窗口剩余比例、刷新倒计时与今日用量。"
              : "Visible only to you (workspace owner). Shows remaining quota windows, reset countdowns, and today's usage across your linked platforms."
          }
          action={
            <Button
              size="sm"
              loading={refreshQuotas.isPending || quotasQuery.isFetching}
              onClick={() => refreshQuotas.mutate()}
            >
              {zh ? "刷新额度" : "Refresh quotas"}
            </Button>
          }
        />

        {quotasQuery.isError && (
          <Alert tone="danger">{errorText(t, quotasQuery.error, i18n.language)}</Alert>
        )}

        {refreshQuotas.isError && (
          <Alert tone="danger">{errorText(t, refreshQuotas.error, i18n.language)}</Alert>
        )}

        {quotaAlerts.length > 0 && (
          <Alert tone={quotaAlerts.some((a) => a.severity === "rate_limited") ? "danger" : "neutral"}>
            <div style={{ display: "grid", gap: 4 }}>
              <strong>
                {zh ? "额度 / 余额预警（等待额度恢复，不会自动替换原 Agent 模型）" : "Quota & Balance Alerts"}
              </strong>
              {quotaAlerts.map((a) => (
                <div key={`alert-${a.harnessId}`} className="small">
                  {zh ? a.messageZh : a.messageEn}
                </div>
              ))}
            </div>
          </Alert>
        )}

        {quotaItems.length === 0 && !quotasQuery.isLoading && (
          <p className="small muted" style={{ padding: "8px 0" }}>
            {zh
              ? "暂未检测到已登录的外部订阅平台。登录 Codex、Claude Code 等 CLI 后即可在此查看额度与刷新倒计时。"
              : "No signed-in external subscriptions detected yet. Sign in to Codex, Claude Code, or other CLIs to view quota windows here."}
          </p>
        )}

        {quotaItems.map((item) => {
          const totalTokensToday = item.inputTokensToday + item.outputTokensToday;
          return (
            <div key={item.harnessId} className="settings-row ac-actrow" style={{ alignItems: "flex-start" }}>
              <div className="settings-row__text ac-actrow__text" style={{ width: "100%" }}>
                <div className="row" style={{ gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                  <strong>{item.name}</strong>
                  <Chip tone={quotaStatusTone(item.status)}>{quotaStatusLabel(item.status, zh)}</Chip>
                  {item.turnsToday > 0 && (
                    <Chip tone="info">
                      {zh
                        ? `今日 ${item.turnsToday} 轮${totalTokensToday > 0 ? ` · ${totalTokensToday.toLocaleString()} tok` : ""}`
                        : `${item.turnsToday} turns today${totalTokensToday > 0 ? ` · ${totalTokensToday.toLocaleString()} tok` : ""}`}
                    </Chip>
                  )}
                </div>

                {item.balance && item.balance.entries.length > 0 && (
                  <div className="row small" style={{ gap: 8, flexWrap: "wrap", alignItems: "center", marginTop: 8 }}>
                    {item.balance.entries.map((b, idx) => {
                      const sym = b.currency === "CNY" ? "¥" : b.currency === "USD" ? "$" : `${b.currency} `;
                      return (
                        <Chip key={`${item.harnessId}-bal-${idx}`} tone={item.balance?.isAvailable ? "done" : "waiting"}>
                          {zh
                            ? `剩余余额 ${sym}${b.totalBalance}（充值 ${sym}${b.toppedUpBalance} · 赠金 ${sym}${b.grantedBalance}）`
                            : `Balance ${sym}${b.totalBalance} (Top-up ${sym}${b.toppedUpBalance} · Grant ${sym}${b.grantedBalance})`}
                        </Chip>
                      );
                    })}
                  </div>
                )}

                {item.windows.length > 0 && (
                  <div style={{ display: "grid", gap: 8, marginTop: 8 }}>
                    {item.windows.map((w, idx) => {
                      const pct = typeof w.remainingPercent === "number" ? Math.max(0, Math.min(100, w.remainingPercent)) : null;
                      const countdown = formatResetCountdown(w.resetsAt, zh);
                      const barColor =
                        pct === null
                          ? "var(--accent, #2563eb)"
                          : pct <= 0
                            ? "#dc2626"
                            : pct <= 20
                              ? "#d97706"
                              : "#16a34a";
                      return (
                        <div key={`${item.harnessId}-w-${idx}`} style={{ display: "grid", gap: 4 }}>
                          <div className="row small" style={{ justifyContent: "space-between", gap: 8 }}>
                            <span>
                              <strong>{w.label}</strong>
                              {pct !== null && (
                                <span className="muted" style={{ marginLeft: 8 }}>
                                  {zh ? `剩余 ${Math.round(pct)}%` : `${Math.round(pct)}% remaining`}
                                </span>
                              )}
                            </span>
                            {countdown && <span className="muted">{countdown}</span>}
                          </div>
                          {pct !== null && (
                            <div
                              style={{
                                height: 6,
                                borderRadius: 999,
                                background: "var(--surface-2, rgba(128,128,128,0.16))",
                                overflow: "hidden",
                              }}
                            >
                              <div
                                style={{
                                  width: `${pct}%`,
                                  height: "100%",
                                  borderRadius: 999,
                                  background: barColor,
                                }}
                              />
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}

                <p className="small muted" style={{ marginTop: 6 }}>
                  {item.probeError ? item.probeError : zh ? item.noteZh : item.noteEn}
                </p>
              </div>
            </div>
          );
        })}
      </Card>

      <Card aria-labelledby="local-projects-title">
        <CardHeader
          id="local-projects-title"
          icon="link"
          title={zh ? "本地 Git 项目管理" : "Local Git Projects"}
          subtitle={
            zh
              ? "登记本机 Git 仓库根目录后，可将 ChatGPT (Codex)、Claude Code 或 OpenCode 绑定为项目级隔离写代码专员，改动自动交回独立分支供你审查。"
              : "Register local Git repository roots so ChatGPT (Codex), Claude Code, or OpenCode specialists can edit isolated worktree copies and deliver review branches."
          }
          action={
            <Button size="sm" icon="plus" variant="primary" onClick={() => setAddingProject(true)}>
              {zh ? "登记 Git 项目" : "Register project"}
            </Button>
          }
        />

        {removeProject.isError && (
          <Alert tone="danger">{errorText(t, removeProject.error, i18n.language)}</Alert>
        )}

        {projects.length === 0 && (
          <p className="small muted" style={{ padding: "8px 0" }}>
            {zh
              ? "尚未登记任何本地 Git 项目。点击右上角「登记 Git 项目」填入本地仓库路径即可开始。"
              : "No local Git projects registered yet. Click Register project to add a local repository root."}
          </p>
        )}

        {projects.map((proj) => {
          const usedBy = projectAgentCounts.get(proj.name) ?? 0;
          return (
            <div key={proj.name} className="settings-row ac-actrow">
              <div className="settings-row__text ac-actrow__text">
                <div className="row" style={{ gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                  <strong>{proj.name}</strong>
                  <Chip tone="neutral">{`:${proj.port}`}</Chip>
                  {usedBy > 0 && (
                    <Chip tone="done">
                      {zh ? `${usedBy} 个专员已绑定` : `${usedBy} specialist${usedBy > 1 ? "s" : ""}`}
                    </Chip>
                  )}
                </div>
                <p className="small muted" style={{ wordBreak: "break-all" }}>
                  {proj.repoRoot}
                </p>
              </div>
              <div className="row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                <Button size="sm" variant="primary" onClick={() => setPipelineProject(proj)}>
                  {zh ? "双引擎协作流" : "Build + Review"}
                </Button>
                <Button size="sm" onClick={() => setReviewingProject(proj)}>
                  {zh ? "分支审查 / 交叉 Review" : "Branches & Review"}
                </Button>
                <Button
                  size="sm"
                  disabled={removeProject.isPending}
                  onClick={() => removeProject.mutate(proj.name)}
                >
                  {zh ? "移除" : "Remove"}
                </Button>
              </div>
            </div>
          );
        })}
      </Card>

      {testing && (
        <HarnessTestDialog
          orgId={org.id}
          harness={testing}
          zh={zh}
          onClose={() => setTesting(null)}
        />
      )}

      {binding && (
        <CreateHarnessAgentDialog
          orgId={org.id}
          harness={binding}
          projects={projects}
          zh={zh}
          onClose={() => setBinding(null)}
          onOpenRegisterProject={() => {
            setBinding(null);
            setAddingProject(true);
          }}
          onCreated={(agentId) => {
            setBinding(null);
            void navigate({
              to: "/org/$orgId/agents/$agentId",
              params: { orgId: org.id, agentId },
            });
          }}
        />
      )}

      {addingProject && (
        <RegisterProjectDialog
          orgId={org.id}
          zh={zh}
          onClose={() => setAddingProject(false)}
        />
      )}

      {reviewingProject && (
        <ProjectDeliveryReviewDialog
          orgId={org.id}
          project={reviewingProject}
          readyHarnesses={harnesses.filter((h) => h.ready)}
          zh={zh}
          onClose={() => setReviewingProject(null)}
        />
      )}

      {pipelineProject && (
        <DualHarnessPipelineDialog
          orgId={org.id}
          project={pipelineProject}
          readyHarnesses={readyHarnesses}
          routing={routing}
          zh={zh}
          onClose={() => setPipelineProject(null)}
        />
      )}
    </>
  );
}

function pipelineStageLabel(stage: string, zh: boolean): string {
  switch (stage) {
    case "preparing":
      return zh ? "准备隔离副本" : "Preparing worktree";
    case "building":
      return zh ? "编码中" : "Building";
    case "verifying":
      return zh ? "跑项目校验" : "Checking";
    case "reviewing":
      return zh ? "交叉审查中" : "Cross-reviewing";
    case "merged":
      return zh ? "已合入" : "Merged";
    case "published":
      return zh ? "已开 PR" : "PR opened";
    case "done":
      return zh ? "待交付" : "Ready to deliver";
    case "failed":
      return zh ? "失败" : "Failed";
    case "waiting_quota":
      return zh ? "等额度恢复" : "Waiting for quota";
    case "interrupted":
      return zh ? "已中断" : "Interrupted";
    case "cancelled":
      return zh ? "已取消" : "Cancelled";
    default:
      return stage;
  }
}

/** 还在跑的阶段：界面每 1.5 秒看一次进度。 */
const RUNNING_STAGES = new Set(["preparing", "building", "verifying", "reviewing"]);
/** 挂起着、可以接着做的阶段。 */
const RESUMABLE_STAGES = new Set(["waiting_quota", "interrupted"]);

function resumeTimeText(epochSeconds: number, zh: boolean, language: string): string {
  const at = new Date(epochSeconds * 1000);
  const minutes = Math.max(1, Math.round((at.getTime() - Date.now()) / 60000));
  const clock = at.toLocaleTimeString(language, { hour: "2-digit", minute: "2-digit" });
  if (minutes < 60) return zh ? `约 ${minutes} 分钟后（${clock}）` : `in about ${minutes} min (${clock})`;
  const hours = Math.round(minutes / 6) / 10;
  return zh ? `约 ${hours} 小时后（${clock}）` : `in about ${hours} h (${clock})`;
}

function DualHarnessPipelineDialog({
  orgId,
  project,
  readyHarnesses,
  routing,
  zh,
  onClose,
}: {
  orgId: string;
  project: RegisteredProject;
  readyHarnesses: HarnessInfo[];
  routing?: HarnessRoutingPolicy;
  zh: boolean;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const builderOptions = readyHarnesses.filter((h) => h.supportsProjectBinding);
  const defaultBuilder =
    (routing?.enabled && builderOptions.some((h) => h.id === routing.buildHarness) ? routing.buildHarness : "") ||
    builderOptions[0]?.id ||
    "";
  const defaultReviewer =
    (routing?.enabled && readyHarnesses.some((h) => h.id === routing.reviewHarness) ? routing.reviewHarness : "") ||
    readyHarnesses.find((h) => h.id !== defaultBuilder)?.id ||
    readyHarnesses[0]?.id ||
    "";
  const [builderId, setBuilderId] = useState(defaultBuilder);
  const [reviewerId, setReviewerId] = useState(defaultReviewer);
  const [task, setTask] = useState("");
  const [focus, setFocus] = useState("");
  const [result, setResult] = useState<DualPipelineResult | null>(null);
  const [mergeResult, setMergeResult] = useState<MergeBranchResult | null>(null);
  // 后台跑的那次：进度、等额度、结果都从运行记录里读
  const [trackedRunId, setTrackedRunId] = useState<string | null>(null);
  const [switchTo, setSwitchTo] = useState("");

  const runPipeline = useRunDualPipeline(orgId, project.name);
  const mergeBranch = useMergeProjectBranch(orgId, project.name);
  const resumePipeline = useResumeDualPipeline(orgId, project.name);
  const cancelPipeline = useCancelDualPipeline(orgId, project.name);
  const [pollMs, setPollMs] = useState<number | false>(false);
  const historyQuery = useProjectDualPipelines(orgId, project.name, true, pollMs);
  const historyRuns = historyQuery.data?.runs ?? [];
  const trackedRun = trackedRunId ? historyRuns.find((run) => run.id === trackedRunId) : undefined;
  const trackedStage = trackedRun?.stage ?? (trackedRunId ? "preparing" : "");
  const running = runPipeline.isPending || RUNNING_STAGES.has(trackedStage);
  const suspended = RESUMABLE_STAGES.has(trackedStage);
  const busy = runPipeline.isPending || mergeBranch.isPending || resumePipeline.isPending || cancelPipeline.isPending;

  useEffect(() => {
    setPollMs(running ? 1500 : trackedStage === "waiting_quota" ? 30_000 : false);
  }, [running, trackedStage]);

  const selectHistoricalRun = (run: DualPipelineRunRecord) => {
    setMergeResult(null);
    if (RUNNING_STAGES.has(run.stage) || RESUMABLE_STAGES.has(run.stage)) {
      setResult(null);
      setSwitchTo("");
      setTrackedRunId(run.id);
      return;
    }
    setTrackedRunId(null);
    const stopped = run.stage === "failed" || run.stage === "cancelled" || run.stage === "interrupted";
    setResult({
      ok: run.ok !== false && !stopped,
      runId: run.id,
      stage: run.stage,
      builderHarnessId: run.builderHarnessId,
      builderName: readyHarnesses.find((h) => h.id === run.builderHarnessId)?.name ?? run.builderHarnessId,
      reviewerHarnessId: run.reviewerHarnessId,
      reviewerName: readyHarnesses.find((h) => h.id === run.reviewerHarnessId)?.name ?? run.reviewerHarnessId,
      branch: run.branch || null,
      base: run.baseBranch || "main",
      buildSummary: run.buildSummary || "",
      filesCount: run.filesCount || 0,
      stat: run.diffStat || "",
      diff: run.diff || "",
      review: run.review || "",
      reviewOk: Boolean(run.reviewOk),
      error: run.error ?? (run.stage === "cancelled" ? (zh ? "这次协作流已取消" : "This run was cancelled") : null),
      verified: run.verified,
      verifyCmd: run.verifyCmd,
      verifyOutput: run.verifyOutput,
      attempts: run.attempts,
      preexistingFailures: run.preexistingFailures,
      flaky: run.flaky,
    });
  };

  // 后台那次跑完（或失败、取消）就把结果摊开
  useEffect(() => {
    if (trackedRun && !RUNNING_STAGES.has(trackedRun.stage) && !RESUMABLE_STAGES.has(trackedRun.stage)) {
      selectHistoricalRun(trackedRun);
    }
    // 只在阶段变化时摊开一次
  }, [trackedRun?.stage]);

  const waitingPhase = trackedRun?.waiting?.phase ?? trackedRun?.phase ?? "build";
  const waitingHarness =
    trackedRun?.waiting?.harnessId ??
    (waitingPhase === "review" ? trackedRun?.reviewerHarnessId : trackedRun?.builderHarnessId) ??
    "";
  const switchOptions = (waitingPhase === "review" ? readyHarnesses : builderOptions).map((h) => ({
    value: h.id,
    label: h.id === waitingHarness ? (zh ? `${h.name}（原来的）` : `${h.name} (same)`) : h.name,
  }));
  const switchTarget = switchTo || waitingHarness;

  const onResume = () => {
    if (!trackedRunId) return;
    resumePipeline.mutate({
      runId: trackedRunId,
      ...(waitingPhase === "review" ? { reviewerHarnessId: switchTarget } : { builderHarnessId: switchTarget }),
    });
  };

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    const cleanTask = task.trim();
    if (!cleanTask || !builderId || !reviewerId || busy) return;
    setResult(null);
    setMergeResult(null);
    setTrackedRunId(null);
    runPipeline.mutate(
      {
        task: cleanTask,
        builderHarnessId: builderId,
        reviewerHarnessId: reviewerId,
        focus: focus.trim() || undefined,
        background: true,
      },
      {
        onSuccess: (data) => {
          if (data.accepted && data.runId) {
            setSwitchTo("");
            setTrackedRunId(data.runId);
          } else {
            setResult(data);
          }
        },
      },
    );
  };

  return (
    <Dialog
      open
      title={zh ? `双引擎协作流 · ${project.name}` : `Dual-Harness Pipeline · ${project.name}`}
      description={
        zh
          ? "选定编码 Harness 在隔离 worktree 写代码，VortoOne 跑项目校验（没通过就交回重做），绿了再由审查 Harness 交叉 Code Review，最后推送分支并开 PR。在后台跑，关掉窗口也不影响；引擎额度用完会挂起，恢复后自动接着做。"
          : "Run a coding harness in an isolated worktree, run the project checks (sending failures back for a fix), cross-review with a second harness once green, then push the branch and open a PR. Runs in the background; if a harness runs out of quota the run pauses and picks up when it recovers."
      }
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
      closeLabel={t("common.close")}
    >
      <form onSubmit={onSubmit}>
        <DialogBody>
          {builderOptions.length === 0 ? (
            <Alert tone="neutral">
              {zh
                ? "请先安装并登录至少一个支持项目副本写代码的引擎（ChatGPT/Codex、Claude Code 或 OpenCode）。"
                : "Sign in to at least one project-capable harness (ChatGPT/Codex, Claude Code, or OpenCode) first."}
            </Alert>
          ) : (
            <>
              <Field label={zh ? "1. 编码引擎（隔离副本写代码）" : "1. Builder Harness"} id="dual-builder-select">
                <Select
                  id="dual-builder-select"
                  value={builderId}
                  disabled={busy}
                  onValueChange={setBuilderId}
                  options={builderOptions.map((h) => ({ value: h.id, label: h.name }))}
                />
              </Field>
              <Field label={zh ? "2. 审查引擎（自动交叉 Code Review）" : "2. Reviewer Harness"} id="dual-reviewer-select">
                <Select
                  id="dual-reviewer-select"
                  value={reviewerId}
                  disabled={busy}
                  onValueChange={setReviewerId}
                  options={readyHarnesses.map((h) => ({ value: h.id, label: h.name }))}
                />
              </Field>
              <Field label={zh ? "3. 编码需求描述" : "3. Task description"} id="dual-task-input">
                <Textarea
                  id="dual-task-input"
                  rows={4}
                  maxLength={4000}
                  placeholder={
                    zh
                      ? "例如：为登录接口补充速率限制与单元测试，保持现有响应结构不变。"
                      : "e.g., Add rate limiting and unit tests to the login endpoint without changing response shapes."
                  }
                  value={task}
                  disabled={busy}
                  onChange={(event) => setTask(event.target.value)}
                />
              </Field>
              <Field label={zh ? "审查侧重点（可选）" : "Review focus (optional)"} id="dual-focus-input">
                <Input
                  id="dual-focus-input"
                  placeholder={zh ? "例如：重点检查并发安全与向后兼容" : "e.g., Check concurrency safety and compatibility"}
                  value={focus}
                  maxLength={400}
                  disabled={busy}
                  onChange={(event) => setFocus(event.target.value)}
                />
              </Field>
            </>
          )}

          {running && (
            <Alert tone="neutral">
              <div className="row small" style={{ gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                <strong>{zh ? "实时阶段进度：" : "Live stage:"}</strong>
                {(["preparing", "building", "verifying", "reviewing", "done"] as const).map((st) => {
                  const currentStage = trackedStage || "preparing";
                  const order = ["preparing", "building", "verifying", "reviewing", "done"];
                  const curIdx = order.indexOf(currentStage);
                  const idx = order.indexOf(st);
                  const tone = idx < curIdx ? "done" : idx === curIdx ? "info" : "neutral";
                  return (
                    <Chip key={st} tone={tone}>
                      {pipelineStageLabel(st, zh)}
                    </Chip>
                  );
                })}
              </div>
            </Alert>
          )}

          {running && trackedRunId && (
            <Alert tone="neutral">
              <div className="row small" style={{ gap: 8, justifyContent: "space-between", alignItems: "center" }}>
                <span>{zh ? "在后台跑，可以关掉这个窗口，回来在记录里看结果。" : "Running in the background; you can close this and check the run later."}</span>
                <Button type="button" size="sm" disabled={busy} onClick={() => cancelPipeline.mutate(trackedRunId)}>
                  {zh ? "取消" : "Cancel"}
                </Button>
              </div>
            </Alert>
          )}

          {suspended && trackedRun && (
            <Alert tone={trackedStage === "waiting_quota" ? "neutral" : "danger"}>
              <div style={{ display: "grid", gap: 8 }}>
                <span>
                  {trackedStage === "waiting_quota" && trackedRun.waiting
                    ? zh
                      ? `${trackedRun.waiting.harnessName ?? trackedRun.waiting.harnessId} 的订阅额度用完了，${waitingPhase === "review" ? "审查" : "编码"}已挂起，预计${resumeTimeText(trackedRun.waiting.resumeAt, zh, i18n.language)}自动接着做。做到一半的改动保留着。`
                      : `${trackedRun.waiting.harnessName ?? trackedRun.waiting.harnessId} is out of subscription quota. The ${waitingPhase === "review" ? "review" : "build"} is paused and resumes ${resumeTimeText(trackedRun.waiting.resumeAt, zh, i18n.language)}. Work so far is kept.`
                    : trackedRun.error || (zh ? "这次协作流中断了，可以接着做。" : "This run was interrupted; you can continue it.")}
                </span>
                <div className="row small" style={{ gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                  <span>{waitingPhase === "review" ? (zh ? "审查引擎" : "Reviewer") : zh ? "编码引擎" : "Builder"}</span>
                  <Select
                    id="dual-switch-select"
                    value={switchTarget}
                    disabled={busy}
                    onValueChange={setSwitchTo}
                    options={switchOptions}
                  />
                  <Button type="button" size="sm" variant="primary" loading={resumePipeline.isPending} disabled={busy || !switchTarget} onClick={onResume}>
                    {switchTarget === waitingHarness
                      ? zh
                        ? "现在就接着做"
                        : "Continue now"
                      : zh
                        ? "换它接着做"
                        : "Continue with this one"}
                  </Button>
                  <Button type="button" size="sm" disabled={busy} onClick={() => cancelPipeline.mutate(trackedRun.id)}>
                    {zh ? "取消" : "Cancel"}
                  </Button>
                </div>
              </div>
            </Alert>
          )}

          {resumePipeline.isError && (
            <Alert tone="danger">{pipelineErrorText(t, resumePipeline.error, i18n.language, zh)}</Alert>
          )}
          {cancelPipeline.isError && (
            <Alert tone="danger">{pipelineErrorText(t, cancelPipeline.error, i18n.language, zh)}</Alert>
          )}

          {runPipeline.isError && (
            <Alert tone="danger">{pipelineErrorText(t, runPipeline.error, i18n.language, zh)}</Alert>
          )}

          {result && !result.ok && (
            <Alert tone="danger">{result.error || (zh ? "双引擎协作流执行失败" : "Pipeline failed")}</Alert>
          )}

          {result && verificationText(result, zh) && (
            <Alert tone={result.verified === false ? "danger" : "neutral"}>
              <div style={{ display: "grid", gap: 6 }}>
                <span>{verificationText(result, zh)}</span>
                {result.verified === false && result.verifyOutput && (
                  <pre style={{ margin: 0, maxHeight: 160, overflow: "auto", fontSize: 12, whiteSpace: "pre-wrap", wordBreak: "break-word" }}>
                    {result.verifyOutput}
                  </pre>
                )}
              </div>
            </Alert>
          )}

          {result && result.ok && (
            <div style={{ display: "grid", gap: 10 }}>
              <Alert tone="neutral">
                <div style={{ display: "grid", gap: 6 }}>
                  <div className="row small" style={{ gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                    <strong>{zh ? `${result.builderName} 编码完成` : `${result.builderName} build complete`}</strong>
                    {result.branch && <Chip tone="done">{result.branch}</Chip>}
                    <Chip tone="info">
                      {zh ? `${result.filesCount} 个文件` : `${result.filesCount} files`}
                    </Chip>
                  </div>
                  {result.buildSummary && (
                    <pre style={{ margin: 0, whiteSpace: "pre-wrap", wordBreak: "break-word", fontFamily: "inherit" }}>
                      {result.buildSummary}
                    </pre>
                  )}
                </div>
              </Alert>

              {result.diff && (
                <pre
                  style={{
                    margin: 0,
                    padding: 10,
                    maxHeight: 160,
                    overflow: "auto",
                    fontSize: 12,
                    borderRadius: 8,
                    background: "var(--surface-2, rgba(128,128,128,0.08))",
                    whiteSpace: "pre-wrap",
                    wordBreak: "break-word",
                  }}
                >
                  {result.diff}
                </pre>
              )}

              <Alert tone={result.reviewOk ? "neutral" : "danger"}>
                <div style={{ display: "grid", gap: 6 }}>
                  <strong>
                    {zh ? `${result.reviewerName} 交叉审查报告` : `${result.reviewerName} Cross-Review`}
                  </strong>
                  <pre style={{ margin: 0, whiteSpace: "pre-wrap", wordBreak: "break-word", fontFamily: "inherit" }}>
                    {result.review || result.error || (zh ? "（无审查输出）" : "(No review output)")}
                  </pre>
                </div>
              </Alert>
            </div>
          )}

          {mergeBranch.isError && (
            <Alert tone="danger">{errorText(t, mergeBranch.error, i18n.language)}</Alert>
          )}

          {mergeResult && mergeResult.ok && (
            <Alert tone="neutral">
              <DeliveryResultNote result={mergeResult} zh={zh} />
            </Alert>
          )}

          {historyRuns.length > 0 && (
            <div style={{ display: "grid", gap: 6, marginTop: 8 }}>
              <strong className="small muted">
                {zh ? `最近协作流记录（${historyRuns.length}）` : `Recent pipeline runs (${historyRuns.length})`}
              </strong>
              {historyRuns.slice(0, 5).map((run) => (
                <div
                  key={run.id}
                  className="row"
                  style={{
                    justifyContent: "space-between",
                    gap: 8,
                    padding: "8px 10px",
                    borderRadius: 8,
                    background: "var(--surface-2, rgba(128,128,128,0.08))",
                    alignItems: "center",
                  }}
                >
                  <div style={{ minWidth: 0, flex: 1 }}>
                    <div className="row small" style={{ gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                      <Chip tone={run.merged || run.stage === "done" || run.stage === "published" ? "done" : run.stage === "failed" || run.stage === "interrupted" || run.stage === "waiting_quota" ? "waiting" : "info"}>
                        {pipelineStageLabel(run.stage, zh)}
                      </Chip>
                      <span className="muted">{`${run.builderHarnessId} → ${run.reviewerHarnessId}`}</span>
                      {run.branch && <span className="muted">{run.branch}</span>}
                    </div>
                    <p className="small" style={{ margin: "2px 0 0", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {run.task}
                    </p>
                  </div>
                  <Button type="button" size="sm" disabled={busy} onClick={() => selectHistoricalRun(run)}>
                    {zh ? "查看" : "View"}
                  </Button>
                </div>
              ))}
            </div>
          )}
        </DialogBody>
        <DialogFooter>
          <Button type="button" disabled={busy} onClick={onClose}>
            {t("common.close")}
          </Button>
          {builderOptions.length > 0 && (
            <Button
              type="submit"
              variant="primary"
              loading={runPipeline.isPending}
              disabled={!task.trim() || !builderId || !reviewerId || busy || running}
            >
              {zh ? "启动双引擎协作" : "Run Build + Review"}
            </Button>
          )}
          {result?.ok && result.branch && (
            <Button
              type="button"
              loading={mergeBranch.isPending}
              disabled={busy}
              onClick={() => {
                setMergeResult(null);
                mergeBranch.mutate(result.branch!, { onSuccess: (data) => setMergeResult(data) });
              }}
            >
              {deliverLabel(zh)}
            </Button>
          )}
        </DialogFooter>
      </form>
    </Dialog>
  );
}

function ProjectDeliveryReviewDialog({
  orgId,
  project,
  readyHarnesses,
  zh,
  onClose,
}: {
  orgId: string;
  project: RegisteredProject;
  readyHarnesses: HarnessInfo[];
  zh: boolean;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const branchesQuery = useProjectBranches(orgId, project.name, true);
  const branches = branchesQuery.data?.branches ?? [];
  const currentBranch = branchesQuery.data?.currentBranch || "main";
  const nonCurrentBranches = branches.filter((b) => !b.isCurrent);

  const [selectedBranch, setSelectedBranch] = useState("");
  const activeBranch = selectedBranch || nonCurrentBranches[0]?.name || "";

  const diffQuery = useProjectDiff(orgId, project.name, activeBranch, currentBranch, Boolean(activeBranch));
  const [reviewerId, setReviewerId] = useState(() => readyHarnesses[0]?.id ?? "");
  const [focus, setFocus] = useState("");
  const [reviewResult, setReviewResult] = useState<CrossReviewResult | null>(null);
  const [mergeResult, setMergeResult] = useState<MergeBranchResult | null>(null);

  const crossReview = useCrossReviewBranch(orgId, project.name);
  const mergeBranch = useMergeProjectBranch(orgId, project.name);
  const busy = crossReview.isPending || mergeBranch.isPending;

  return (
    <Dialog
      open
      title={zh ? `交付分支审查 · ${project.name}` : `Delivery Review · ${project.name}`}
      description={
        zh
          ? `当前分支：${currentBranch}。选择一个交付分支查看 Diff，可让另一个外部 Harness 交叉 Code Review，确认无误后推送并开 PR。`
          : `Current branch: ${currentBranch}. Inspect a delivery branch diff, run cross-harness code review, then push and open a PR.`
      }
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
      closeLabel={t("common.close")}
    >
      <DialogBody>
        {branchesQuery.isError && (
          <Alert tone="danger">{errorText(t, branchesQuery.error, i18n.language)}</Alert>
        )}

        {branchesQuery.isSuccess && nonCurrentBranches.length === 0 && (
          <Alert tone="neutral">
            {zh
              ? `当前仓库只有 ${currentBranch} 分支，暂无待审查的交付分支。`
              : `Only ${currentBranch} exists right now — no delivery branches to review yet.`}
          </Alert>
        )}

        {nonCurrentBranches.length > 0 && (
          <>
            <Field label={zh ? "选择待审分支" : "Select branch to review"} id="review-branch-select">
              <Select
                id="review-branch-select"
                value={activeBranch}
                disabled={busy}
                onValueChange={(next) => {
                  setSelectedBranch(next);
                  setReviewResult(null);
                  setMergeResult(null);
                }}
                options={nonCurrentBranches.map((b) => ({
                  value: b.name,
                  label: `${b.isDelivery ? "★ " : ""}${b.name}${b.subject ? ` — ${b.subject}` : ""}`,
                }))}
              />
            </Field>

            {diffQuery.isError && (
              <Alert tone="danger">{errorText(t, diffQuery.error, i18n.language)}</Alert>
            )}

            {diffQuery.data && (
              <div style={{ display: "grid", gap: 6 }}>
                <div className="row small" style={{ gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                  <strong>{zh ? "变更摘要" : "Diff summary"}</strong>
                  <Chip tone="info">
                    {zh ? `${diffQuery.data.filesCount} 个文件` : `${diffQuery.data.filesCount} files`}
                  </Chip>
                  <span className="muted">{`${diffQuery.data.base}...${diffQuery.data.branch}`}</span>
                </div>
                <pre
                  style={{
                    margin: 0,
                    padding: 10,
                    maxHeight: 200,
                    overflow: "auto",
                    fontSize: 12,
                    borderRadius: 8,
                    background: "var(--surface-2, rgba(128,128,128,0.08))",
                    whiteSpace: "pre-wrap",
                    wordBreak: "break-word",
                  }}
                >
                  {diffQuery.data.diff || (zh ? "（与当前分支无代码差异）" : "(No diff against current branch)")}
                </pre>
              </div>
            )}

            {readyHarnesses.length > 0 && (
              <div style={{ display: "grid", gap: 8, paddingTop: 4 }}>
                <Field label={zh ? "选择交叉 Review 的外部 Harness" : "Reviewer Harness"} id="cross-review-harness">
                  <Select
                    id="cross-review-harness"
                    value={reviewerId}
                    disabled={busy}
                    onValueChange={setReviewerId}
                    options={readyHarnesses.map((h) => ({ value: h.id, label: h.name }))}
                  />
                </Field>
                <Field label={zh ? "审查侧重点（可选）" : "Review focus (optional)"} id="cross-review-focus">
                  <Input
                    id="cross-review-focus"
                    placeholder={zh ? "例如：重点检查边界条件、权限校验与回归风险" : "e.g., Check edge cases and security"}
                    value={focus}
                    maxLength={400}
                    disabled={busy}
                    onChange={(event) => setFocus(event.target.value)}
                  />
                </Field>
              </div>
            )}

            {crossReview.isError && (
              <Alert tone="danger">{errorText(t, crossReview.error, i18n.language)}</Alert>
            )}

            {reviewResult && !reviewResult.ok && (
              <Alert tone="danger">{reviewResult.error || (zh ? "交叉审查失败" : "Review failed")}</Alert>
            )}

            {reviewResult && reviewResult.ok && (
              <Alert tone="neutral">
                <div style={{ display: "grid", gap: 6 }}>
                  <strong>
                    {zh
                      ? `${reviewResult.reviewerName} 交叉审查报告`
                      : `${reviewResult.reviewerName} Review Report`}
                  </strong>
                  <pre style={{ margin: 0, whiteSpace: "pre-wrap", wordBreak: "break-word", fontFamily: "inherit" }}>
                    {reviewResult.review}
                  </pre>
                </div>
              </Alert>
            )}

            {mergeBranch.isError && (
              <Alert tone="danger">{errorText(t, mergeBranch.error, i18n.language)}</Alert>
            )}

            {mergeResult && mergeResult.ok && (
              <Alert tone="neutral">
                <DeliveryResultNote result={mergeResult} zh={zh} />
              </Alert>
            )}
          </>
        )}
      </DialogBody>
      <DialogFooter>
        <Button type="button" disabled={busy} onClick={onClose}>
          {t("common.close")}
        </Button>
        {activeBranch && readyHarnesses.length > 0 && (
          <Button
            type="button"
            variant="primary"
            loading={crossReview.isPending}
            disabled={!reviewerId || busy}
            onClick={() => {
              setReviewResult(null);
              crossReview.mutate(
                {
                  branch: activeBranch,
                  reviewerHarnessId: reviewerId,
                  base: currentBranch,
                  focus: focus.trim() || undefined,
                },
                { onSuccess: (data) => setReviewResult(data) },
              );
            }}
          >
            {zh ? "发起交叉 Review" : "Run Cross-Review"}
          </Button>
        )}
        {activeBranch && (
          <Button
            type="button"
            loading={mergeBranch.isPending}
            disabled={busy}
            onClick={() => {
              setMergeResult(null);
              mergeBranch.mutate(activeBranch, { onSuccess: (data) => setMergeResult(data) });
            }}
          >
            {deliverLabel(zh)}
          </Button>
        )}
      </DialogFooter>
    </Dialog>
  );
}

function RegisterProjectDialog({
  orgId,
  zh,
  onClose,
}: {
  orgId: string;
  zh: boolean;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const [name, setName] = useState("");
  const [repoRoot, setRepoRoot] = useState("");
  const [port, setPort] = useState("8080");
  const register = useRegisterProject(orgId);

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    const cleanName = name.trim();
    const cleanRoot = repoRoot.trim();
    const parsedPort = Number.parseInt(port.trim() || "8080", 10);
    if (!cleanName || !cleanRoot || register.isPending) return;
    register.mutate(
      {
        name: cleanName,
        repoRoot: cleanRoot,
        port: Number.isFinite(parsedPort) ? parsedPort : 8080,
      },
      { onSuccess: () => onClose() },
    );
  };

  return (
    <Dialog
      open
      title={zh ? "登记本地 Git 项目" : "Register Local Git Project"}
      description={
        zh
          ? "填入本机 Git 仓库根目录的绝对路径。绑定后，AI 专员只会在一次性隔离副本（worktree）里读写代码并交付独立分支，不会直接改脏你的主分支。"
          : "Enter the absolute path to a local Git repository root. Specialists work in isolated worktree copies and return a review branch."
      }
      onOpenChange={(open) => {
        if (!open && !register.isPending) onClose();
      }}
      closeLabel={t("common.close")}
    >
      <form onSubmit={onSubmit}>
        <DialogBody>
          <Field label={zh ? "项目名称" : "Project name"} id="register-project-name">
            <Input
              id="register-project-name"
              placeholder={zh ? "例如：VortoCode" : "e.g., VortoCode"}
              value={name}
              maxLength={100}
              disabled={register.isPending}
              onChange={(event) => setName(event.target.value)}
            />
          </Field>
          <Field label={zh ? "Git 仓库根目录绝对路径" : "Git repo root absolute path"} id="register-project-root">
            <Input
              id="register-project-root"
              placeholder="/Users/you/projects/my-repo"
              value={repoRoot}
              maxLength={1024}
              disabled={register.isPending}
              onChange={(event) => setRepoRoot(event.target.value)}
            />
          </Field>
          <Field label={zh ? "本地服务端口（可选，默认 8080）" : "Local port (optional, default 8080)"} id="register-project-port">
            <Input
              id="register-project-port"
              value={port}
              maxLength={5}
              disabled={register.isPending}
              onChange={(event) => setPort(event.target.value)}
            />
          </Field>
          {register.isError && (
            <Alert tone="danger">{errorText(t, register.error, i18n.language)}</Alert>
          )}
        </DialogBody>
        <DialogFooter>
          <Button type="button" disabled={register.isPending} onClick={onClose}>
            {t("common.cancel")}
          </Button>
          <Button
            type="submit"
            variant="primary"
            disabled={!name.trim() || !repoRoot.trim() || register.isPending}
            loading={register.isPending}
          >
            {zh ? "保存项目" : "Register project"}
          </Button>
        </DialogFooter>
      </form>
    </Dialog>
  );
}

function CreateHarnessAgentDialog({
  orgId,
  harness,
  projects,
  zh,
  onClose,
  onOpenRegisterProject,
  onCreated,
}: {
  orgId: string;
  harness: HarnessInfo;
  projects: RegisteredProject[];
  zh: boolean;
  onClose: () => void;
  onOpenRegisterProject: () => void;
  onCreated: (agentId: string) => void;
}) {
  const { t, i18n } = useTranslation();
  const [project, setProject] = useState("");
  const [name, setName] = useState(zh ? `${harness.name} 专员` : `${harness.name} Specialist`);
  const [handle, setHandle] = useState(() => suggestedHandle(harness));
  const [title, setTitle] = useState(harness.name);
  const [instructions, setInstructions] = useState("");
  const create = useCreateHarnessAgent(orgId);

  const onProjectChange = (nextProject: string) => {
    setProject(nextProject);
    setHandle(suggestedHandle(harness, nextProject));
    if (nextProject) {
      setName(zh ? `${harness.name} · ${nextProject}` : `${harness.name} · ${nextProject}`);
    } else {
      setName(zh ? `${harness.name} 专员` : `${harness.name} Specialist`);
    }
  };

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    const cleanName = name.trim();
    const cleanHandle = handle.trim().toLowerCase();
    if (!cleanName || !cleanHandle || create.isPending) return;
    create.mutate(
      {
        harnessId: harness.id,
        input: {
          name: cleanName,
          handle: cleanHandle,
          title: title.trim() || undefined,
          instructions: instructions.trim() || undefined,
          project: project || undefined,
        },
      },
      { onSuccess: (agent) => onCreated(agent.id) },
    );
  };

  return (
    <Dialog
      open
      title={zh ? `将 ${harness.name} 绑定为团队专员` : `Bind ${harness.name} as Team Specialist`}
      description={
        zh
          ? "同一个外部引擎可创建多个不同职责或不同 Git 项目的专员；创建后自动同步到桌面端与 iOS 2.0。"
          : "You can bind multiple specialists (different roles or Git projects) to the same harness; they sync automatically to Desktop and iOS 2.0."
      }
      onOpenChange={(open) => {
        if (!open && !create.isPending) onClose();
      }}
      closeLabel={t("common.close")}
    >
      <form onSubmit={onSubmit}>
        <DialogBody>
          {harness.supportsProjectBinding && (
            <Field
              label={
                zh
                  ? "绑定本地 Git 项目（可选 · 开启隔离副本写代码 + 自动交付分支）"
                  : "Bind local Git project (optional · sandboxed worktree coding + delivery branch)"
              }
              id="harness-agent-project"
            >
              {projects.length > 0 ? (
                <Select
                  id="harness-agent-project"
                  value={project}
                  disabled={create.isPending}
                  onValueChange={onProjectChange}
                  options={[
                    { value: "", label: zh ? "仅对话（不绑定项目）" : "Chat only (no project)" },
                    ...projects.map((p) => ({
                      value: p.name,
                      label: `${p.name} (${p.repoRoot})`,
                    })),
                  ]}
                />
              ) : (
                <div className="row" style={{ gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                  <span className="small muted">
                    {zh ? "尚未登记本地 Git 项目（可先创建纯对话专员，或先登记项目）：" : "No local Git projects registered yet:"}
                  </span>
                  <Button type="button" size="sm" onClick={onOpenRegisterProject}>
                    {zh ? "去登记 Git 项目" : "Register project"}
                  </Button>
                </div>
              )}
            </Field>
          )}
          <Field label={zh ? "专员名称" : "Specialist name"} id="harness-agent-name">
            <Input
              id="harness-agent-name"
              value={name}
              maxLength={80}
              disabled={create.isPending}
              onChange={(event) => setName(event.target.value)}
            />
          </Field>
          <Field
            label={zh ? "@Handle（2~32 位小写字母、数字、- 或 _）" : "@Handle (2-32 lowercase letters, digits, - or _)"}
            id="harness-agent-handle"
          >
            <Input
              id="harness-agent-handle"
              value={handle}
              maxLength={32}
              disabled={create.isPending}
              onChange={(event) => setHandle(event.target.value)}
            />
          </Field>
          <Field label={zh ? "职责头衔（可选）" : "Role title (optional)"} id="harness-agent-title">
            <Input
              id="harness-agent-title"
              value={title}
              maxLength={80}
              disabled={create.isPending}
              onChange={(event) => setTitle(event.target.value)}
            />
          </Field>
          <Field label={zh ? "专员指令（可选）" : "Instructions (optional)"} id="harness-agent-instructions">
            <Textarea
              id="harness-agent-instructions"
              rows={3}
              maxLength={4000}
              placeholder={
                zh
                  ? "例如：专注前端页面与组件开发，每次改动保持精炼并附验证说明。"
                  : "e.g., Focus on frontend components with concise, well-tested diffs."
              }
              value={instructions}
              disabled={create.isPending}
              onChange={(event) => setInstructions(event.target.value)}
            />
          </Field>
          {create.isError && (
            <Alert tone="danger">{errorText(t, create.error, i18n.language)}</Alert>
          )}
        </DialogBody>
        <DialogFooter>
          <Button type="button" disabled={create.isPending} onClick={onClose}>
            {t("common.cancel")}
          </Button>
          <Button
            type="submit"
            variant="primary"
            disabled={!name.trim() || !handle.trim() || create.isPending}
            loading={create.isPending}
          >
            {zh ? "创建并打开专员" : "Create specialist"}
          </Button>
        </DialogFooter>
      </form>
    </Dialog>
  );
}

function HarnessTestDialog({
  orgId,
  harness,
  zh,
  onClose,
}: {
  orgId: string;
  harness: HarnessInfo;
  zh: boolean;
  onClose: () => void;
}) {
  const { t, i18n } = useTranslation();
  const [prompt, setPrompt] = useState(
    zh ? "请用一句话确认你已就绪，并说明你当前使用的模型或引擎名称。" : "Reply in one short sentence confirming you are ready.",
  );
  const [result, setResult] = useState<HarnessRunResult | null>(null);
  const run = useRunHarness(orgId);

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    const clean = prompt.trim();
    if (!clean || run.isPending) return;
    setResult(null);
    run.mutate(
      { harnessId: harness.id, input: { prompt: clean, timeoutSeconds: 90 } },
      { onSuccess: (data) => setResult(data) },
    );
  };

  return (
    <Dialog
      open
      title={zh ? `试跑 ${harness.name}` : `Test ${harness.name}`}
      description={
        zh
          ? "在隔离只读临时目录中发送单轮测试提示词（不会修改你的工作区文件或执行高危命令）。"
          : "Runs a single read-only test prompt inside an isolated temporary directory without modifying workspace files."
      }
      onOpenChange={(open) => {
        if (!open && !run.isPending) onClose();
      }}
      closeLabel={t("common.close")}
    >
      <form onSubmit={onSubmit}>
        <DialogBody>
          <Field label={zh ? "测试提示词" : "Test prompt"} id="harness-test-prompt">
            <Textarea
              id="harness-test-prompt"
              rows={4}
              maxLength={4000}
              value={prompt}
              disabled={run.isPending}
              onChange={(event) => setPrompt(event.target.value)}
            />
          </Field>

          {run.isError && (
            <Alert tone="danger">{errorText(t, run.error, i18n.language)}</Alert>
          )}

          {result && !result.ok && (
            <Alert tone="danger">{result.error || (zh ? "运行失败" : "Run failed")}</Alert>
          )}

          {result && result.ok && (
            <Alert tone="neutral">
              <pre style={{ margin: 0, whiteSpace: "pre-wrap", wordBreak: "break-word", fontFamily: "inherit" }}>
                {result.text || (zh ? "（返回内容为空）" : "(Empty response)")}
              </pre>
            </Alert>
          )}
        </DialogBody>
        <DialogFooter>
          <Button type="button" disabled={run.isPending} onClick={onClose}>
            {t("common.close")}
          </Button>
          <Button
            type="submit"
            variant="primary"
            disabled={!prompt.trim() || run.isPending}
            loading={run.isPending}
          >
            {zh ? "发送试跑" : "Run test"}
          </Button>
        </DialogFooter>
      </form>
    </Dialog>
  );
}

const PIPELINE_CODES = new Set(["harness_rate_limited", "harness_not_ready", "pipeline_not_resumable", "pipeline_not_cancellable"]);

/** 启动协作流被拒：编码引擎额度用完时，服务端会说清哪个引擎、何时恢复、可以换谁，原话给人看。 */
function pipelineErrorText(t: Parameters<typeof errorText>[0], error: unknown, language: string, zh: boolean): string {
  if (error instanceof ApiError && PIPELINE_CODES.has(error.code)) {
    if (zh && error.message) return error.message;
    if (error.code === "harness_rate_limited")
      return "The harness is out of subscription quota. Pick another ready harness or wait for it to refresh.";
    if (error.code === "harness_not_ready") return "The selected harness is not ready. Sign in to it first.";
    return "This run is no longer waiting or interrupted. Refresh the run list.";
  }
  return errorText(t, error, language);
}
