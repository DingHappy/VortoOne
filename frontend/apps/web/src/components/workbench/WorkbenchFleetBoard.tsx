import type { WorkbenchFleetLane, WorkbenchFleetOverview, WorkbenchFleetSessionCard } from "@vortoone/client";
import { relativeTime } from "@vortoone/client/lib/format";
import { Alert, Button, Chip, Icon, SearchField } from "@vortoone/ui";
import { Link, useNavigate } from "@tanstack/react-router";
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { sessionStateKey, toolIcon } from "./tool-meta";
import { useWorkbench } from "./WorkbenchProvider";

type FilterLane = "all" | WorkbenchFleetLane;

function formatTokens(total: number): string {
  if (total >= 1_000_000) return (total / 1_000_000).toFixed(1) + "M";
  if (total >= 1_000) return (total / 1_000).toFixed(1) + "k";
  return String(total);
}

export function WorkbenchFleetBoard() {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const { client, desks, refreshDesks, tools } = useWorkbench();
  const [fleet, setFleet] = useState<WorkbenchFleetOverview | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<FilterLane>("all");
  const [stoppingId, setStoppingId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const requestId = useRef(0);

  const loadFleet = useCallback(async () => {
    const id = ++requestId.current;
    setLoading(true);
    try {
      const data = await client.getFleet();
      if (id !== requestId.current) return;
      setFleet(data);
      setLoadFailed(false);
    } catch {
      if (id === requestId.current) setLoadFailed(true);
    } finally {
      if (id === requestId.current) setLoading(false);
    }
  }, [client]);

  // Updates in other windows and live events can change both the rail and the overview.
  useEffect(() => {
    void loadFleet();
    return () => { requestId.current++; };
  }, [loadFleet, desks]);

  useEffect(() => {
    const refresh = () => {
      if (!document.hidden) void refreshDesks();
    };
    const timer = setInterval(refresh, 30_000);
    window.addEventListener("focus", refresh);
    return () => {
      clearInterval(timer);
      window.removeEventListener("focus", refresh);
    };
  }, [refreshDesks]);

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

  const openSession = async (card: WorkbenchFleetSessionCard, view?: "diff") => {
    setActionError(null);
    const belongsToDesk = (list: typeof desks) => list.some((desk) =>
      desk.id === card.deskId && desk.status === "active" &&
      desk.sessions?.some((s) => s.id === card.sessionId && s.desk_id === desk.id),
    );
    if (!belongsToDesk(desks) && !belongsToDesk(await refreshDesks())) {
      setActionError(t("workbench.fleet.sessionUnavailable"));
      return;
    }
    await navigate({
      to: "/workbench/$deskId",
      params: { deskId: card.deskId },
      search: { sessionId: card.sessionId, view },
    });
  };

  const sessions = fleet?.sessions ?? [];
  const summary = fleet?.summary;
  const totalTokens = (summary?.totalInputTokens ?? 0) + (summary?.totalOutputTokens ?? 0);
  const keyword = query.trim().toLowerCase();
  const matches = (...fields: string[]) => !keyword || fields.some((field) => field?.toLowerCase().includes(keyword));
  const visible = sessions.filter((card) =>
    (filter === "all" || card.lane === filter) &&
    matches(card.deskTitle, card.sessionTitle, card.toolId, card.branch, card.latestSnippet),
  );
  const activeDesks = desks.filter((desk) => desk.status === "active");
  const emptyDesks = activeDesks.filter((desk) => !desk.sessions?.length && matches(desk.title, desk.base_branch ?? ""));
  const lanes: [FilterLane, string, number][] = [
    ["all", t("workbench.fleet.all"), sessions.length],
    ["attention", t("workbench.fleet.laneAttention"), summary?.attentionCount ?? 0],
    ["running", t("workbench.fleet.laneRunning"), summary?.runningCount ?? 0],
    ["review", t("workbench.fleet.laneReview"), summary?.reviewCount ?? 0],
    ["idle", t("workbench.fleet.laneIdle"), summary?.idleCount ?? 0],
  ];
  const reset = () => { setFilter("all"); setQuery(""); };

  return (
    <section className="wb-fleet" aria-label={t("workbench.fleet.title")}>
      <header className="wb-fleet__head">
        <div>
          <h1>{t("workbench.fleet.title")}</h1>
          <p>
            {t("workbench.fleet.subtitle", { count: activeDesks.length, sessions: sessions.length })}
            {totalTokens > 0 && <span> · {formatTokens(totalTokens)} tokens</span>}
            {!!summary?.totalCostUsd && <span> · ${summary.totalCostUsd.toFixed(3)}</span>}
          </p>
        </div>
        <Button icon="refresh" variant="ghost" size="sm" disabled={loading}
          onClick={() => { setActionError(null); void refreshDesks(); }}>
          {t("workbench.fleet.refresh")}
        </Button>
      </header>
      {actionError && <Alert tone="danger">{actionError}</Alert>}
      {loadFailed && <Alert tone="danger">{fleet ? t("workbench.fleet.stale") : t("workbench.fleet.loadFailed")}</Alert>}
      {loading && !fleet && <p role="status">{t("workbench.launchpad.loading")}</p>}
      {fleet && (
        <>
          <div className="wb-fleet__toolbar">
            {sessions.length > 0 && (
              <div className="wb-fleet__filters" role="group" aria-label={t("workbench.fleet.filter")}>
                {lanes.map(([key, label, count]) => (
                  <button type="button" key={key} aria-pressed={filter === key} onClick={() => setFilter(key)}>
                    {label}<span>{count}</span>
                  </button>
                ))}
              </div>
            )}
            <SearchField
              size="sm"
              placeholder={t("workbench.fleet.search")}
              aria-label={t("workbench.fleet.search")}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              clearLabel={t("workbench.fleet.clear")}
              onClear={() => setQuery("")}
            />
          </div>
          <div className="wb-fleet__list">
            {visible.map((card) => {
              const toolName = tools.find((tool) => tool.tool_id === card.toolId)?.name ?? card.toolId;
              const canReview = card.deskKind === "code" && card.executionHost === "local_sidecar" &&
                (card.changedFiles > 0 || card.openAnnotations > 0 || card.worktreeDirty);
              const fileSession = card.toolId === "builtin" && !!card.branch && card.deskKind === "code";
              const date = card.updatedAt ? new Date(card.updatedAt * 1000).toISOString() : null;
              return (
                <article key={card.sessionId} className="wb-fleet__row">
                  <button type="button" className="wb-fleet__open" onClick={() => void openSession(card)}>
                    <span className="wb-fleet__icon"><Icon name={fileSession ? "file" : toolIcon(card.toolId)} size={20} /></span>
                    <span className="wb-fleet__description">
                      <strong title={card.deskTitle}>{card.deskTitle}</strong>
                      <span>{[card.sessionTitle || toolName, card.branch ||
                        (card.executionHost === "server_hosted" ? t("workbench.host.serverHosted") : ""), card.latestSnippet]
                        .filter(Boolean).join(" · ")}</span>
                    </span>
                    <span className="wb-fleet__state">
                      <Chip tone={card.lane === "attention" ? "waiting" : card.lane === "running" ? "info" :
                        card.lane === "review" ? "done" : "neutral"}>
                        {card.lane === "review" ? t("workbench.fleet.laneReview") : t(sessionStateKey(card.executionState))}
                      </Chip>
                      {date && <time dateTime={date}>{relativeTime(t, i18n.language, date)}</time>}
                    </span>
                    <span className="wb-fleet__go">{t("workbench.fleet.openDesk")}<Icon name="chevronRight" size={14} /></span>
                  </button>
                  <div className="wb-fleet__actions">
                    {canReview && (
                      <Button variant="ghost" icon="gitPull" size="sm" onClick={() => void openSession(card, "diff")}>
                        {card.changedFiles ? t("workbench.fleet.changedFiles", { count: card.changedFiles })
                          : t("workbench.tabs.diffTab")}
                        {card.openAnnotations > 0 && " · " + t("workbench.fleet.openAnnotations", { count: card.openAnnotations })}
                      </Button>
                    )}
                    {card.lane === "running" && (
                      <Button variant="ghost" size="sm" icon="stop" disabled={stoppingId !== null}
                        onClick={() => void handleStop(card)}>
                        {t("workbench.fleet.stopSession")}
                      </Button>
                    )}
                  </div>
                </article>
              );
            })}
            {filter === "all" && emptyDesks.map((desk) => (
              <Link key={desk.id} className="wb-fleet__open" to="/workbench/$deskId" params={{ deskId: desk.id }}>
                <span className="wb-fleet__icon"><Icon name={desk.kind === "code" ? "repo" : "layers"} size={20} /></span>
                <span className="wb-fleet__description">
                  <strong>{desk.title}</strong>
                  <span>{t("workbench.fleet.emptySessions")}</span>
                </span>
                <Icon name="chevronRight" size={16} />
              </Link>
            ))}
            {visible.length === 0 && (filter !== "all" || emptyDesks.length === 0) && (
              <div className="wb-empty" role="status">
                <Icon name="search" size={20} />
                <p>{t("workbench.fleet.emptyFiltered")}</p>
                <Button size="sm" onClick={reset}>{t("workbench.fleet.reset")}</Button>
              </div>
            )}
          </div>
        </>
      )}
    </section>
  );
}
