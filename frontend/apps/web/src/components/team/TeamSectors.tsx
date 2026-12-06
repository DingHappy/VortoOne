import type { AgentGroup, Team, TeamAgent } from "@vortoone/client";
import { useRoutines } from "@vortoone/client";
import { isMainChannelAgent } from "@vortoone/client/lib/channel-access";
import { setDraftFor } from "@vortoone/client/lib/drafts";
import { can } from "@vortoone/client/lib/permissions";
import { sectorGap, sectorReach, sectorSupervisor } from "@vortoone/client/lib/team-views";
import { AvatarStack, Button, Card, Icon } from "@vortoone/ui";
import { Link, useNavigate } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { AgentAvatar, PersonAvatar } from "@/components/AgentAvatar";
import { useOrg } from "@/components/org-context";
import { colorOf } from "@/components/Sky";
import { useWhen } from "@/pages/RoutinesPage";
import { ChannelName, NoSectors, SectorMark, sectorStyle, useTeamLookups } from "./shared";

/** Routines listed on a setor's card before "and N more". */
const CARD_ROUTINES = 3;

/**
 * Equipe › Setores (ADR 0148): the agent groups (ADR 0083) as setores, one card each: who leads it and who covers,
 * its agents, the people around them, the channels they are in and their routines. Setores aren't edited here: the
 * assistant proposes changes to them. The sidebar's VORTOONE sections are the same groups.
 */
export function TeamSectors({ team, groups }: { team: Team; groups: AgentGroup[] }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const navigate = useNavigate();
  const look = useTeamLookups(groups);
  const assistant = look.lodi ?? look.dir.agents.find(isMainChannelAgent);
  const agents = team.agents.filter((a) => !look.isLodi(a));
  const placed = new Set(groups.flatMap((g) => g.agentIds));
  const outside = agents.filter((a) => !placed.has(a.id));
  const ask = () => {
    if (!assistant) return;
    setDraftFor(`agent:${assistant.id}`, t("team.sectors.askText"));
    void navigate({ to: "/org/$orgId/dm/agent/$agentId", params: { orgId: org.id, agentId: assistant.id } });
  };
  const actions = (
    <div className="row team-sectors__acts">
      {assistant && (look.lodi || can(org, "manage_agents")) && (
        <Button icon="message" onClick={ask}>
          {t("team.sectors.askToCreate", { name: assistant.name })}
        </Button>
      )}
    </div>
  );
  return (
    <section className="team-sectors" aria-label={t("team.view.sectors")}>
      <div className="team-sectors__bar">
        <span className="muted">{t("team.sectors.lead")}</span>
        {actions}
      </div>
      {groups.length === 0 ? (
        <NoSectors lodi={look.lodi} />
      ) : (
        <div className="team-sectors__grid">
          {groups.map((g) => (
            <SectorCard key={g.id} group={g} team={team} groups={groups} />
          ))}
          {outside.length > 0 && (
            <Card className="team-sector-card" data-none="" aria-label={t("agentGroups.none")}>
              <header className="team-sector-card__head ac-mediarow">
                <span className="ac-mediarow__face">
                  <Icon name="members" size={20} />
                </span>
                <div className="ac-mediarow__head team-sector-card__title">
                  <h3>{t("agentGroups.none")}</h3>
                </div>
                <span className="ac-mediarow__body muted">{t("team.agents", { count: outside.length })}</span>
              </header>
              <AgentChips agents={outside} />
            </Card>
          )}
        </div>
      )}
    </section>
  );
}

function AgentChips({ agents }: { agents: TeamAgent[] }) {
  const { org } = useOrg();
  return (
    <span className="team-chips">
      {agents.map((a) => (
        <Link
          key={a.id}
          to="/org/$orgId/agents/$agentId"
          params={{ orgId: org.id, agentId: a.id }}
          className="team-who team-who--chip"
        >
          <AgentAvatar agentId={a.id} name={a.name} size="xs" />
          {a.name}
          <span
            className="team-node__dot"
            data-busy={a.busy || undefined}
            style={a.busy ? { background: colorOf(a) } : undefined}
            aria-hidden="true"
          />
        </Link>
      ))}
    </span>
  );
}

