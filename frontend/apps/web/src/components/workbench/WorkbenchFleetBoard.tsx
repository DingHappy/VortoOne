import type { WorkbenchFleetLane, WorkbenchFleetOverview, WorkbenchFleetSessionCard } from "@vortoone/client";
import { Alert, Button, Chip, Icon } from "@vortoone/ui";
import { useNavigate } from "@tanstack/react-router";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { toolIcon } from "./tool-meta";
import { useWorkbench } from "./WorkbenchProvider";

type FilterLane = "all" | WorkbenchFleetLane;

function formatTokens(total: number): string {
  if (total >= 1_000_000) return `${(total / 1_000_000).toFixed(1)}M`;
  if (total >= 1_000) return `${(total / 1_000).toFixed(1)}k`;
  return String(total);
}

export function WorkbenchFleetBoard() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { client, desks, refreshDesks } = useWorkbench();
  const [fleet, setFleet] = useState<WorkbenchFleetOverview | null>(null);
  const [loading, setLoading] = useState(false);
  const [filter, setFilter] = useState<FilterLane>("all");
  const [stoppingId, setStoppingId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const requestId = useRef(0);

  const loadFleet = useCallback(async () => {
    const id = ++requestId.current;
    setLoading(true);
    try {
      const data = await client.getFleet();
      if (id === requestId.current) setFleet(data);
    } catch {
      // Non-fatal: keep previous snapshot on transient failure.
    } finally {
      if (id === requestId.current) setLoading(false);
    }
  }, [client]);

  useEffect(() => {
    void loadFleet();
  }, [loadFleet, desks]);

  // Opening Fleet directly does not subscribe the socket to every desk.
  useEffect(() => {
    const refresh = () => {
      if (!document.hidden) void loadFleet();
    };
    const timer = setInterval(refresh, 30_000);
    window.addEventListener("focus", refresh);
    return () => {
      clearInterval(timer);
      window.removeEventListener("focus", refresh);
    };
  }, [loadFleet]);

  const filteredSessions = useMemo(() => {
    if (!fleet) return [];
    if (filter === "all") return fleet.sessions;
    return fleet.sessions.filter((card) => card.lane === filter);
  }, [fleet, filter]);

  const handleStop = async (card: WorkbenchFleetSessionCard) => {
    setActionError(null);
    setStoppingId(card.sessionId);
    try {
      await client.stopSession(card.sessionId, false);
      await refreshDesks();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setStoppingId(null);
    }
  };

  const openSession = async (card: WorkbenchFleetSessionCard) => {
    setActionError(null);
    const belongsToDesk = (list: typeof desks) => list.some((desk) =>
      desk.id === card.deskId && desk.sessions?.some((s) => s.id === card.sessionId && s.desk_id === desk.id),
    );
    if (!belongsToDesk(desks) && !belongsToDesk(await refreshDesks())) {
      setActionError(t("workbench.fleet.sessionUnavailable"));
      void loadFleet();
      return;
    }
    await navigate({
      to: "/workbench/$deskId",
      params: { deskId: card.deskId },
      search: { sessionId: card.sessionId },
    });
  };

  const laneLabel = (lane: WorkbenchFleetLane) => {
    if (lane === "attention") return t("workbench.fleet.laneAttention");
    if (lane === "running") return t("workbench.fleet.laneRunning");
    if (lane === "review") return t("workbench.fleet.laneReview");
    return t("workbench.fleet.laneIdle");
  };

  const laneTone = (lane: WorkbenchFleetLane): "waiting" | "info" | "done" | "neutral" => {
    if (lane === "attention") return "waiting";
    if (lane === "running") return "info";
    if (lane === "review") return "done";
    return "neutral";
  };

  const summary = fleet?.summary;
  const totalTokens = (summary?.totalInputTokens ?? 0) + (summary?.totalOutputTokens ?? 0);

  return (
    <section className="wb-fleet" aria-label={t("workbench.fleet.title")}>
      <div className="wb-fleet__head">
        <div>
          <h1 className="wb-empty__title" style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <Icon name="grid" size={18} />
            <span>{t("workbench.fleet.title")}</span>
          </h1>
          <p className="wb-empty__hint" style={{ marginTop: 4 }}>
            {t("workbench.fleet.subtitle")}
          </p>
        </div>
        <Button variant="ghost" size="sm" icon="refresh" disabled={loading} onClick={() => void loadFleet()}>
          {t("workbench.fleet.refresh")}
        </Button>
      </div>

      {actionError && <Alert tone="danger">{actionError}</Alert>}
      {summary && (
        <div className="wb-fleet__kpis">
          <div className="wb-fleet__kpi" data-tone={summary.attentionCount > 0 ? "attention" : undefined}>
            <span className="wb-fleet__kpi-label">{t("workbench.fleet.kpiAttention")}</span>
            <span className="wb-fleet__kpi-value">{summary.attentionCount}</span>
          </div>
          <div className="wb-fleet__kpi" data-tone={summary.runningCount > 0 ? "running" : undefined}>
            <span className="wb-fleet__kpi-label">{t("workbench.fleet.kpiRunning")}</span>
            <span className="wb-fleet__kpi-value">{summary.runningCount}</span>
          </div>
          <div className="wb-fleet__kpi">
            <span className="wb-fleet__kpi-label">{t("workbench.fleet.kpiReview")}</span>
            <span className="wb-fleet__kpi-value">{summary.reviewCount}</span>
          </div>
          <div className="wb-fleet__kpi">
            <span className="wb-fleet__kpi-label">{t("workbench.fleet.kpiUsage")}</span>
            <span className="wb-fleet__kpi-value">
              {formatTokens(totalTokens)}
              {summary.totalCostUsd > 0 ? ` · $${summary.totalCostUsd.toFixed(3)}` : ""}
            </span>
          </div>
        </div>
      )}

      {summary && summary.totalSessions > 0 && (
        <div className="wb-fleet__filters">
          <Button
            size="sm"
            variant={filter === "all" ? "primary" : "ghost"}
            onClick={() => setFilter("all")}
          >
            {t("workbench.fleet.filterAll", { count: summary.totalSessions })}
          </Button>
          <Button
            size="sm"
            variant={filter === "attention" ? "primary" : "ghost"}
            onClick={() => setFilter("attention")}
          >
            {t("workbench.fleet.filterAttention", { count: summary.attentionCount })}
          </Button>
          <Button
            size="sm"
            variant={filter === "running" ? "primary" : "ghost"}
            onClick={() => setFilter("running")}
          >
            {t("workbench.fleet.filterRunning", { count: summary.runningCount })}
          </Button>
          <Button
            size="sm"
            variant={filter === "review" ? "primary" : "ghost"}
            onClick={() => setFilter("review")}
          >
            {t("workbench.fleet.filterReview", { count: summary.reviewCount })}
          </Button>
        </div>
      )}

      {filteredSessions.length === 0 ? (
        <p className="wb-rail__empty">
          {summary && summary.totalSessions > 0
            ? t("workbench.fleet.emptyFiltered")
            : t("workbench.fleet.emptySessions")}
        </p>
      ) : (
        <div className="wb-fleet__grid">
          {filteredSessions.map((card) => (
            <article key={card.sessionId} className="wb-fleet__card" data-lane={card.lane}>
              <div className="wb-fleet__card-head">
                <span className="wb-fleet__card-title">
                  <span className="wb-dot" data-status={card.executionState} />
                  <Icon name={toolIcon(card.toolId)} size={14} />
                  <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {card.deskTitle}
                  </span>
                </span>
                <Chip tone={laneTone(card.lane)}>{laneLabel(card.lane)}</Chip>
              </div>

              <div style={{ display: "flex", flexWrap: "wrap", gap: 4, alignItems: "center" }}>
                <Chip tone="neutral">{card.sessionTitle}</Chip>
                {card.branch && <Chip tone="info">{card.branch}</Chip>}
                {card.changedFiles > 0 && (
                  <Chip tone="waiting">{t("workbench.fleet.changedFiles", { count: card.changedFiles })}</Chip>
                )}
                {card.openAnnotations > 0 && (
                  <Chip tone="info">{t("workbench.fleet.openAnnotations", { count: card.openAnnotations })}</Chip>
                )}
              </div>

              {card.latestSnippet && <p className="wb-fleet__snippet">{card.latestSnippet}</p>}

              <div className="wb-fleet__card-foot">
                <span style={{ fontSize: "var(--text-xs)", color: "var(--muted)", fontFamily: "var(--font-mono)" }}>
                  {card.executionHost === "server_hosted"
                    ? t("workbench.host.serverHosted")
                    : card.toolId}
                </span>
                <div style={{ display: "flex", gap: 6 }}>
                  {card.lane === "running" && (
                    <Button
                      variant="ghost"
                      size="sm"
                      icon="stop"
                      disabled={stoppingId === card.sessionId}
                      onClick={() => void handleStop(card)}
                    >
                      {t("workbench.fleet.stopSession")}
                    </Button>
                  )}
                  <Button
                    variant="default"
                    size="sm"
                    icon="arrowRight"
                    onClick={() => void openSession(card)}
                  >
                    {t("workbench.fleet.openDesk")}
                  </Button>
                </div>
              </div>
            </article>
          ))}
        </div>
      )}
    </section>
  );
}
