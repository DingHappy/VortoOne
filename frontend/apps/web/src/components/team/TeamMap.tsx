import type { Routine, Team, TeamAgent } from "@vortoone/client";
import { useAgentGroups, useApprovals, useRoutines } from "@vortoone/client";
import { can, setsReportsTo } from "@vortoone/client/lib/permissions";
import {
  mapColumns,
  mayReportTo,
  sharedSupervisor,
  supervisorOf,
  supervisors,
} from "@vortoone/client/lib/team-views";
import { Button, EmptyState, HintLine, Icon } from "@vortoone/ui";
import { Link } from "@tanstack/react-router";
import { type DragEvent, type ReactNode, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { AgentAvatar } from "@/components/AgentAvatar";
import { useOrg } from "@/components/org-context";
import { lookOf } from "@/lib/look";
import { useWhen } from "@/pages/RoutinesPage";
import { useSetReportsTo } from "./ReportsTo";
import { AgentNow, ChannelName, useTeamLookups } from "./shared";

/** Routines shown on a card before "and N more". */
const CARD_ROUTINES = 2;
const NO_CHANNEL = "none";
const AGENT_DRAG = "application/x-vortoone-map-agent";

/** A supervisor to its report (ADR 0148 addendum): the map's only lines. */
interface Line {
  key: string;
  d: string;
}

/**
 * Equipe › Mapa (ADR 0148): where each agent works and what it is doing. One column per channel, each agent once in
 * its home channel (its first, in the sidebar's order) with its other channels on its card, who looks after it, what
 * it is doing now, what it does on its own (routines) and what waits for a person; the right hand under them. When an
 * agent reports to another, a band of supervisors sits above the channels, with a line to each report. The owner drops
 * an agent on a supervisor in the band to make it report there at once, with Desfazer; its channels change in its
 * settings.
 */
export function TeamMap({ team }: { team: Team }) {
  const { t } = useTranslation();
  const { org, me } = useOrg();
  const groups = useAgentGroups(org.id).data ?? [];
  const look = useTeamLookups(groups);
  const routines = useRoutines(org.id).data ?? [];
  const approvals = useApprovals(org.id).data ?? [];
  const when = useWhen();
  const columns = mapColumns(team.agents, look.channelOrder, look.isLodi);
  const sups = supervisors(team.agents.filter((a) => !look.isLodi(a)));
  const setReportsTo = useSetReportsTo();
  const arranges = setsReportsTo(org);
  const waiting = (id: string) => approvals.filter((a) => a.agentId === id && a.status === "pending").length;
  const routinesOf = (agent: TeamAgent) => routines.filter((r) => r.agentId === agent.id && r.active);
  /** "Looked after by …": me, or the member I know; null for nobody. */
  const looksAfter = (agent: TeamAgent): string | null => {
    if (agent.ownerUserId === me.user.id) return t("team.map.looksAfterYou");
    const name = agent.ownerUserId ? look.dir.memberById.get(agent.ownerUserId)?.name : undefined;
    return name ? t("team.map.looksAfter", { name }) : null;
  };

  const [dragging, setDragging] = useState<{ agentId: string } | null>(null);
  // While the owner drags one, the band also offers every agent it may report to: the first supervisor is made here
  // too, not only on the Organograma.
  const band =
    dragging && arranges
      ? [
          ...sups,
          ...team.agents.filter(
            (a) =>
              !look.isLodi(a) &&
              a.id !== dragging.agentId &&
              !sups.includes(a) &&
              mayReportTo(team.agents, dragging.agentId, a.id),
          ),
        ]
      : sups;
  const box = useRef<HTMLDivElement>(null);
  const [lines, setLines] = useState<Line[]>([]);
  const shape = `${band.map((a) => a.id).join()}#${columns.map((c) => `${c.channelId}:${c.agents.map((p) => p.agent.id).join()}`).join("|")}#${team.agents.map((a) => a.reportsToAgentId ?? "").join()}`;
  // biome-ignore lint/correctness/useExhaustiveDependencies: re-measured when the band or the columns change
  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    const measure = () => {
      const base = el.getBoundingClientRect();
      const rect = (q: string) => el.querySelector<HTMLElement>(q)?.getBoundingClientRect();
      const out: Line[] = [];
      for (const s of sups) {
        const p = rect(`[data-map-sup="${s.id}"]`);
        if (!p) continue;
        const x0 = p.left + p.width / 2 - base.left;
        const y0 = p.bottom - base.top;
        for (const a of team.agents) {
          if (a.reportsToAgentId !== s.id) continue;
          const card = rect(`[data-map-agent="${a.id}"]`);
          if (!card) continue;
          const x1 = card.left + card.width / 2 - base.left;
          const y1 = card.top - base.top;
          const mid = (y0 + y1) / 2;
          out.push({ key: `${s.id}-${a.id}`, d: `M${x0},${y0} C${x0},${mid} ${x1},${mid} ${x1},${y1}` });
        }
      }
      setLines(out);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [shape]);

  const [over, setOver] = useState<string | null>(null);
  /** A supervisor in the band takes an agent that may report to it (the owner). */
  const supZone = (supId: string) => {
    const takes = () =>
      !!dragging &&
      arranges &&
      team.agents.find((a) => a.id === dragging.agentId)?.reportsToAgentId !== supId &&
      mayReportTo(team.agents, dragging.agentId, supId);
    const key = `sup:${supId}`;
    return {
      "data-drop": over === key || undefined,
      onDragOver: (e: DragEvent<HTMLElement>) => {
        if (!takes()) return;
        e.preventDefault();
        e.dataTransfer.dropEffect = "link";
        if (over !== key) setOver(key);
      },
      onDragLeave: (e: DragEvent<HTMLElement>) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setOver((o) => (o === key ? null : o));
      },
      onDrop: (e: DragEvent<HTMLElement>) => {
        e.preventDefault();
        const agentId = dragging?.agentId;
        const ok = takes();
        setDragging(null);
        setOver(null);
        if (agentId && ok) setReportsTo([{ agentId, reportsToAgentId: supId }]);
      },
    };
  };
  // Every agent still outside the channels: there's no map to draw yet. One in a channel I don't see is placed.
  if (columns.every((c) => c.channelId === null && c.agents.every((p) => !p.agent.channelIds?.length))) {
    // The one agent this person may place: an agent's channels are its owner's or who manages agents' to change.
    const first = team.agents.find(
      (a) => !look.isLodi(a) && (can(org, "manage_agents") || a.ownerUserId === me.user.id),
    );
    return (
      <EmptyState
        size="page"
        agent={lookOf(look.lodi) ?? true}
        title={t("team.map.emptyTitle")}
        actions={
          first && (
            <Button asChild variant="primary" icon="channel">
              <Link
                to="/org/$orgId/agents/$agentId"
                params={{ orgId: org.id, agentId: first.id }}
                search={{ tab: "settings", sec: "channels" }}
              >
                {t("team.map.emptyAction")}
              </Link>
            </Button>
          )
        }
      >
        {t(first ? "team.map.empty" : "team.map.emptyViewer")}
      </EmptyState>
    );
  }
  // Channels that are no agent's home: links under the columns (an agent there shows them on its card).
  const others = look.channelOrder.filter((id) => !columns.some((c) => c.channelId === id));
  const channelLink = (id: string, className: string) => {
    const channel = look.channelById.get(id);
    return (
      channel && (
        <Link
          key={id}
          to="/org/$orgId/c/$channelId"
          params={{ orgId: org.id, channelId: id }}
          className={className}
          draggable={false}
        >
          <ChannelName name={channel.name} private={channel.visibility === "private"} />
        </Link>
      )
    );
  };
  return (
    <section className="team-map" aria-label={t("team.view.map")}>
      <p className="muted team-map__lead">
        <HintLine name={t("common.about", { label: t("team.view.map") })} hint={t("team.map.lead")}>
          {t("team.map.short")}
        </HintLine>
      </p>
      <div className="team-map__canvas" ref={box}>
        <svg className="team-map__lines" aria-hidden="true">
          {lines.map((l) => (
            <path key={l.key} d={l.d} />
          ))}
        </svg>
        {band.length > 0 && (
          <section className="team-map__band" aria-label={t("team.map.band")}>
            {band.map((s) => (
              <Link
                key={s.id}
                to="/org/$orgId/agents/$agentId"
                params={{ orgId: org.id, agentId: s.id }}
                className="team-node team-map__sup"
                data-map-sup={s.id}
                draggable={false}
                {...supZone(s.id)}
              >
                <AgentAvatar agentId={s.id} name={s.name} size="sm" />
                <span className="team-node__text">
                  <b className="ac-captop">{s.name}</b>
                  <span className="muted">
                    {sups.includes(s)
                      ? t("team.agents", { count: team.agents.filter((a) => a.reportsToAgentId === s.id).length })
                      : s.role}
                  </span>
                </span>
              </Link>
            ))}
          </section>
        )}
        <div className="team-map__cols">
          {columns.map((c) => {
            const channel = c.channelId ? look.channelById.get(c.channelId) : undefined;
            const face =
              sups.length > 0
                ? sharedSupervisor(
                    c.agents.map((p) => p.agent),
                    team.agents,
                  )
                : null;
            return (
              <section
                key={c.channelId ?? NO_CHANNEL}
                className="team-map__col"
                data-none={c.channelId ? undefined : ""}
                aria-label={channel ? `#${channel.name}` : t("team.list.noChannel")}
              >
                <header className="team-map__head">
                  {channel ? (
                    <Link to="/org/$orgId/c/$channelId" params={{ orgId: org.id, channelId: channel.id }}>
                      <ChannelName name={channel.name} private={channel.visibility === "private"} />
                    </Link>
                  ) : (
                    <span className="muted">{t("team.list.noChannel")}</span>
                  )}
                  {face && (
                    <span className="team-map__face" title={t("team.map.reportsTo", { name: face.name })}>
                      <AgentAvatar agentId={face.id} name={face.name} size="xs" />
                    </span>
                  )}
                </header>
                {c.agents.map(({ agent: a, elsewhere }) => (
                  <MapCard
                    key={a.id}
                    agent={a}
                    owner={looksAfter(a)}
                    reportsTo={supervisorOf(a, team.agents)?.name ?? null}
                    elsewhere={elsewhere.map((id) => channelLink(id, "team-chip team-map__chan"))}
                    routines={routinesOf(a)}
                    when={when}
                    waiting={waiting(a.id)}
                    onDragStart={
                      arranges
                        ? (e) => {
                            e.dataTransfer.setData(AGENT_DRAG, a.id);
                            e.dataTransfer.effectAllowed = "link";
                            setDragging({ agentId: a.id });
                          }
                        : undefined
                    }
                    onDragEnd={() => {
                      setDragging(null);
                      setOver(null);
                    }}
                  />
                ))}
              </section>
            );
          })}
        </div>
        {others.length > 0 && (
          <div className="team-map__others">
            <span className="muted">{t("team.map.others")}</span>
            {others.map((id) => channelLink(id, "team-chip"))}
          </div>
        )}
        {look.lodi && (
          <Link
            to="/org/$orgId/dm/agent/$agentId"
            params={{ orgId: org.id, agentId: look.lodi.id }}
            className="team-node team-node--lodi team-map__lodi"
          >
            <AgentAvatar agentId={look.lodi.id} name={look.lodi.name} size="sm" />
            <span className="team-node__text">
              <b className="ac-captop">{look.lodi.name}</b>
              <span className="muted">{t("team.map.lodi")}</span>
            </span>
          </Link>
        )}
      </div>
    </section>
  );
}

