import { Button, Card } from "@vortoone/ui";
import { useEffect, useState } from "react";
import { request } from "./runtime";

interface PatrolSummary {
  total: number;
  failing: number;
  severe: number;
}

interface HeartbeatSummary {
  total: number;
  ok: number;
  failed: number;
  overdue: number;
}

interface NotificationSummary {
  undelivered: number;
  quietHeld: number;
}

interface StorageSummary {
  stateDirBytes: number;
  stateDirWarn?: boolean;
}

interface SpendingSummary {
  status?: string;
  active?: boolean;
  error?: string;
}

interface FailoverSummary {
  configured: boolean;
  circuitOpen?: boolean;
  cooldownRemainingSec?: number;
  consecutiveFailures?: number;
  failoverCount?: number;
  fallbackHost?: string | null;
}

interface AuditHealthSummary {
  status?: string;
  consecutiveFailures?: number;
  totalFailures?: number;
  lastError?: string | null;
  activeBytes?: number;
  archiveFiles?: number;
  archiveBytes?: number;
}

interface CompactionMetrics {
  totalCount?: number;
  microFoldCount?: number;
  autoSummaryCount?: number;
  manualSummaryCount?: number;
  failedCount?: number;
  truncatedCount?: number;
  tokensSavedTotal?: number;
}

interface RecallMetrics {
  autoAttempts?: number;
  autoHits?: number;
  autoHitRate?: number | null;
  manualAttempts?: number;
  manualHits?: number;
}

interface MemoryMetricsSummary {
  compaction?: CompactionMetrics;
  recall?: RecallMetrics;
}

interface HostHealthSnapshot {
  status: "ok" | "degraded" | "error" | string;
  checkedAt?: string;
  patrols?: PatrolSummary;
  heartbeats?: HeartbeatSummary;
  notifications?: NotificationSummary;
  storage?: StorageSummary;
  spendingCap?: SpendingSummary;
  llmFailover?: FailoverSummary;
  audit?: AuditHealthSummary;
  memoryMetrics?: MemoryMetricsSummary;
  warnings?: string[];
}

interface HeartbeatsResponse {
  checked_at?: string;
  health?: HostHealthSnapshot;
}

const STATUS_LABEL: Record<string, string> = {
  ok: "运行正常",
  degraded: "存在预警",
  error: "需要关注",
};

function formatBytes(bytes: number | undefined): string {
  if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes < 0)
    return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
}

export function HostHealthCard() {
  const [data, setData] = useState<HeartbeatsResponse | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    request<HeartbeatsResponse>("/api/ops/heartbeats", {
      signal: controller.signal,
    })
      .then((res) => {
        if (!controller.signal.aborted) setData(res);
      })
      .catch((err) => {
        if (!controller.signal.aborted)
          setError(err instanceof Error ? err.message : "无法获取主机健康状态");
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [tick]);

  const health = data?.health;
  const warnings = Array.isArray(health?.warnings) ? health.warnings : [];
  const failover = health?.llmFailover;
  const audit = health?.audit;
  const compaction = health?.memoryMetrics?.compaction;
  const recall = health?.memoryMetrics?.recall;
  const summaryCount =
    (compaction?.autoSummaryCount ?? 0) + (compaction?.manualSummaryCount ?? 0);
  const totalCompactions = compaction?.totalCount ?? 0;
  const autoAttempts = recall?.autoAttempts ?? 0;
  const autoHits = recall?.autoHits ?? 0;
  const autoHitPct =
    typeof recall?.autoHitRate === "number"
      ? `${Math.round(recall.autoHitRate * 100)}%`
      : "—";

  return (
    <Card padded>
      <div className="vo-record__heading">
        <h2>主机运行健康</h2>
        {health?.status && (
          <span className="vo-badge">
            {STATUS_LABEL[health.status] ?? health.status}
          </span>
        )}
      </div>
      {error ? (
        <p className="vo-muted">{error}</p>
      ) : loading && !health ? (
        <p role="status" className="vo-muted">
          正在检查主机状态…
        </p>
      ) : !health ? (
        <p className="vo-muted">当前运行端未返回主机健康快照。</p>
      ) : (
        <>
          <p className="vo-muted">
            巡检 {health.patrols?.total ?? 0} 项
            {(health.patrols?.failing ?? 0) > 0
              ? `（失败 ${health.patrols?.failing}）`
              : "（正常）"}
            {" · "}心跳 {health.heartbeats?.total ?? 0} 项
            {(health.heartbeats?.failed ?? 0) +
              (health.heartbeats?.overdue ?? 0) >
            0
              ? `（异常 ${(health.heartbeats?.failed ?? 0) + (health.heartbeats?.overdue ?? 0)}）`
              : "（正常）"}
            {" · "}待补发通知 {health.notifications?.undelivered ?? 0} 条
            {" · "}状态目录 {formatBytes(health.storage?.stateDirBytes)}
          </p>
          <p className="vo-muted">
            模型备用切换：
            {!failover?.configured
              ? "未启用"
              : failover.circuitOpen
                ? `已切至备用 ${failover.fallbackHost ?? ""}（剩余冷却 ${failover.cooldownRemainingSec ?? 0}s，累计切换 ${failover.failoverCount ?? 0} 次）`
                : `待命（备用 ${failover.fallbackHost ?? "已配置"}，累计切换 ${failover.failoverCount ?? 0} 次）`}
          </p>
          {audit && (
            <p className="vo-muted">
              审计日志：活跃 {formatBytes(audit.activeBytes)} · 归档{" "}
              {audit.archiveFiles ?? 0} 份（{formatBytes(audit.archiveBytes)}）
              {(audit.consecutiveFailures ?? 0) > 0
                ? ` · 连续写入失败 ${audit.consecutiveFailures} 次`
                : ""}
            </p>
          )}
          {health.memoryMetrics && (
            <p className="vo-muted">
              记忆与压缩：
              {autoAttempts === 0 && totalCompactions === 0
                ? "暂无统计"
                : `自动召回 ${autoHits}/${autoAttempts} 命中（${autoHitPct}）· 压缩 ${totalCompactions} 次（折叠 ${compaction?.microFoldCount ?? 0} / 摘要 ${summaryCount}，截断 ${compaction?.truncatedCount ?? 0}）`}
            </p>
          )}
          {warnings.length > 0 && (
            <ul className="vo-health-warnings">
              {warnings.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          )}
        </>
      )}
      <Button onClick={() => setTick((n) => n + 1)} disabled={loading}>
        刷新状态
      </Button>
    </Card>
  );
}