function SectorCard({ group, team, groups }: { group: AgentGroup; team: Team; groups: AgentGroup[] }) {
  const { t } = useTranslation();
  const { org } = useOrg();
  const look = useTeamLookups(groups);
  const when = useWhen();
  const routines = (useRoutines(org.id).data ?? []).filter((r) => r.active && group.agentIds.includes(r.agentId));
  const reach = sectorReach(group, team.agents);
  const gap = sectorGap(group);
  const person = (key: "leadUserId" | "backupUserId") => {
    const id = group[key] ?? null;
    return id ? (
      <span className="team-who">
        <PersonAvatar id={id} name={look.personName(id)} size="xs" />
        {look.personName(id)}
      </span>
    ) : (
      <span className="team-gap">{t("team.sectors.nobody")}</span>
    );
  };
  const channels = reach.channelIds.flatMap((id) => look.channelById.get(id) ?? []);
  return (
    <Card className="team-sector-card" style={sectorStyle(group)} aria-label={group.name}>
      <header className="team-sector-card__head ac-mediarow">
        <span className="ac-mediarow__face">
          <SectorMark group={group} size={32} />
        </span>
        <div className="ac-mediarow__head team-sector-card__title">
          <h3>{group.name}</h3>
        </div>
        <span className="ac-mediarow__body muted">
          {t("team.people", { count: reach.people.length })} · {t("team.agents", { count: reach.agents.length })}
        </span>
      </header>
      <dl className="team-sector-card__rows">
        <dt>{t("team.sectors.leadLabel")}</dt>
        <dd className="team-sector-card__people">
          {person("leadUserId")}
          <span className="muted">{t("team.sectors.backupLabel")}</span>
          {person("backupUserId")}
        </dd>
        <dt>{t("team.sectors.supervisor")}</dt>
        <dd>
          <SectorSupervisor group={group} team={team} />
        </dd>
        <dt>{t("team.list.agents")}</dt>
        <dd>
          {reach.agents.length > 0 ? (
            <AgentChips agents={reach.agents} />
          ) : (
            <span className="muted">{t("team.sectors.none")}</span>
          )}
        </dd>
        <dt>{t("team.list.people")}</dt>
        <dd>
          {reach.people.length > 0 ? (
            <span className="team-who">
              <AvatarStack>
                {reach.people.slice(0, 5).map((id) => (
                  <span key={id} title={look.personName(id)}>
                    <PersonAvatar id={id} name={look.personName(id)} size="xs" />
                  </span>
                ))}
              </AvatarStack>
              {reach.people.map((id) => look.personName(id)).join(", ")}
            </span>
          ) : (
            <span className="muted">{t("team.sectors.none")}</span>
          )}
        </dd>
        <dt>{t("team.sectors.channels")}</dt>
        <dd>
          {channels.length > 0 ? (
            <span className="team-chips">
              {channels.map((c) => (
                <Link
                  key={c.id}
                  to="/org/$orgId/c/$channelId"
                  params={{ orgId: org.id, channelId: c.id }}
                  className="team-chip"
                >
                  <ChannelName name={c.name} private={c.visibility === "private"} />
                </Link>
              ))}
            </span>
          ) : (
            <span className="muted">{t("team.sectors.none")}</span>
          )}
        </dd>
        <dt>{t("team.sectors.routines")}</dt>
        <dd>
          {routines.length > 0 ? (
            <ul className="team-map__facts">
              {routines.slice(0, CARD_ROUTINES).map((r) => (
                <li key={r.id} className="ac-iconline">
                  <Icon name="routines" size={14} />
                  <span>
                    {r.name} · {when(r)}
                  </span>
                </li>
              ))}
              {routines.length > CARD_ROUTINES && (
                <li className="muted">{t("team.map.moreRoutines", { count: routines.length - CARD_ROUTINES })}</li>
              )}
            </ul>
          ) : (
            <span className="muted">{t("team.sectors.none")}</span>
          )}
        </dd>
      </dl>
      {gap && (
        <p className="team-sector-card__gap">
          <span className="team-sector-card__gap-dot" aria-hidden="true" />
          {t(`team.sectors.gap.${gap}`)}
        </p>
      )}
    </Card>
  );
}

/** A setor's "Supervisor" (ADR 0148 addendum): the agent its agents report to, and how many of them don't. */
function SectorSupervisor({ group, team }: { group: AgentGroup; team: Team }) {
  const { t } = useTranslation();
  const now = sectorSupervisor(group, team.agents);
  const off = now?.off.length ?? 0;
  return (
    <span className="team-sector-card__sup">
      {now ? (
        <span className="team-who">
          <AgentAvatar agentId={now.supervisor.id} name={now.supervisor.name} size="xs" />
          {now.supervisor.name}
        </span>
      ) : (
        <span className="muted">{t("team.sectors.none")}</span>
      )}
      {now && off > 0 && <span className="team-sector-card__off">{t("team.sectors.unsupervised", { count: off })}</span>}
    </span>
  );
}