function MapCard({
  agent,
  owner,
  reportsTo,
  elsewhere,
  routines,
  when,
  waiting,
  onDragStart,
  onDragEnd,
}: {
  agent: TeamAgent;
  /** "Looked after by …"; null for nobody I know. */
  owner: string | null;
  /** Its supervisor's name, said on the card too (the lines hide below 720 px). */
  reportsTo: string | null;
  /** Its other channels, as links. */
  elsewhere: ReactNode[];
  routines: Routine[];
  when: (r: Routine) => string;
  waiting: number;
  /** The owner drags it onto a supervisor in the band. */
  onDragStart?: (e: DragEvent<HTMLElement>) => void;
  onDragEnd: () => void;
}) {
  const { t } = useTranslation();
  const { org } = useOrg();
  return (
    <article
      className="team-map__card"
      draggable={onDragStart ? true : undefined}
      data-drags={onDragStart ? "" : undefined}
      onDragStart={onDragStart}
      onDragEnd={onDragEnd}
      data-map-agent={agent.id}
    >
      <div className="team-map__top">
        <Link
          to="/org/$orgId/agents/$agentId"
          params={{ orgId: org.id, agentId: agent.id }}
          className="team-map__who"
          draggable={false}
        >
          <AgentAvatar agentId={agent.id} name={agent.name} size="md" />
          <span className="team-node__text">
            <b className={agent.role ? "ac-captop" : undefined}>{agent.name}</b>
            {agent.role && <span className="muted">{agent.role}</span>}
          </span>
        </Link>
        <AgentNow agent={agent} />
      </div>
      {(owner || reportsTo) && (
        <span className="team-map__care muted small">
          {owner}
          {owner && reportsTo && " · "}
          {reportsTo && t("team.map.reportsTo", { name: reportsTo })}
        </span>
      )}
      {elsewhere.length > 0 && (
        <span className="team-map__elsewhere">
          <span className="muted small">{t("team.map.alsoIn")}</span>
          {elsewhere}
        </span>
      )}
      {(routines.length > 0 || waiting > 0) && (
        <ul className="team-map__facts">
          {routines.slice(0, CARD_ROUTINES).map((r) => (
            <li key={r.id} className="ac-iconline">
              <Icon name="routines" size={14} />
              <span>
                {when(r)} · {r.name}
              </span>
            </li>
          ))}
          {routines.length > CARD_ROUTINES && (
            <li className="muted">{t("team.map.moreRoutines", { count: routines.length - CARD_ROUTINES })}</li>
          )}
          {waiting > 0 && (
            <li data-tone="waiting" className="ac-iconline">
              <Icon name="shield" size={14} />
              <span>{t("team.map.waiting", { count: waiting })}</span>
            </li>
          )}
        </ul>
      )}
    </article>
  );
}
